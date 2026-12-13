"""配置与共享目录模型。

配置保存在 %APPDATA%/SigmaTransfer/config.json，分享码只保存 PBKDF2 摘要。
"""

from __future__ import annotations

import hashlib
import json
import os
import secrets
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import APP_NAME

DEFAULT_HTTP_PORT = 50777
DEFAULT_DISCOVERY_PORT = 50778
MAX_AUTH_FAILURES = 3
FILE_ERROR_POLICIES = ("ask", "skip", "abort")


def app_dir() -> Path:
    base = os.environ.get("APPDATA") or os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    path = root / APP_NAME
    path.mkdir(parents=True, exist_ok=True)
    return path


def default_download_dir() -> Path:
    p = Path.home() / "Downloads" / APP_NAME
    return p


def _hash_code(code: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", code.encode("utf-8"), bytes.fromhex(salt), 120_000).hex()


def _new_salt() -> str:
    return secrets.token_hex(16)


@dataclass
class Share:
    """一个被共享的目录。访问控制由全局分享码统一负责。"""

    path: str
    alias: str = ""
    writable: bool = False
    enabled: bool = True
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])

    @property
    def name(self) -> str:
        return self.alias or Path(self.path).name or self.id

    def root(self) -> Path:
        return Path(self.path)

    def resolve(self, rel: str) -> Path | None:
        """把相对路径解析到共享根目录内，越界或符号链接逃逸返回 None。"""
        rel = (rel or "").replace("\\", "/").strip("/")
        root = self.root()
        try:
            root_real = root.resolve(strict=False)
        except OSError:
            return None
        target = root_real
        for part in [p for p in rel.split("/") if p not in ("", ".")]:
            if part == "..":
                return None
            target = target / part
        try:
            resolved = target.resolve(strict=False)
        except OSError:
            return None
        try:
            if os.path.commonpath([str(root_real), str(resolved)]) != str(root_real):
                return None
        except ValueError:
            return None
        return resolved

    def to_public(self) -> dict[str, Any]:
        return {"id": self.id, "name": self.name, "writable": bool(self.writable)}

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "path": self.path,
            "alias": self.alias,
            "writable": self.writable,
            "enabled": self.enabled,
        }

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Share":
        return cls(
            path=str(data.get("path", "")),
            alias=str(data.get("alias", "")),
            writable=bool(data.get("writable", False)),
            enabled=bool(data.get("enabled", True)),
            id=str(data.get("id") or uuid.uuid4().hex[:12]),
        )


@dataclass
class BlockedIP:
    """因分享码连续输错被拒绝访问的客户端。"""

    ip: str
    share_id: str = "*"
    since: float = field(default_factory=time.time)
    failures: int = MAX_AUTH_FAILURES

    def to_dict(self) -> dict[str, Any]:
        return {"ip": self.ip, "share_id": self.share_id, "since": self.since, "failures": self.failures}

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "BlockedIP":
        return cls(
            ip=str(data.get("ip", "")),
            share_id=str(data.get("share_id", "*")),
            since=float(data.get("since", time.time())),
            failures=int(data.get("failures", MAX_AUTH_FAILURES)),
        )


