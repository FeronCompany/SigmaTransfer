"""传输执行：进度、速度、暂停、取消、跳过异常文件与结果回调。"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from tkinter import messagebox
from typing import Any, Callable

from ..client import Cancelled, PauseGate, PeerClient, RemoteError
from ..network import format_size
from .dialogs import ask_file_error

MAX_SKIP_DETAILS = 10

_REASON_TEXT = {
    "no_permission": "对方没有读取权限或被占用",
    "not_found": "文件不存在或已被移动",
    "share_not_found": "共享目录已被移除",
    "need_auth": "分享码已失效",
    "blocked": "已被对方拒绝访问",
    "read_only": "对方共享为只读",
    "too_large": "文件过大",
    "io_error": "写入失败（磁盘空间或路径过长）",
    "bad_name": "远程文件名称不合法",
}


class AbortedByUser(Exception):
    """用户在失败提示中选择「放弃剩余传输」。"""


def _safe_name(name: str) -> str:
    """防止对端返回的名称在本地构造出越界路径。"""
    cleaned = name.strip()
    if not cleaned or cleaned in (".", "..") or any(sep in cleaned for sep in ("/", "\\")):
        raise RemoteError(0, "bad_name", f"远程文件名称不合法：{name!r}")
    return cleaned


def _describe(exc: Exception) -> str:
    """把异常转成用户能看懂的一句话，用于跳过原因。"""
    if isinstance(exc, RemoteError):
        return _REASON_TEXT.get(exc.code, exc.message or str(exc))
    if isinstance(exc, PermissionError):
        return "没有访问权限"
    if isinstance(exc, FileNotFoundError):
        return "文件不存在"
    if isinstance(exc, FileExistsError):
        return "同名文件已存在"
    if isinstance(exc, OSError):
        return f"系统错误：{exc}"
    return str(exc) or exc.__class__.__name__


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
            if text != self._progress_text:
                self._progress_text = text
                self._apply_progress_text()
        else:
            if not self._indeterminate:
                self.progress.configure(mode="indeterminate")
                self.progress.start(14)
                self._indeterminate = True
            text = f"已传输 {format_size(done)}"
            if text != self._progress_text:
                self._progress_text = text
                self._apply_progress_text()

    def _apply_progress_text(self) -> None:
        if self.transfer_pause is not None and self.transfer_pause.paused:
            self.progress_var.set(f"已暂停 · {self._progress_text}" if self._progress_text else "已暂停")
        else:
            self.progress_var.set(self._progress_text)

    def _reset_progress(self) -> None:
        if self._indeterminate:
            self.progress.stop()
            self._indeterminate = False
        self.progress.configure(mode="determinate", value=0)
        self._last_progress = (time.time(), 0)
        self._speed = 0.0
        self._progress_text = ""

    # ---------------- 暂停 ----------------
    def _toggle_pause(self) -> None:
        gate = self.transfer_pause
        if gate is None:
            return
        if gate.paused:
            gate.resume()
            self.pause_btn.configure(text="暂停")
            # 重置测速起点，避免暂停时长被算进速度
            self._last_progress = (time.time(), self._last_progress[1])
            self._apply_progress_text()
            self._set_footer("已继续传输…")
            self.ctx.log("传输已继续")
        else:
            gate.pause()
            self.pause_btn.configure(text="继续")
            self.progress_var.set(f"已暂停 · {self._progress_text}" if self._progress_text else "已暂停，点击「继续」恢复")
            self._set_footer("传输已暂停，点击「继续」恢复")
            self.ctx.log("传输已暂停")

    def _checkpoint(self, cancel: threading.Event) -> None:
        """在每个文件开始前响应暂停/取消。"""
        if self.transfer_pause is not None:
            self.transfer_pause.wait(cancel)
        if cancel.is_set():
            raise Cancelled("已取消")

    # ---------------- 异常文件处理 ----------------
    @property
    def _error_policy(self) -> str:
        """ask：每次询问；skip：自动跳过；abort：立即停止整批传输。"""
        policy = str(getattr(self.ctx.config, "on_file_error", "ask") or "ask").lower()
        return policy if policy in ("ask", "skip", "abort") else "ask"

    @property
    def _retries(self) -> int:
        return int(getattr(self.ctx.config, "transfer_retries", 3))

    def _resolve_file_error(self, name: str, exc: Exception, attempt: int, remaining: int) -> str:
        """单文件失败后决定：retry 重试该项 / skip 跳过继续 / abort 放弃剩余。"""
        reason = _describe(exc)
        self.ctx.log(f"传输失败「{name}」：{reason}")
        if self._error_choice is not None:
            return self._error_choice
        policy = self._error_policy
        if policy == "skip":
            return "skip"
        if policy == "abort":
            return "abort"
        return self._ask_file_error(name, reason, attempt, remaining)

    def _ask_file_error(self, name: str, reason: str, attempt: int, remaining: int) -> str:
        """工作线程里弹窗询问用户（切到界面线程执行），等待选择结果。"""
        self._post_hint(f"「{name}」传输失败，等待选择…")
        box: dict[str, Any] = {"choice": "skip"}
        done = threading.Event()

        def show() -> None:
            try:
                choice, apply_rest = ask_file_error(self, name, reason, attempt, remaining)
            except Exception:  # noqa: BLE001 - 弹窗异常时按跳过处理，避免卡死传输线程
                choice, apply_rest = "skip", False
            box["choice"] = choice
            if apply_rest and choice != "retry":
                # 「重试」只对当前文件有意义，不套用到后续失败项
                self._error_choice = choice
            done.set()

        self._post(show)
        while not done.wait(0.2):
            if self.transfer_cancel is not None and self.transfer_cancel.is_set():
                return "abort"
        return str(box["choice"])

    def _size_limit_reason(self, size: int) -> str:
        limit = int(getattr(self.ctx.config, "skip_over_mb", 0) or 0)
        if limit > 0 and size > limit * 1024 * 1024:
            return f"超过 {limit} MB 上限"
        return ""

    def _record_skip(self, name: str, reason: str) -> None:
        self._skipped.append((name, reason))
        self.ctx.log(f"跳过「{name}」：{reason}")

    # ---------------- 生命周期 ----------------
    def _begin_transfer(self, title: str) -> Any:
        if self.transferring:
            messagebox.showinfo("提示", "已有传输任务在进行中，请稍候。", parent=self)
            return None
        if self.current_peer is None:
            return None
        self.transferring = True
        self.transfer_cancel = threading.Event()
        self.transfer_pause = PauseGate()
        self._skipped = []
        self._error_choice = None
        self._reset_progress()
        self.progress_var.set(title)
        self.cancel_btn.configure(state="normal")
        self.pause_btn.configure(state="normal", text="暂停")
        self._update_action_state()
        return self.transfer_cancel

    def _finish_transfer(
        self,
        ok: bool,
        message: str,
        refresh: bool,
        cancelled: bool = False,
        skipped: list[tuple[str, str]] | None = None,
    ) -> None:
        self.transferring = False
        self.transfer_cancel = None
        self.transfer_pause = None
        self.cancel_btn.configure(state="disabled")
        self.pause_btn.configure(state="disabled", text="暂停")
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
            text = message + (self._skipped_text(skipped) if skipped else "")
            messagebox.showerror("传输失败", text, parent=self)
        elif ok and skipped:
            messagebox.showwarning(
                "已跳过异常文件",
                f"{message}{self._skipped_text(skipped)}\n\n"
                "详细信息见「传输记录」。可在「设置 → 传输选项 → 遇到文件错误时」改为自动跳过或立即停止。",
                parent=self,
            )
        if refresh:
            self._refresh_view(silent=False)

    @staticmethod
    def _skipped_text(skipped: list[tuple[str, str]]) -> str:
        lines = "\n".join(f"· {name}：{reason}" for name, reason in skipped[:MAX_SKIP_DETAILS])
        more = ""
        if len(skipped) > MAX_SKIP_DETAILS:
            more = f"\n… 另有 {len(skipped) - MAX_SKIP_DETAILS} 个未列出"
        return f"\n\n以下 {len(skipped)} 个项目因异常被跳过：\n\n{lines}{more}"

    def _cancel_transfer(self) -> None:
        if self.transfer_cancel is not None:
            self.transfer_cancel.set()
            if self.transfer_pause is not None:
                self.transfer_pause.resume()
            self.progress_var.set("正在取消…")

    def _spawn_transfer(self, work: Callable[[], str], refresh: bool) -> None:
        skipped = self._skipped

        def runner() -> None:
            try:
                message = work()
            except Cancelled:
                self._post(lambda: self._finish_transfer(False, "传输已取消", False, cancelled=True))
            except AbortedByUser as exc:
                # 用户主动放弃剩余项：不再弹错误框，仅在页脚与进度区说明
                self._post(lambda msg=str(exc): self._finish_transfer(False, msg, False, cancelled=True))
            except RemoteError as exc:
                self._post(lambda msg=str(exc): self._finish_transfer(False, msg, False, skipped=list(skipped)))
            except Exception as exc:  # noqa: BLE001
                self._post(lambda msg=f"传输失败：{exc}": self._finish_transfer(False, msg, False, skipped=list(skipped)))
            else:
                self._post(lambda: self._finish_transfer(True, message, refresh, skipped=list(skipped)))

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
                    size = int(entry.get("size") or 0)
                    limit = self._size_limit_reason(size)
                    if limit:
                        self._record_skip(rel, limit)
                        continue
                    files.append((share_id, rel, dest, size))
            if has_dir:
                stats["total"] = sum(size for _sid, _rel, _dest, size in files)
                self._post_hint("正在创建本地目录…")
            for directory in dirs:
                try:
                    directory.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    if self._error_policy == "abort":
                        raise RemoteError(0, "io_error", f"创建本地目录失败：{exc}") from None
                    self._record_skip(str(directory), f"创建目录失败：{_describe(exc)}")
            ok_files = 0
            for index, (share_id, rel, dest, size) in enumerate(files):
                self._checkpoint(cancel)
                attempt = 0
                while True:
                    attempt += 1
                    cb = self._progress_cb(stats["total"], counter)
                    try:
                        client.download(
                            share_id,
                            rel,
                            token,
                            dest,
                            progress=cb,
                            cancel=cancel,
                            pause=self.transfer_pause,
                            retries=self._retries,
                        )
                    except Cancelled:
                        raise
                    except Exception as exc:  # noqa: BLE001 - 由用户决定重试或跳过
                        action = self._resolve_file_error(rel, exc, attempt, len(files) - index - 1)
                        if action == "retry":
                            continue
                        if action == "skip":
                            self._record_skip(rel, _describe(exc))
                            break
                        raise AbortedByUser(
                            f"已放弃剩余传输（「{rel}」失败：{_describe(exc)}，"
                            f"已完成 {ok_files} 个文件）"
                        ) from None
                    ok_files += 1
                    counter["done"] += size
                    self.ctx.log(f"下载完成「{rel}」-> {dest}")
                    break
            return self._download_summary(ok_files, len(dirs), folder, len(files))

        self._set_footer("正在下载…")
        self._spawn_transfer(work, refresh=False)
        return True

    @staticmethod
    def _download_summary(files: int, dirs: int, folder: Path | None, planned: int = 0) -> str:
        parts = [f"{files} 个文件"]
        if dirs:
            parts.append(f"{dirs} 个文件夹")
        if planned and files < planned:
            parts.append(f"跳过 {planned - files} 个")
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
        """递归遍历远程目录，收集文件与子目录；不可读的目录会被跳过。"""
        self._checkpoint(cancel)
        try:
            data = client.list_dir(share_id, remote_rel, token)
        except Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - 无权限等异常按配置跳过
            if self._error_policy == "abort":
                raise
            self._record_skip(remote_rel or "/", f"无法读取目录：{_describe(exc)}")
            return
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
                size = int(item.get("size") or 0)
                limit = self._size_limit_reason(size)
                if limit:
                    self._record_skip(child_rel, limit)
                    continue
                files.append((share_id, child_rel, local_child, size))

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
        total_expected = 0
        for path in paths:
            try:
                total_expected += path.stat().st_size
            except OSError:
                continue
        counter = {"done": 0}

        def work() -> str:
            done_files = 0
            for index, path in enumerate(paths):
                self._checkpoint(cancel)
                name = path.name
                rel = f"{base_path}/{name}" if base_path else name
                attempt = 0
                while True:
                    attempt += 1
                    try:
                        size = path.stat().st_size
                    except OSError as exc:
                        action = self._resolve_file_error(name, exc, attempt, len(paths) - index - 1)
                        if action == "retry":
                            continue
                        if action == "skip":
                            self._record_skip(name, _describe(exc))
                            break
                        raise AbortedByUser(f"已放弃剩余传输（「{name}」读取失败：{_describe(exc)}）") from None
                    limit = self._size_limit_reason(size)
                    if limit:
                        # 大小上限是用户设定的规则，直接跳过（不询问）
                        self._record_skip(name, limit)
                        break
                    cb = self._progress_cb(total_expected, counter)
                    try:
                        client.upload(
                            share_id,
                            rel,
                            token,
                            path,
                            progress=cb,
                            cancel=cancel,
                            pause=self.transfer_pause,
                            retries=self._retries,
                        )
                    except Cancelled:
                        raise
                    except Exception as exc:  # noqa: BLE001 - 由用户决定重试或跳过
                        action = self._resolve_file_error(name, exc, attempt, len(paths) - index - 1)
                        if action == "retry":
                            continue
                        if action == "skip":
                            self._record_skip(name, _describe(exc))
                            break
                        raise AbortedByUser(
                            f"已放弃剩余传输（「{name}」失败：{_describe(exc)}，已完成 {done_files} 个文件）"
                        ) from None
                    done_files += 1
                    counter["done"] += size
                    self.ctx.log(f"上传完成「{name}」")
                    break
            message = f"已上传 {done_files} 个文件"
            if done_files < len(paths):
                message += f"，跳过 {len(paths) - done_files} 个"
            return message

        self._set_footer("正在上传…")
        self._spawn_transfer(work, refresh=True)
