"""传输执行：进度、速度、取消与结果回调。"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from tkinter import messagebox
from typing import Any, Callable

from ..client import Cancelled, PeerClient, RemoteError
from ..network import format_size


def _safe_name(name: str) -> str:
    """防止对端返回的名称在本地构造出越界路径。"""
    cleaned = name.strip()
    if not cleaned or cleaned in (".", "..") or any(sep in cleaned for sep in ("/", "\\")):
        raise RemoteError(0, "bad_name", f"远程文件名称不合法：{name!r}")
    return cleaned


class TransferMixin:
    ctx: Any

    # ---------------- 进度显示 ----------------
    def _post_progress(self, done: int, total: int) -> None:
        self._post(lambda: self._update_progress(done, total))

    def _post_hint(self, text: str) -> None:
        self._post(lambda: self.progress_var.set(text))

    def _update_progress(self, done: int, total: int) -> None:
        if total > 0:
            if self._indeterminate:
                self.progress.stop()
                self.progress.configure(mode="determinate")
                self._indeterminate = False
            pct = min(100.0, done * 100.0 / total)
            self.progress.configure(value=pct)
            now = time.time()
            last_t, last_done = self._last_progress
            elapsed = now - last_t
            if elapsed >= 0.5:
                instant = max(0.0, (done - last_done) / elapsed)
                # 指数平滑，避免速度读数频繁跳动
                self._speed = instant if self._speed <= 0 else self._speed * 0.6 + instant * 0.4
                self._last_progress = (now, done)
            else:
                self._last_progress = (last_t, last_done)
            speed_text = f" · {format_size(self._speed)}/s" if self._speed > 0 else ""
            text = f"{format_size(done)} / {format_size(total)}（{pct:.0f}%）{speed_text}"
            if text != self.progress_var.get():
                self.progress_var.set(text)
        else:
            if not self._indeterminate:
                self.progress.configure(mode="indeterminate")
                self.progress.start(14)
                self._indeterminate = True
            text = f"已传输 {format_size(done)}"
            if text != self.progress_var.get():
                self.progress_var.set(text)

    def _reset_progress(self) -> None:
        if self._indeterminate:
            self.progress.stop()
            self._indeterminate = False
        self.progress.configure(mode="determinate", value=0)
        self._last_progress = (time.time(), 0)
        self._speed = 0.0

    # ---------------- 生命周期 ----------------
    def _begin_transfer(self, title: str) -> Any:
        if self.transferring:
            messagebox.showinfo("提示", "已有传输任务在进行中，请稍候。", parent=self)
            return None
        if self.current_peer is None:
            return None
        self.transferring = True
        self.transfer_cancel = threading.Event()
        self._reset_progress()
        self.progress_var.set(title)
        self.cancel_btn.configure(state="normal")
        self._update_action_state()
        return self.transfer_cancel

    def _finish_transfer(self, ok: bool, message: str, refresh: bool, cancelled: bool = False) -> None:
        self.transferring = False
        self.transfer_cancel = None
        self.cancel_btn.configure(state="disabled")
        if self._indeterminate:
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self._indeterminate = False
        if ok:
            self.progress.configure(value=100)
            self.progress_var.set(message)
        else:
            # 取消或失败后进度条清零，避免残留上一次的百分比
            self.progress.configure(value=0)
            self.progress_var.set("" if cancelled else message)
        self._set_footer(message)
        self._update_action_state()
        if not ok and not cancelled:
            messagebox.showerror("传输失败", message, parent=self)
        if refresh:
            self._refresh_view(silent=False)

    def _cancel_transfer(self) -> None:
        if self.transfer_cancel is not None:
            self.transfer_cancel.set()
            self.progress_var.set("正在取消…")

    def _spawn_transfer(self, work: Callable[[], str], refresh: bool) -> None:
        def runner() -> None:
            try:
                message = work()
            except Cancelled:
                self._post(lambda: self._finish_transfer(False, "传输已取消", False, cancelled=True))
            except RemoteError as exc:
                self._post(lambda msg=str(exc): self._finish_transfer(False, msg, False))
            except Exception as exc:  # noqa: BLE001
                self._post(lambda msg=f"传输失败：{exc}": self._finish_transfer(False, msg, False))
            else:
                self._post(lambda: self._finish_transfer(True, message, refresh))

        threading.Thread(target=runner, daemon=True).start()

    def _progress_cb(self, total_expected: int, counter: dict[str, int]) -> Callable[[int, int], None]:
        last = {"t": 0.0}

        def cb(done: int, total: int) -> None:
            now = time.time()
            if now - last["t"] < 0.2 and total > 0 and done < total:
                return
            last["t"] = now
            overall_total = total_expected or total
            self._post_progress(counter["done"] + done, overall_total)

        return cb

    # ---------------- 下载（支持整目录递归拷贝） ----------------
    def _start_download(self, entries: list[dict[str, Any]], folder: Path | None, save_as: Path | None = None) -> bool:
        if self.current_peer is None:
            return False
        cancel = self._begin_transfer("准备下载…")
        if cancel is None:
            return False
        peer = self.current_peer
        token = self.tokens.get(self._token_key(self.current_share), "")
        client = PeerClient(peer.ip, peer.port)
        base_path = self.current_path
        if save_as is not None:
            folder = save_as.parent
        target_root = folder or Path(".")
        has_dir = any(e.get("is_dir") for e in entries)
        stats = {"total": sum(int(e.get("size") or 0) for e in entries if not e.get("is_dir"))}
        counter = {"done": 0}

        def work() -> str:
            files: list[tuple[str, str, Path, int]] = []
            dirs: list[Path] = []
            if has_dir:
                self._post_progress(0, 0)
                self._post_hint("正在统计远程目录…")
            for entry in entries:
                name = str(entry.get("name") or "")
                if not name:
                    continue
                entry_share = entry.get("share") or self.current_share
                if entry_share is None:
                    continue
                share_id = str(entry_share.get("id"))
                if entry.get("virtual"):
                    rel = ""  # 直接拷贝整个共享根目录
                else:
                    rel = f"{base_path}/{name}" if base_path else name
                if entry.get("is_dir"):
                    local_top = target_root / _safe_name(name)
                    dirs.append(local_top)
                    self._collect_remote(client, share_id, token, rel, local_top, files, dirs, cancel)
                else:
                    dest = save_as if (save_as is not None and len(entries) == 1) else target_root / _safe_name(name)
                    files.append((share_id, rel, dest, int(entry.get("size") or 0)))
            if has_dir:
                stats["total"] = sum(size for _sid, _rel, _dest, size in files)
                self._post_hint("正在创建本地目录…")
            for directory in dirs:
                directory.mkdir(parents=True, exist_ok=True)
            for share_id, rel, dest, size in files:
                if cancel.is_set():
                    raise Cancelled("已取消")
                cb = self._progress_cb(stats["total"], counter)
                client.download(share_id, rel, token, dest, progress=cb, cancel=cancel)
                counter["done"] += size
                self.ctx.log(f"下载完成「{rel}」-> {dest}")
            return self._download_summary(len(files), len(dirs), folder)

        self._set_footer("正在下载…")
        self._spawn_transfer(work, refresh=False)
        return True

    @staticmethod
    def _download_summary(files: int, dirs: int, folder: Path | None) -> str:
        parts = [f"{files} 个文件"]
        if dirs:
            parts.append(f"{dirs} 个文件夹")
        text = "已下载 " + "、".join(parts)
        return f"{text} 到 {folder}" if folder else text

    def _collect_remote(
        self,
        client: PeerClient,
        share_id: str,
        token: str,
        remote_rel: str,
        local_dir: Path,
        files: list[tuple[str, str, Path, int]],
        dirs: list[Path],
        cancel: threading.Event,
    ) -> None:
        """递归遍历远程目录，收集文件与子目录。"""
        if cancel.is_set():
            raise Cancelled("已取消")
        data = client.list_dir(share_id, remote_rel, token)
        for item in data.get("entries", []):
            name = str(item.get("name") or "")
            if not name:
                continue
            child_rel = f"{remote_rel}/{name}" if remote_rel else name
            local_child = local_dir / _safe_name(name)
            if item.get("is_dir"):
                dirs.append(local_child)
                self._collect_remote(client, share_id, token, child_rel, local_child, files, dirs, cancel)
            else:
                files.append((share_id, child_rel, local_child, int(item.get("size") or 0)))

    # ---------------- 上传 ----------------
    def _start_upload(self, paths: list[Path]) -> None:
        if self.current_peer is None or self.current_share is None:
            return
        cancel = self._begin_transfer("准备上传…")
        if cancel is None:
            return
        peer, share = self.current_peer, self.current_share
        share_id = str(share.get("id"))
        token = self.tokens.get(self._token_key(share), "")
        client = PeerClient(peer.ip, peer.port)
        base_path = self.current_path
        total_expected = sum(p.stat().st_size for p in paths if p.exists())
        counter = {"done": 0}

        def work() -> str:
            for path in paths:
                name = path.name
                rel = f"{base_path}/{name}" if base_path else name
                cb = self._progress_cb(total_expected, counter)
                client.upload(share_id, rel, token, path, progress=cb, cancel=cancel)
                counter["done"] += path.stat().st_size
                self.ctx.log(f"上传完成「{name}」")
            return f"已上传 {len(paths)} 个文件"

        self._set_footer("正在上传…")
        self._spawn_transfer(work, refresh=True)