class Config:
    """线程安全的配置容器。"""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or (app_dir() / "config.json")
        self.lock = threading.RLock()
        self.device_id: str = uuid.uuid4().hex
        self.device_name: str = os.environ.get("COMPUTERNAME", "") or "SigmaTransfer"
        self.http_port: int = DEFAULT_HTTP_PORT
        self.discovery_port: int = DEFAULT_DISCOVERY_PORT
        self.download_dir: str = str(default_download_dir())
        self.code_salt: str = _new_salt()
        self.code_hash: str = ""
        self.shares: list[Share] = []
        self.blocked: list[BlockedIP] = []
        self.auto_start_server: bool = False
        # 单个文件失败时的处理方式：ask 每次询问 / skip 自动跳过 / abort 立即停止
        self.on_file_error: str = "ask"
        self.skip_over_mb: int = 0
        self.auto_reconnect: bool = True
        self.transfer_retries: int = 3
        self.load()

    # ---------- 持久化 ----------
    def load(self) -> None:
        with self.lock:
            if not self.path.exists():
                return
            try:
                data = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                return
            self.device_id = str(data.get("device_id") or self.device_id)
            self.device_name = str(data.get("device_name") or self.device_name)
            self.http_port = int(data.get("http_port") or DEFAULT_HTTP_PORT)
            self.discovery_port = int(data.get("discovery_port") or DEFAULT_DISCOVERY_PORT)
            self.download_dir = str(data.get("download_dir") or default_download_dir())
            self.auto_start_server = bool(data.get("auto_start_server", False))
            policy = str(data.get("on_file_error") or "").strip().lower()
            if policy not in FILE_ERROR_POLICIES:
                # 兼容旧版布尔开关：跳过=True 改为每次询问，False 改为立即停止
                policy = "ask" if data.get("skip_failed_files", True) else "abort"
            self.on_file_error = policy
            self.skip_over_mb = max(0, int(data.get("skip_over_mb") or 0))
            self.auto_reconnect = bool(data.get("auto_reconnect", True))
            self.transfer_retries = max(0, min(10, int(data.get("transfer_retries", 3))))
            if not data.get("autostart_default_off"):
                # 旧版本默认开机共享，升级后统一改为默认关闭（只需迁移一次）
                self.auto_start_server = False
            shares_raw = data.get("shares", [])
            self.shares = [Share.from_dict(item) for item in shares_raw]
            self.code_hash = str(data.get("code_hash") or "")
            self.code_salt = str(data.get("code_salt") or _new_salt())
            if not self.code_hash:
                # 兼容旧版按目录设置的分享码：取第一个迁移为全局分享码
                for item in shares_raw:
                    if item.get("code_hash"):
                        self.code_hash = str(item["code_hash"])
                        self.code_salt = str(item.get("salt") or _new_salt())
                        break
            entries: dict[str, BlockedIP] = {}
            for item in data.get("blocked", []):
                entry = BlockedIP.from_dict(item)
                entry.share_id = "*"
                entries[entry.ip] = entry
            self.blocked = list(entries.values())

    def save(self) -> None:
        with self.lock:
            data = {
                "device_id": self.device_id,
                "device_name": self.device_name,
                "http_port": self.http_port,
                "discovery_port": self.discovery_port,
                "download_dir": self.download_dir,
                "auto_start_server": self.auto_start_server,
                "on_file_error": self.on_file_error,
                "skip_over_mb": self.skip_over_mb,
                "auto_reconnect": self.auto_reconnect,
                "transfer_retries": self.transfer_retries,
                "autostart_default_off": True,
                "code_salt": self.code_salt,
                "code_hash": self.code_hash,
                "shares": [s.to_dict() for s in self.shares],
                "blocked": [b.to_dict() for b in self.blocked],
            }
            tmp = self.path.with_suffix(".tmp")
            try:
                tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
                os.replace(tmp, self.path)
            except OSError:
                pass

    # ---------- 全局分享码 ----------
    @property
    def has_code(self) -> bool:
        return bool(self.code_hash)

    def set_code(self, code: str) -> None:
        """设置访问全部共享目录的统一分享码，留空表示不设防。"""
        code = (code or "").strip()
        self.code_salt = _new_salt()
        self.code_hash = _hash_code(code, self.code_salt) if code else ""

    def check_code(self, code: str) -> bool:
        if not self.has_code:
            return True
        return secrets.compare_digest(self.code_hash, _hash_code((code or "").strip(), self.code_salt))

    # ---------- 共享目录 ----------
    def enabled_shares(self) -> list[Share]:
        with self.lock:
            return [s for s in self.shares if s.enabled and Path(s.path).is_dir()]

    def find_share(self, share_id: str) -> Share | None:
        with self.lock:
            for s in self.shares:
                if s.id == share_id and s.enabled:
                    return s
        return None

    def add_share(self, path: str, alias: str = "") -> Share:
        share = Share(path=str(Path(path)), alias=alias)
        with self.lock:
            self.shares.append(share)
        self.save()
        return share

    def remove_share(self, share_id: str) -> None:
        with self.lock:
            self.shares = [s for s in self.shares if s.id != share_id]
            self.blocked = [b for b in self.blocked if b.share_id != share_id]
        self.save()

    # ---------- 拒绝名单 ----------
    def is_blocked(self, ip: str, share_id: str) -> bool:
        with self.lock:
            return any(b.ip == ip and b.share_id in ("*", share_id) for b in self.blocked)

    def block(self, ip: str, share_id: str, failures: int) -> BlockedIP:
        with self.lock:
            for b in self.blocked:
                if b.ip == ip and b.share_id == share_id:
                    b.since = time.time()
                    b.failures = failures
                    entry = b
                    break
            else:
                entry = BlockedIP(ip=ip, share_id=share_id, failures=failures)
                self.blocked.append(entry)
        self.save()
        return entry

    def unblock(self, ip: str | None = None, share_id: str | None = None) -> None:
        with self.lock:
            self.blocked = [
                b for b in self.blocked
                if not ((ip is None or b.ip == ip) and (share_id is None or b.share_id == share_id))
            ]
        self.save()
