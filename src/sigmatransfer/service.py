"""共享服务核心逻辑：分享码校验、令牌、文件系统操作。"""

from __future__ import annotations

import os
import secrets
import shutil
import time
from pathlib import Path
from typing import Any, Callable

from .config import MAX_AUTH_FAILURES, Config, Share
from .network import format_size

TOKEN_TTL = 12 * 3600


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _iso(ts: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(ts))


class ShareService:
    def __init__(self, config: Config, log: Callable[[str], None] | None = None) -> None:
        self.config = config
        self.log = log or (lambda _m: None)
        self.on_blocked: Callable[[str, str], None] | None = None
        self.peer_source: Callable[[], list[dict[str, Any]]] | None = None
        self._failures: dict[str, int] = {}
        self._tokens: dict[str, tuple[str, float]] = {}

    # ---------------- 全局分享码 / 令牌 ----------------
    def public_info(self, ip: str = "", token: str = "") -> dict[str, Any]:
        """未通过分享码校验时不返回任何共享目录名称。"""
        protected = self.config.has_code
        authorized = (not protected) or self._token_valid(token)
        shares = []
        if authorized:
            for share in self.config.enabled_shares():
                item = share.to_public()
                item["protected"] = protected
                shares.append(item)
        return {
            "app": "SigmaTransfer",
            "id": self.config.device_id,
            "name": self.config.device_name,
            "protected": protected,
            "authorized": authorized,
            "shares": shares,
            # 邻居列表用于 UDP 广播不通时补齐设备发现
            "peers": self.peer_source() if self.peer_source is not None else [],
        }

    def _token_valid(self, token: str) -> bool:
        self._prune_tokens()
        entry = self._tokens.get(token or "")
        if entry is None:
            return False
        code_hash, exp = entry
        return code_hash == self.config.code_hash and exp > time.time()

    def _issue_token(self) -> str:
        token = secrets.token_urlsafe(24)
        self._tokens[token] = (self.config.code_hash, time.time() + TOKEN_TTL)
        return token

    def authenticate(self, ip: str, code: str) -> dict[str, Any]:
        """所有共享目录共用一个分享码，连续输错则整机拒绝该客户端。"""
        self._prune_tokens()
        if self.config.is_blocked(ip, "*"):
            raise ApiError(403, "blocked", "分享码连续输入错误，已被拒绝访问")
        if not self.config.has_code:
            self._failures.pop(ip, None)
            return {"token": self._issue_token(), "protected": False}
        if self.config.check_code(code):
            self._failures.pop(ip, None)
            self.log(f"{ip} 通过分享码访问本机共享目录")
            return {"token": self._issue_token(), "protected": True}
        failures = self._failures.get(ip, 0) + 1
        self._failures[ip] = failures
        if failures >= MAX_AUTH_FAILURES:
            self._failures.pop(ip, None)
            self.config.block(ip, "*", failures)
            self.log(f"拒绝访问：{ip} 连续 {failures} 次输错分享码，已加入拒绝名单")
            if self.on_blocked:
                self.on_blocked(ip, "*")
            raise ApiError(403, "blocked", f"已连续 {failures} 次输入错误，访问被拒绝")
        left = MAX_AUTH_FAILURES - failures
        self.log(f"{ip} 分享码错误（{failures}/{MAX_AUTH_FAILURES}），剩余 {left} 次机会")
        raise ApiError(401, "bad_code", f"分享码错误，还可尝试 {left} 次")

    def reset_failures(self, ip: str | None = None) -> None:
        """解除拦截时清空失败计数，避免一输错就再次被拒绝。"""
        if ip is None:
            self._failures.clear()
        else:
            self._failures.pop(ip, None)

    def _prune_tokens(self) -> None:
        now = time.time()
        for token, (_hash, exp) in list(self._tokens.items()):
            if exp <= now:
                self._tokens.pop(token, None)

    def _authorize(self, ip: str, share_id: str, token: str) -> Share:
        share = self.config.find_share(share_id)
        if share is None:
            raise ApiError(404, "share_not_found", "共享目录不存在或已被移除")
        if self.config.is_blocked(ip, "*"):
            raise ApiError(403, "blocked", "该客户端已被拒绝访问")
        if not self.config.has_code:
            return share
        if not self._token_valid(token):
            raise ApiError(401, "need_auth", "需要分享码")
        return share

    # ---------------- 文件操作 ----------------
    def list_dir(self, ip: str, share_id: str, rel: str, token: str) -> dict[str, Any]:
        share = self._authorize(ip, share_id, token)
        target = self._target(share, rel)
        if not target.exists():
            raise ApiError(404, "not_found", "目录不存在")
        if not target.is_dir():
            raise ApiError(400, "not_dir", "目标不是目录")
        entries: list[dict[str, Any]] = []
        try:
            with os.scandir(target) as it:
                for item in it:
                    try:
                        st = item.stat()
                    except OSError:
                        continue
                    entries.append(
                        {
                            "name": item.name,
                            "is_dir": item.is_dir(follow_symlinks=False),
                            "size": st.st_size,
                            "size_text": "" if item.is_dir(follow_symlinks=False) else format_size(st.st_size),
                            "mtime": st.st_mtime,
                            "mtime_text": _iso(st.st_mtime),
                        }
                    )
        except PermissionError:
            raise ApiError(403, "no_permission", "没有权限读取该目录") from None
        entries.sort(key=lambda e: (not e["is_dir"], e["name"].lower()))
        return {
            "share": share.to_public(),
            "path": self._normalize_rel(rel),
            "entries": entries,
            "writable": share.writable,
        }

    def stat_path(self, ip: str, share_id: str, rel: str, token: str) -> dict[str, Any]:
        share = self._authorize(ip, share_id, token)
        target = self._target(share, rel)
        if not target.exists():
            raise ApiError(404, "not_found", "文件不存在")
        st = target.stat()
        return {
            "name": target.name,
            "is_dir": target.is_dir(),
            "size": st.st_size,
            "mtime": st.st_mtime,
            "mtime_text": _iso(st.st_mtime),
            "writable": share.writable,
        }

    def open_download(self, ip: str, share_id: str, rel: str, token: str) -> tuple[Path, Share]:
        share = self._authorize(ip, share_id, token)
        target = self._target(share, rel)
        if not target.is_file():
            raise ApiError(404, "not_found", "文件不存在")
        try:
            with open(target, "rb"):
                pass
        except PermissionError:
            raise ApiError(403, "no_permission", "文件被占用或没有读取权限") from None
        self.log(f"{ip} 下载「{share.name}/{self._normalize_rel(rel)}」({format_size(target.stat().st_size)})")
        return target, share

    def save_upload(self, ip: str, share_id: str, rel: str, token: str, stream, length: int) -> dict[str, Any]:
        share = self._authorize(ip, share_id, token)
        self._require_writable(share)
        rel = self._normalize_rel(rel)
        if not rel:
            raise ApiError(400, "bad_path", "缺少目标文件路径")
        target = self._target(share, rel)
        if target.is_dir():
            raise ApiError(409, "is_dir", "目标是一个目录")
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(f".{target.name}.{secrets.token_hex(4)}.part")
        remaining = length
        try:
            with open(tmp, "wb") as fh:
                while remaining > 0:
                    chunk = stream.read(min(262_144, remaining))
                    if not chunk:
                        raise ApiError(400, "incomplete", "上传数据不完整")
                    fh.write(chunk)
                    remaining -= len(chunk)
            os.replace(tmp, target)
        except OSError as exc:
            try:
                tmp.unlink()
            except OSError:
                pass
            raise ApiError(500, "io_error", f"写入失败：{exc}") from None
        self.log(f"{ip} 上传「{share.name}/{rel}」({format_size(length)})")
        return {"ok": True, "size": length, "path": rel}

    def mkdir(self, ip: str, share_id: str, rel: str, token: str) -> dict[str, Any]:
        share = self._authorize(ip, share_id, token)
        self._require_writable(share)
        rel = self._normalize_rel(rel)
        if not rel:
            raise ApiError(400, "bad_path", "缺少目录名")
        target = self._target(share, rel)
        if target.exists():
            raise ApiError(409, "exists", "同名文件或目录已存在")
        try:
            target.mkdir(parents=True)
        except OSError as exc:
            raise ApiError(500, "io_error", f"创建失败：{exc}") from None
        self.log(f"{ip} 新建目录「{share.name}/{rel}」")
        return {"ok": True, "path": rel}

    def delete(self, ip: str, share_id: str, rel: str, token: str, recursive: bool) -> dict[str, Any]:
        share = self._authorize(ip, share_id, token)
        self._require_writable(share)
        rel = self._normalize_rel(rel)
        if not rel:
            raise ApiError(400, "bad_path", "不能删除共享根目录")
        target = self._target(share, rel)
        if not target.exists():
            raise ApiError(404, "not_found", "文件或目录不存在")
        try:
            if target.is_dir():
                if recursive:
                    shutil.rmtree(target)
                else:
                    if any(True for _ in os.scandir(target)):
                        raise ApiError(409, "not_empty", "目录非空，需要确认递归删除")
                    target.rmdir()
            else:
                target.unlink()
        except OSError as exc:
            raise ApiError(500, "io_error", f"删除失败：{exc}") from None
        self.log(f"{ip} 删除「{share.name}/{rel}」")
        return {"ok": True}

    def rename(self, ip: str, share_id: str, rel: str, token: str, new_name: str) -> dict[str, Any]:
        share = self._authorize(ip, share_id, token)
        self._require_writable(share)
        rel = self._normalize_rel(rel)
        new_name = (new_name or "").strip()
        if not rel or not new_name or "/" in new_name or "\\" in new_name or new_name in (".", ".."):
            raise ApiError(400, "bad_path", "名称不合法")
        target = self._target(share, rel)
        if not target.exists():
            raise ApiError(404, "not_found", "文件或目录不存在")
        dest = target.with_name(new_name)
        if dest.exists():
            raise ApiError(409, "exists", "同名文件或目录已存在")
        try:
            os.replace(target, dest)
        except OSError as exc:
            raise ApiError(500, "io_error", f"重命名失败：{exc}") from None
        self.log(f"{ip} 重命名「{share.name}/{rel}」->「{new_name}」")
        parent = str(Path(rel).parent.as_posix())
        new_rel = new_name if parent in ("", ".") else f"{parent}/{new_name}"
        return {"ok": True, "path": new_rel}

    # ---------------- 辅助 ----------------
    def _require_writable(self, share: Share) -> None:
        if not share.writable:
            raise ApiError(403, "read_only", "该共享目录为只读，无法修改")

    @staticmethod
    def _normalize_rel(rel: str) -> str:
        rel = (rel or "").replace("\\", "/").strip("/")
        parts = [p for p in rel.split("/") if p not in ("", ".")]
        return "/".join(parts)

    def _target(self, share: Share, rel: str) -> Path:
        target = share.resolve(rel)
        if target is None:
            raise ApiError(400, "bad_path", "非法的路径")
        return target
