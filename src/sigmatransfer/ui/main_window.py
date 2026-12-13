"""SigmaTransfer 主窗口：外观、轮询与网络服务生命周期。"""

from __future__ import annotations

import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk
from typing import Any, Callable

from .. import APP_TITLE, APP_VERSION
from ..app import AppContext
from ..client import PauseGate
from ..network import local_ipv4_addresses
from .access_tab import AccessTabMixin
from .icon import apply_window_icon
from .settings_tab import SettingsTabMixin
from .shares_tab import SharesTabMixin
from .transfer import TransferMixin

FONT_UI = ("Microsoft YaHei UI", 9)
FONT_BOLD = ("Microsoft YaHei UI", 9, "bold")
FONT_TITLE = ("Microsoft YaHei UI", 15, "bold")
COLOR_HEADER_BG = "#0f2942"
COLOR_HEADER_FG = "#eaf2fb"
COLOR_HEADER_SUB = "#93b0c9"
COLOR_MUTED = "#6b7785"


class MainWindow(SharesTabMixin, AccessTabMixin, TransferMixin, SettingsTabMixin, tk.Tk):
    def __init__(self, ctx: AppContext) -> None:
        super().__init__()
        self.ctx = ctx
        self.ui_queue: "queue.Queue[Callable[[], None]]" = queue.Queue()

        self.current_peer: Any = None
        self.current_share: dict[str, Any] | None = None
        self.current_path: str = ""
        self.entries: dict[str, dict[str, Any]] = {}
        self.tokens: dict[str, str] = {}
        self.peer_info_cache: dict[str, dict[str, Any]] = {}
        self.manual_peers: dict[str, Any] = {}
        self.peer_rows: dict[str, Any] = {}
        self.list_seq = 0
        self.transferring = False
        self.transfer_cancel: threading.Event | None = None
        self.transfer_pause: PauseGate | None = None
        self._skipped: list[tuple[str, str]] = []
        self._error_choice: str | None = None
        self._reconnect: dict[str, Any] | None = None
        self._indeterminate = False
        self._last_progress = (0.0, 0)
        self._speed = 0.0
        self._progress_text = ""
        self._peer_signature: tuple[Any, ...] | None = None
        self._remote_signature: tuple[Any, ...] | None = None
        self._share_signature: tuple[Any, ...] | None = None
        self._remote_refresh_at = 0.0
        self._silent_failures = 0
        self._offline_notified: set[str] = set()
        self.info_seq = 0
        self._info_pending = False
        self._auth_prompt_open = False
        self._gossip_at: dict[str, float] = {}

        self.title(APP_TITLE)
        apply_window_icon(self)
        self.geometry("1160x740")
        self.minsize(1000, 650)
        self._init_style()
        self._build_header()
        self._build_body()
        self._build_footer()
        self.protocol("WM_DELETE_WINDOW", self._on_close)

        self._refresh_shares()
        self._refresh_peers()
        self._refresh_blocked()
        self._refresh_server_status()
        self.after(120, self._poll)
        self.after(2000, self._auto_tick)
        self.bind_all("<F5>", lambda _e: self._manual_refresh())

        self.after(60, self._bootstrap)

    # ================= 外观 =================
    def _init_style(self) -> None:
        style = ttk.Style(self)
        for name in ("vista", "winnative", "clam"):
            if name in style.theme_names():
                style.theme_use(name)
                break
        style.configure(".", font=FONT_UI)
        style.configure("Treeview", rowheight=25, font=FONT_UI)
        style.configure("Treeview.Heading", font=FONT_BOLD)
        style.configure("TNotebook.Tab", padding=(16, 7))
        style.configure("Accent.TButton", font=FONT_BOLD)
        style.configure("Hint.TLabel", foreground=COLOR_MUTED)
        style.configure("TLabelframe.Label", font=FONT_BOLD)

    def _build_header(self) -> None:
        header = tk.Frame(self, bg=COLOR_HEADER_BG, height=78)
        header.pack(fill="x")
        header.pack_propagate(False)
        left = tk.Frame(header, bg=COLOR_HEADER_BG)
        left.pack(side="left", padx=18, pady=10)
        tk.Label(left, text="SigmaTransfer", bg=COLOR_HEADER_BG, fg=COLOR_HEADER_FG, font=FONT_TITLE).pack(anchor="w")
        tk.Label(
            left,
            text="西格玛传输器 · 局域网私密传输 · 分享码访问保护",
            bg=COLOR_HEADER_BG,
            fg=COLOR_HEADER_SUB,
            font=("Microsoft YaHei UI", 8),
        ).pack(anchor="w")

        right = tk.Frame(header, bg=COLOR_HEADER_BG)
        right.pack(side="right", padx=18, pady=10)
        self.status_dot = tk.Label(right, text="●", bg=COLOR_HEADER_BG, fg="#e67e22", font=("Microsoft YaHei UI", 11))
        self.status_dot.pack(side="left", padx=(0, 6))
        self.status_text = tk.Label(right, text="服务未启动", bg=COLOR_HEADER_BG, fg=COLOR_HEADER_FG, font=FONT_UI)
        self.status_text.pack(side="left")
        self.address_text = tk.Label(right, text="", bg=COLOR_HEADER_BG, fg=COLOR_HEADER_SUB, font=("Consolas", 9))
        self.address_text.pack(side="left", padx=(14, 0))

        self.power_btn = tk.Button(
            right,
            text="开启共享",
            command=self._toggle_server,
            bg="#1f9d55",
            fg="#ffffff",
            activebackground="#17834a",
            activeforeground="#ffffff",
            font=("Microsoft YaHei UI", 12, "bold"),
            relief="flat",
            bd=0,
            padx=30,
            pady=9,
            cursor="hand2",
            highlightthickness=0,
        )
        self.power_btn.pack(side="right", padx=(20, 0))

    def _build_body(self) -> None:
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=10, pady=(10, 0))
        self._build_shares_tab()
        self._build_access_tab()
        self._build_log_tab()
        self._build_settings_tab()

    def _build_footer(self) -> None:
        bar = ttk.Frame(self, padding=(12, 5))
        bar.pack(fill="x")
        self.footer_var = tk.StringVar(value="就绪")
        ttk.Label(bar, textvariable=self.footer_var, style="Hint.TLabel").pack(side="left")
        ttk.Label(bar, text=f"v{APP_VERSION}", style="Hint.TLabel").pack(side="right")

    def _set_footer(self, message: str) -> None:
        self.footer_var.set(message)

    # ================= 网络服务 =================
    def _bootstrap(self) -> None:
        """设备发现始终启动；共享按配置决定是否自动开启。"""
        self.ctx.start_discovery()
        self._refresh_peers()
        if self.ctx.config.auto_start_server:
            self._start_network()
        else:
            self._set_footer("共享已关闭 · 仍可浏览并下载他人共享，点击右上角「开启共享」开始分享本机目录")

    def _start_network(self) -> None:
        self._set_footer("正在开启共享…")
        ok, error = self.ctx.start_network()
        self._refresh_server_status()
        self._refresh_shares()
        if not ok:
            self._set_footer("共享服务启动失败")
            messagebox.showerror("启动失败", error or "端口被占用", parent=self)

    def _toggle_server(self) -> None:
        if self.ctx.server.running:
            if not messagebox.askyesno(
                "结束共享",
                "确定结束共享吗？\n\n局域网内其他设备将立即无法发现本机，正在进行的传输会中断。",
                parent=self,
            ):
                return
            self.ctx.stop_sharing()
            self.ctx.log("共享已结束")
            self._set_footer("共享已结束，局域网内其他设备无法再访问本机（仍可访问他人共享）")
        else:
            self._start_network()
        self._refresh_server_status()
        self._refresh_peers()

    def _refresh_self_status(self) -> None:
        count = len(self.ctx.config.enabled_shares())
        if self.ctx.server.running:
            self.self_status_var.set(f"本机：共享中 · {count} 个文件夹（本机不会出现在下方列表中）")
        else:
            self.self_status_var.set("本机：共享已关闭（本机不会出现在下方列表中）")

    def _refresh_server_status(self) -> None:
        running = self.ctx.server.running
        if running:
            ips = "、".join(local_ipv4_addresses()) or "127.0.0.1"
            self.status_dot.configure(fg="#2ecc71")
            self.status_text.configure(text=f"共享中 · TCP {self.ctx.server.port}")
            self.address_text.configure(text=ips)
            self.power_btn.configure(text="■  结束共享", bg="#c0392b", activebackground="#a93226")
        else:
            self.status_dot.configure(fg="#7f8c8d")
            self.status_text.configure(text="共享已关闭")
            self.address_text.configure(text="")
            self.power_btn.configure(text="▶  开启共享", bg="#1f9d55", activebackground="#17834a")
        self._refresh_self_status()
        self.ctx.config.save()

    # ================= 异步与事件 =================
    def _post(self, fn: Callable[[], None]) -> None:
        self.ui_queue.put(fn)

    def _run_async(
        self,
        work: Callable[[], Any],
        on_ok: Callable[[Any], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        def runner() -> None:
            try:
                result = work()
            except Exception as exc:  # noqa: BLE001 - 统一转交界面处理
                # 注意：except 结束后 exc 会被删除，闭包必须用默认参数立即绑定
                def fail(error: Exception = exc) -> None:
                    if on_error is not None:
                        on_error(error)
                    else:
                        self._show_error(error)

                self._post(fail)
            else:
                if on_ok is not None:
                    self._post(lambda: on_ok(result))

        threading.Thread(target=runner, daemon=True).start()

    def _show_error(self, exc: Exception) -> None:
        messagebox.showerror("操作失败", str(exc), parent=self)

    def _poll(self) -> None:
        try:
            while True:
                callback = self.ui_queue.get_nowait()
                callback()
        except queue.Empty:
            pass
        except Exception as exc:  # noqa: BLE001
            self._show_error(exc)

        try:
            while True:
                kind, payload = self.ctx.events.get_nowait()
                self._handle_event(kind, payload)
        except queue.Empty:
            pass

        lines: list[str] = []
        try:
            while True:
                lines.append(self.ctx.log_queue.get_nowait())
        except queue.Empty:
            pass
        for line in lines:
            self._append_log(line)
        self.after(120, self._poll)

    # ================= 自动刷新 =================
    def _auto_tick(self) -> None:
        """周期性刷新设备列表，并在浏览页空闲时自动同步远程目录。"""
        try:
            self._refresh_peers()
            self._check_current_peer_online()
            self._gossip_peers()
            if self._should_auto_refresh_remote():
                self._remote_refresh_at = time.time() + 6.0
                self._refresh_view(silent=True)
        except Exception as exc:  # noqa: BLE001
            self.ctx.log(f"自动刷新异常：{exc}")
        self.after(2500, self._auto_tick)

    def _should_auto_refresh_remote(self) -> bool:
        if self.current_peer is None or self.transferring:
            return False
        if self._reconnect is not None:
            # 重连过程中暂停自动刷新，避免与重连请求互相干扰
            return False
        if time.time() < self._remote_refresh_at:
            return False
        if self.state() == "iconic" or self.grab_current() is not None:
            return False
        try:
            return self.notebook.index(self.notebook.select()) == 1
        except tk.TclError:
            return False

    def _manual_refresh(self) -> None:
        self._refresh_peers(force=True)
        if self._reconnect is not None:
            # 正在自动重连时按 F5 立即重试一次
            self._attempt_reconnect()
            return
        if self.current_peer is not None:
            self._remote_refresh_at = time.time() + 6.0
            self._refresh_view(silent=False)

    def _handle_event(self, kind: str, payload: object) -> None:
        if kind == "peers":
            self._refresh_peers()
            self._check_current_peer_online()
            self._gossip_peers()
        elif kind == "blocked" and isinstance(payload, dict):
            self._refresh_blocked()
            ip = str(payload.get("ip", ""))
            self._set_footer(f"已拒绝来自 {ip} 的访问")
            messagebox.showwarning(
                "已拒绝访问",
                f"客户端 {ip} 连续 3 次输错分享码，已加入拒绝名单。\n可在「共享目录」页下方解除限制。",
                parent=self,
            )

    # ================= 关闭 =================
    def _on_close(self) -> None:
        if self.transferring:
            if not messagebox.askyesno("正在传输", "当前有传输任务，确定退出吗？", parent=self):
                return
            if self.transfer_cancel is not None:
                self.transfer_cancel.set()
            if self.transfer_pause is not None:
                self.transfer_pause.resume()
        self._stop_reconnect()
        try:
            self.ctx.shutdown()
        except Exception:  # noqa: BLE001
            pass
        self.destroy()
