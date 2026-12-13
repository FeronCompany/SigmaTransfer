"""局域网访问页：发现设备、输入分享码、浏览与操作远程目录。"""

from __future__ import annotations

import shutil
import tempfile
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from ..client import PeerClient, RemoteError
from ..discovery import Peer
from ..network import format_size
from .dialogs import TextEditorDialog, prompt_code, prompt_connect, prompt_text

FONT_BOLD = ("Microsoft YaHei UI", 9, "bold")
FONT_MONO = ("Consolas", 9)
MAX_EDIT_SIZE = 2 * 1024 * 1024
RECONNECT_LIMIT = 8
RECONNECT_INTERVAL_MS = 2000


class AccessTabMixin:
    ctx: Any

    # ---------------- 界面 ----------------
    def _build_access_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="局域网访问")

        paned = ttk.Panedwindow(tab, orient="horizontal")
        paned.pack(fill="both", expand=True)

        left = ttk.Frame(paned, padding=(0, 0, 8, 0))
        paned.add(left, weight=1)
        head = ttk.Frame(left)
        head.pack(fill="x")
        ttk.Label(head, text="局域网设备", font=FONT_BOLD).pack(side="left")
        self.peer_count_var = tk.StringVar(value="0 台")
        ttk.Label(head, textvariable=self.peer_count_var, style="Hint.TLabel").pack(side="right")
        self.self_status_var = tk.StringVar(value="本机：共享已关闭")
        ttk.Label(left, textvariable=self.self_status_var, style="Hint.TLabel").pack(anchor="w", pady=(2, 0))
        peer_box = ttk.Frame(left)
        peer_box.pack(fill="both", expand=True, pady=(6, 6))
        self.peer_tree = ttk.Treeview(peer_box, columns=("addr",), show="tree headings", selectmode="browse")
        self.peer_tree.heading("#0", text="设备")
        self.peer_tree.heading("addr", text="地址")
        self.peer_tree.column("#0", width=150, anchor="w")
        self.peer_tree.column("addr", width=140, anchor="w")
        pscroll = ttk.Scrollbar(peer_box, orient="vertical", command=self.peer_tree.yview)
        self.peer_tree.configure(yscrollcommand=pscroll.set)
        self.peer_tree.pack(side="left", fill="both", expand=True)
        pscroll.pack(side="right", fill="y")
        self.peer_tree.bind("<<TreeviewSelect>>", self._on_peer_select)
        self.peer_tree.bind("<Double-1>", self._on_peer_double_click)

        pbtns = ttk.Frame(left)
        pbtns.pack(fill="x")
        ttk.Button(pbtns, text="手动连接", command=self._manual_connect).pack(side="left")
        ttk.Label(pbtns, text="只显示其他设备（VPN 可能阻断局域网）", style="Hint.TLabel").pack(side="left", padx=(10, 0))

        right = ttk.Frame(paned, padding=(8, 0, 0, 0))
        paned.add(right, weight=4)
        top = ttk.Frame(right)
        top.pack(fill="x")
        ttk.Label(top, text="设备：").pack(side="left")
        self.device_label_var = tk.StringVar(value="未连接")
        ttk.Label(top, textvariable=self.device_label_var, font=FONT_BOLD).pack(side="left")
        self.up_btn = ttk.Button(top, text="上一级", command=self._go_up, state="disabled")
        self.up_btn.pack(side="left", padx=(12, 0))
        ttk.Label(top, text="路径：").pack(side="left", padx=(10, 0))
        self.path_var = tk.StringVar(value="/")
        ttk.Entry(top, textvariable=self.path_var, state="readonly", font=FONT_MONO).pack(
            side="left", fill="x", expand=True
        )

        rbox = ttk.Frame(right)
        rbox.pack(fill="both", expand=True, pady=8)
        self.remote_tree = ttk.Treeview(
            rbox, columns=("size", "mtime", "perm"), show="tree headings", selectmode="extended"
        )
        for key, text, width, anchor in (
            ("#0", "名称", 340, "w"),
            ("size", "大小", 100, "e"),
            ("mtime", "修改时间", 160, "w"),
            ("perm", "类型", 80, "w"),
        ):
            self.remote_tree.heading(key, text=text)
            self.remote_tree.column(key, width=width, anchor=anchor)
        rscroll = ttk.Scrollbar(rbox, orient="vertical", command=self.remote_tree.yview)
        self.remote_tree.configure(yscrollcommand=rscroll.set)
        self.remote_tree.pack(side="left", fill="both", expand=True)
        rscroll.pack(side="right", fill="y")
        self.remote_tree.tag_configure("dir", foreground="#12508f")
        self.remote_tree.tag_configure("file", foreground="#222222")
        self.remote_tree.bind("<Double-1>", self._on_remote_double_click)
        self.remote_tree.bind("<<TreeviewSelect>>", lambda _e: self._update_action_state())

        actions = ttk.Frame(right)
        actions.pack(fill="x")
        self.btn_download = ttk.Button(actions, text="下载", style="Accent.TButton", command=self._download_selected)
        self.btn_download.pack(side="left")
        self.btn_upload = ttk.Button(actions, text="上传文件", command=self._upload_files)
        self.btn_upload.pack(side="left", padx=(6, 0))
        self.btn_mkdir = ttk.Button(actions, text="新建文件夹", command=self._mkdir_remote)
        self.btn_mkdir.pack(side="left", padx=(6, 0))
        self.btn_rename = ttk.Button(actions, text="重命名", command=self._rename_remote)
        self.btn_rename.pack(side="left", padx=(6, 0))
        self.btn_delete = ttk.Button(actions, text="删除", command=self._delete_remote)
        self.btn_delete.pack(side="left", padx=(6, 0))
        self.btn_edit = ttk.Button(actions, text="编辑文本", command=self._edit_remote_text)
        self.btn_edit.pack(side="left", padx=(6, 0))
        ttk.Label(actions, text="Ctrl 可多选文件夹一起下载", style="Hint.TLabel").pack(side="left", padx=(12, 0))
        self.cancel_btn = ttk.Button(actions, text="取消传输", command=self._cancel_transfer, state="disabled")
        self.cancel_btn.pack(side="right")
        self.pause_btn = ttk.Button(actions, text="暂停", command=self._toggle_pause, state="disabled")
        self.pause_btn.pack(side="right", padx=(0, 6))

        progress_row = ttk.Frame(right)
        progress_row.pack(fill="x", pady=(6, 0))
        self.progress = ttk.Progressbar(progress_row, mode="determinate", maximum=100)
        self.progress.pack(side="left", fill="x", expand=True)
        self.progress_var = tk.StringVar(value="")
        ttk.Label(progress_row, textvariable=self.progress_var, style="Hint.TLabel", width=42).pack(
            side="left", padx=(8, 0)
        )

    # ================= 设备 =================
    def _refresh_peers(self, force: bool = False) -> None:
        peers = {p.id: p for p in self.ctx.discovery.snapshot()}
        peers.update(self.manual_peers)
        self.peer_rows = peers
        signature = tuple(sorted((p.id, p.name, p.address) for p in peers.values()))
        if not force and signature == self._peer_signature:
            return
        self._peer_signature = signature
        selected = self.peer_tree.selection()
        current_id = selected[0] if selected else None
        self.peer_tree.delete(*self.peer_tree.get_children())
        for peer in sorted(peers.values(), key=lambda p: (p.name.lower(), p.address)):
            tag = "manual" if peer.id in self.manual_peers else "auto"
            label = peer.name if tag == "auto" else f"{peer.name}"
            self.peer_tree.insert("", "end", iid=peer.id, text=label, values=(peer.address,), tags=(tag,))
        self.peer_tree.tag_configure("manual", foreground="#6b7785")
        self.peer_count_var.set(f"{len(peers)} 台")
        if current_id and current_id in peers:
            self.peer_tree.selection_set(current_id)

    def _on_peer_select(self, _event: object = None) -> None:
        sel = self.peer_tree.selection()
        if not sel:
            return
        peer = self.peer_rows.get(sel[0])
        if peer is not None and peer is not self.current_peer:
            self._select_peer(peer)

    def _on_peer_double_click(self, _event: object = None) -> None:
        """双击设备重新连接：可刷新共享列表，或在未验证时重新弹出分享码输入框。"""
        sel = self.peer_tree.selection()
        if not sel:
            return
        peer = self.peer_rows.get(sel[0])
        if peer is None:
            return
        if peer is self.current_peer and self._info_pending:
            return
        self._select_peer(peer)

    def _manual_connect(self) -> None:
        result = prompt_connect(self)
        if result is None:
            return
        host, port = result
        peer = Peer(id=f"manual-{host}:{port}", name=f"{host}", ip=host, port=port, version="手动")
        self.manual_peers[peer.id] = peer
        self._refresh_peers()
        self.peer_tree.selection_set(peer.id)
        self._select_peer(peer)

    def _select_peer(self, peer: Peer) -> None:
        if peer is self.current_peer and self._info_pending:
            return
        if self._reconnect is not None and self._reconnect.get("peer") is not peer:
            self._stop_reconnect()
        self.current_peer = peer
        self._info_pending = False
        self.current_share = None
        self.current_path = ""
        self.entries = {}
        self._remote_signature = None
        self._share_signature = None
        self._silent_failures = 0
        self._offline_notified.discard(peer.id)
        self.remote_tree.delete(*self.remote_tree.get_children())
        self.path_var.set("/")
        self.device_label_var.set(f"{peer.name}（{peer.address}）")
        self._update_action_state()
        self._set_footer(f"正在连接 {peer.name}（{peer.address}）…")
        self._fetch_info(silent=False)

    def _fetch_info(self, silent: bool) -> None:
        peer = self.current_peer
        if peer is None:
            return
        self.info_seq += 1
        seq = self.info_seq
        token = self.tokens.get(peer.id, "")
        client = PeerClient(peer.ip, peer.port)
        self._info_pending = True

        def ok(info: dict[str, Any]) -> None:
            self._info_pending = False
            if seq != self.info_seq or self.current_peer is not peer:
                return
            self._on_peer_info(peer, info, silent)

        def fail(exc: Exception) -> None:
            self._info_pending = False
            if seq != self.info_seq or self.current_peer is not peer:
                return
            if silent:
                self._note_refresh_failure(exc)
            else:
                self._handle_remote_error(exc)

        self._run_async(lambda: client.info(token), ok, fail)

    def _on_peer_info(self, peer: Peer, info: dict[str, Any], silent: bool = False) -> None:
        self.peer_info_cache[peer.id] = info
        self._silent_failures = 0
        if self.ctx.discovery.learn(info.get("peers") or []):
            self._refresh_peers()
        name = str(info.get("name") or peer.name)
        if name != peer.name:
            peer.name = name
            self._refresh_peers()
        self.device_label_var.set(f"{peer.name}（{peer.address}）")
        if not info.get("authorized", True):
            self.current_share = None
            self.current_path = ""
            self.entries = {}
            self._remote_signature = None
            self._share_signature = None
            self.remote_tree.delete(*self.remote_tree.get_children())
            self._update_path_text()
            self._update_action_state()
            if not silent:
                self._set_footer(f"{peer.name} 需要访问分享码，请输入后查看共享文件夹")
                self.after(10, lambda: self._request_access(peer))
            return
        shares = info.get("shares") or []
        if self.current_share is None:
            self._render_share_root(info, silent)
        if not silent:
            if shares:
                self._set_footer(f"已连接 {peer.name}：共 {len(shares)} 个共享文件夹，双击进入")
            else:
                self._set_footer(f"已连接 {peer.name}：对方暂未共享任何文件夹")

    def _request_access(self, peer: Peer, attempt: int = 0) -> None:
        """设备级鉴权：验证通过后才向服务端索取共享列表。"""
        if self.current_peer is not peer or self._auth_prompt_open:
            return
        self._auth_prompt_open = True
        try:
            code = prompt_code(
                self,
                "输入访问分享码",
                f"设备「{peer.name}」已设置访问分享码。\n"
                "请输入对方提供的分享码，连续 3 次错误将被拒绝访问。",
            )
        finally:
            self._auth_prompt_open = False
        if code is None:
            self._set_footer("已取消输入分享码，双击左侧设备可重新连接")
            return
        client = PeerClient(peer.ip, peer.port)

        def ok(data: dict[str, Any]) -> None:
            if self.current_peer is not peer:
                return
            self.tokens[peer.id] = str(data.get("token", ""))
            self._share_signature = None
            self._fetch_info(silent=False)

        def fail(exc: Exception) -> None:
            if self.current_peer is not peer:
                return
            messagebox.showerror("访问被拒绝", str(exc), parent=self)
            if getattr(exc, "code", "") == "bad_code" and attempt + 1 < 3:
                self.after(10, lambda: self._request_access(peer, attempt + 1))
            else:
                self._set_footer("分享码验证失败，双击左侧设备可重新连接")

        self._run_async(lambda: client.auth(code), ok, fail)

    def _on_peer_error(self, peer: Peer, exc: Exception) -> None:
        if self.current_peer is not peer:
            return
        self._set_footer(f"无法连接 {peer.address}：{exc}")
        messagebox.showerror(
            "连接失败",
            f"无法连接设备 {peer.name}（{peer.address}）。\n\n{exc}\n\n请确认对方已开启共享，且防火墙允许该程序。",
            parent=self,
        )

    # ================= 共享列表（虚拟根）与鉴权 =================
    def _token_key(self, _share: dict[str, Any] | None = None) -> str:
        """所有共享目录共用一个分享码，因此令牌按设备保存。"""
        return self.current_peer.id if self.current_peer else "?"

    def _update_path_text(self) -> None:
        if self.current_share is None:
            self.path_var.set("/")
            self.up_btn.configure(state="disabled")
            return
        name = str(self.current_share.get("name") or "")
        suffix = f"/{self.current_path}" if self.current_path else ""
        self.path_var.set(f"/{name}{suffix}")
        self.up_btn.configure(state="disabled" if self.transferring else "normal")

    def _render_share_root(self, info: dict[str, Any], silent: bool = False) -> None:
        """在一级列表中展示对端全部的共享文件夹。"""
        shares = info.get("shares") or []
        signature = tuple((str(s.get("id")), str(s.get("name")), bool(s.get("writable"))) for s in shares)
        if silent and signature == self._share_signature:
            return
        self._share_signature = signature
        previous = self.remote_tree.selection()
        self.remote_tree.delete(*self.remote_tree.get_children())
        self.entries = {}
        self.current_share = None
        self.current_path = ""
        self._update_path_text()
        for item in shares:
            iid = f"share:{item.get('id')}"
            name = str(item.get("name") or "共享文件夹")
            writable = bool(item.get("writable"))
            kind = "共享文件夹 · 读写" if writable else "共享文件夹 · 只读"
            self.entries[iid] = {
                "name": name,
                "is_dir": True,
                "virtual": True,
                "share": item,
                "writable": writable,
            }
            self.remote_tree.insert("", "end", iid=iid, text=name, values=("", "", kind), tags=("dir",))
        keep = [iid for iid in previous if iid in self.entries]
        if keep:
            self.remote_tree.selection_set(keep)
        self._update_action_state()

    def _back_to_root(self) -> None:
        self.current_share = None
        self.current_path = ""
        self.entries = {}
        self._remote_signature = None
        self.remote_tree.delete(*self.remote_tree.get_children())
        self._update_path_text()
        info = self.peer_info_cache.get(self.current_peer.id) if self.current_peer else None
        if info is not None:
            self._render_share_root(info, silent=False)
        self._update_action_state()

    def _enter_share(self, share: dict[str, Any], attempt: int = 0) -> None:
        if self.current_peer is None:
            return
        self.current_share = share
        self.current_path = ""
        self.entries = {}
        self._remote_signature = None
        self._silent_failures = 0
        key = self._token_key(share)
        if share.get("protected") and key not in self.tokens:
            code = prompt_code(
                self,
                "输入访问分享码",
                f"设备「{self.current_peer.name}」已设置访问分享码，所有共享文件夹共用。\n"
                "请输入对方提供的分享码，连续 3 次错误将被拒绝访问。",
            )
            if code is None:
                self._set_footer("已取消输入分享码")
                self._back_to_root()
                return
            client = PeerClient(self.current_peer.ip, self.current_peer.port)

            def ok(data: dict[str, Any]) -> None:
                self.tokens[key] = str(data.get("token", ""))
                self._share_signature = None
                self._fetch_info(silent=False)
                self._load_dir("")

            def fail(exc: Exception) -> None:
                code_value = getattr(exc, "code", "")
                messagebox.showerror("访问被拒绝", str(exc), parent=self)
                if code_value == "bad_code" and attempt + 1 < 3:
                    self._enter_share(share, attempt + 1)
                else:
                    self._set_footer("分享码验证失败，无法访问该设备的共享文件夹")
                    self._back_to_root()

            self._run_async(lambda: client.auth(code), ok, fail)
            return
        self._load_dir("")

    def _load_dir(self, path: str, silent: bool = False) -> None:
        if self.current_peer is None or self.current_share is None:
            return
        self.list_seq += 1
        seq = self.list_seq
        share = self.current_share
        peer = self.current_peer
        token = self.tokens.get(self._token_key(share), "")
        client = PeerClient(peer.ip, peer.port)
        if not silent:
            self._set_footer(f"正在读取 {peer.name} / {share.get('name')} …")

        def ok(data: dict[str, Any]) -> None:
            if seq != self.list_seq:
                return
            self._render_entries(data, silent)

        def fail(exc: Exception) -> None:
            if seq != self.list_seq:
                return
            if silent:
                self._note_refresh_failure(exc)
                return
            self._handle_remote_error(exc, share)

        self._run_async(lambda: client.list_dir(str(share.get("id")), path, token), ok, fail)

    def _render_entries(self, data: dict[str, Any], silent: bool = False) -> None:
        entries = data.get("entries", [])
        signature = tuple(
            (
                str(item.get("name")),
                bool(item.get("is_dir")),
                int(item.get("size") or 0),
                int(float(item.get("mtime") or 0)),
            )
            for item in entries
        )
        self._silent_failures = 0
        if silent and signature == self._remote_signature:
            self.current_path = str(data.get("path") or "")
            self._update_path_text()
            return
        self._remote_signature = signature
        previous = self.remote_tree.selection()
        self.remote_tree.delete(*self.remote_tree.get_children())
        self.entries = {}
        self._share_signature = None
        self.current_path = str(data.get("path") or "")
        self._update_path_text()
        for entry in entries:
            name = entry.get("name") or ""
            if not name:
                continue
            self.entries[name] = entry
            is_dir = bool(entry.get("is_dir"))
            self.remote_tree.insert(
                "",
                "end",
                iid=name,
                text=name,
                values=(
                    "" if is_dir else entry.get("size_text") or format_size(entry.get("size", 0)),
                    entry.get("mtime_text", ""),
                    "文件夹" if is_dir else "文件",
                ),
                tags=("dir" if is_dir else "file",),
            )
        if previous:
            keep = [name for name in previous if name in self.entries]
            if keep:
                self.remote_tree.selection_set(keep)
        count = len(self.entries)
        writable = "读写" if (self.current_share or {}).get("writable") else "只读"
        self._set_footer(f"{self.current_share.get('name') if self.current_share else ''} · {writable} · {count} 项")
        self._update_action_state()

    def _handle_remote_error(self, exc: Exception, share: dict[str, Any] | None = None) -> None:
        code = getattr(exc, "code", "")
        if code == "network":
            peer = self.current_peer
            if peer is not None:
                self._handle_peer_lost(peer, str(exc))
            else:
                messagebox.showerror("连接失败", str(exc), parent=self)
            return
        if code == "share_not_found" and self.current_share is not None:
            self._back_to_root()
            self._set_footer("该共享文件夹已被对方关闭，已返回共享列表")
            return
        if code in ("need_auth", "blocked"):
            peer = self.current_peer
            if share is not None:
                self.tokens.pop(self._token_key(share), None)
            elif peer is not None:
                self.tokens.pop(peer.id, None)
            if peer is not None:
                self.peer_info_cache.pop(peer.id, None)
            messagebox.showwarning("无法访问", str(exc), parent=self)
            target = self.current_share
            if code == "blocked":
                self._back_to_root()
                self._set_footer("已被对方拒绝访问，无法查看共享文件夹")
                return
            if target is not None:
                self._back_to_root()
                if self.current_peer is not None:
                    self.after(50, lambda: self._enter_share(target))
            return
        messagebox.showerror("操作失败", str(exc), parent=self)

    def _note_refresh_failure(self, exc: Exception) -> None:
        if getattr(exc, "code", "") == "share_not_found":
            # 重连回来时对方可能已取消该共享，退回共享列表继续浏览
            self._back_to_root()
            self._set_footer("该共享文件夹已被对方关闭，已返回共享列表")
            return
        if getattr(exc, "code", "") == "network":
            self._silent_failures += 1
        self._set_footer(f"自动刷新失败：{exc}")
        if self._silent_failures >= 2 and self.current_peer is not None:
            self._handle_peer_lost(self.current_peer, str(exc))

    def _handle_peer_lost(self, peer: Peer, reason: str) -> None:
        """连接中断：先自动重连，多次失败后才清理界面并提示用户。"""
        if self.current_peer is None or peer is not self.current_peer:
            return
        if self._reconnect is not None:
            return
        self.ctx.log(f"连接中断：{peer.name}（{peer.address}）{reason}")
        if not getattr(self.ctx.config, "auto_reconnect", True):
            self._finalize_peer_lost(peer, reason)
            return
        self._reconnect = {
            "peer": peer,
            "share": self.current_share,
            "path": self.current_path,
            "attempts": 0,
            "reason": reason,
        }
        self._silent_failures = 0
        self._set_footer(f"与 {peer.name} 的连接中断，正在自动重连…")
        self.after(600, self._attempt_reconnect)

    def _stop_reconnect(self) -> None:
        if self._reconnect is not None:
            self._reconnect = None
            self.ctx.log("已停止自动重连")

    def _attempt_reconnect(self) -> None:
        state = self._reconnect
        if state is None:
            return
        peer: Peer = state["peer"]
        if self.current_peer is not peer:
            self._stop_reconnect()
            return
        if self.transferring:
            # 传输线程有自己的重试逻辑，先让它自行恢复
            self.after(RECONNECT_INTERVAL_MS, self._attempt_reconnect)
            return
        attempts = int(state.get("attempts") or 0) + 1
        state["attempts"] = attempts
        if attempts > RECONNECT_LIMIT:
            self._finalize_peer_lost(peer, str(state.get("reason") or "重连超时"))
            return
        live = self.peer_rows.get(peer.id)
        if live is not None:
            # 对方可能重启过服务并换了端口，用最新的发现结果重连
            peer.ip, peer.port = live.ip, live.port
        self._set_footer(f"正在重连 {peer.name}（第 {attempts}/{RECONNECT_LIMIT} 次）…")
        client = PeerClient(peer.ip, peer.port, timeout=4.0)
        token = self.tokens.get(peer.id, "")

        def work() -> dict[str, Any]:
            if not client.ping():
                raise RemoteError(0, "network", f"{peer.address} 无响应")
            return client.info(token)

        def ok(info: dict[str, Any]) -> None:
            self._on_reconnected(peer, info)

        def fail(exc: Exception) -> None:
            if self._reconnect is None or self.current_peer is not peer:
                return
            self._set_footer(f"重连失败（{exc}），{RECONNECT_INTERVAL_MS // 1000} 秒后重试…")
            self.after(RECONNECT_INTERVAL_MS, self._attempt_reconnect)

        self._run_async(work, ok, fail)

    def _on_reconnected(self, peer: Peer, info: dict[str, Any]) -> None:
        state = self._reconnect
        if state is None or self.current_peer is not peer:
            return
        attempts = int(state.get("attempts") or 1)
        target_share = state.get("share")
        target_path = str(state.get("path") or "")
        self._reconnect = None
        self._silent_failures = 0
        self._offline_notified.discard(peer.id)
        self.peer_info_cache[peer.id] = info
        self.ctx.log(f"重连成功：{peer.name}（{peer.address}），第 {attempts} 次尝试")
        if self.ctx.discovery.learn(info.get("peers") or []):
            self._refresh_peers()
        name = str(info.get("name") or peer.name)
        if name != peer.name:
            peer.name = name
            self._refresh_peers()
        self.device_label_var.set(f"{peer.name}（{peer.address}）")
        if not info.get("authorized", True):
            # 对方重新设置了分享码，需要重新输入
            self.tokens.pop(peer.id, None)
            self.current_share = None
            self.current_path = ""
            self._remote_signature = None
            self._share_signature = None
            self._on_peer_info(peer, info, silent=False)
            return
        if target_share is None:
            self.current_share = None
            self.current_path = ""
            self._render_share_root(info, silent=False)
            self._set_footer(f"已重新连接 {peer.name}")
            return
        self.current_share = target_share
        self.current_path = target_path
        self._remote_signature = None
        self._load_dir(target_path)
        self._set_footer(f"已重新连接 {peer.name}，继续浏览")

    def _finalize_peer_lost(self, peer: Peer, reason: str) -> None:
        """重连失败（或未开启自动重连）后清理界面并提示用户。"""
        self._reconnect = None
        if self.current_peer is None or peer is not self.current_peer:
            return
        if peer.id in self._offline_notified:
            return
        self._offline_notified.add(peer.id)
        self.current_peer = None
        self.current_share = None
        self.current_path = ""
        self.entries = {}
        self._remote_signature = None
        self._share_signature = None
        self._silent_failures = 0
        self.tokens.pop(peer.id, None)
        self.peer_info_cache.pop(peer.id, None)
        self.remote_tree.delete(*self.remote_tree.get_children())
        self.path_var.set("/")
        self.device_label_var.set("未连接")
        self._update_action_state()
        self._set_footer(f"{peer.name} 已停止共享或断开连接，自动重连已放弃")
        self.ctx.log(f"自动重连失败，已断开：{peer.name}（{peer.address}）{reason}")
        messagebox.showwarning(
            "连接已断开",
            f"设备「{peer.name}」已停止共享或断开连接，自动重连未能恢复。\n\n"
            "浏览已结束，待对方重新开启共享后可再次选择该设备（双击左侧设备可手动重连）。",
            parent=self,
        )

    def _check_current_peer_online(self) -> None:
        peer = self.current_peer
        if peer is None or peer.id in self.manual_peers:
            return
        if not any(p.id == peer.id for p in self.ctx.discovery.snapshot()):
            self._handle_peer_lost(peer, "设备已离开局域网或停止共享")

    def _gossip_peers(self) -> None:
        """向已发现的设备询问它认识的设备，补齐广播覆盖不到的机器。"""
        now = time.time()
        for peer in self.ctx.discovery.snapshot():
            if now - self._gossip_at.get(peer.id, 0.0) < 30.0:
                continue
            self._gossip_at[peer.id] = now
            client = PeerClient(peer.ip, peer.port)

            def work(target: PeerClient = client) -> dict[str, Any]:
                return target.info(timeout=3.0)

            def ok(info: dict[str, Any]) -> None:
                if self.ctx.discovery.learn(info.get("peers") or []):
                    self._refresh_peers()

            self._run_async(work, ok, lambda _exc: None)

    def _refresh_view(self, silent: bool) -> None:
        if self.current_peer is None:
            return
        if self.current_share is None:
            self._fetch_info(silent)
        else:
            self._load_dir(self.current_path, silent)

    def _go_up(self) -> None:
        if self.current_share is None:
            return
        if not self.current_path:
            self._back_to_root()
            return
        parent = str(Path(self.current_path).parent.as_posix())
        self._load_dir("" if parent in (".", "") else parent)

    def _on_remote_double_click(self, _event: object = None) -> None:
        entry = self._selected_entry()
        if entry is None:
            return
        if entry.get("virtual"):
            self._enter_share(entry["share"])
        elif entry.get("is_dir"):
            name = entry.get("name") or ""
            self._load_dir(f"{self.current_path}/{name}" if self.current_path else name)
        else:
            self._download_entry(entry)

    def _selected_entry(self) -> dict[str, Any] | None:
        sel = self.remote_tree.selection()
        if not sel:
            return None
        return self.entries.get(sel[0])

    def _selected_entries(self) -> list[dict[str, Any]]:
        return [self.entries[i] for i in self.remote_tree.selection() if i in self.entries]

    def _update_action_state(self) -> None:
        has_peer = self.current_peer is not None
        inside = self.current_share is not None
        writable = bool((self.current_share or {}).get("writable"))
        selection = self._selected_entries()
        has_sel = bool(selection)
        file_sel = any(not e.get("is_dir") for e in selection)
        busy = self.transferring
        state = lambda ok: "normal" if ok and not busy else "disabled"  # noqa: E731
        self.btn_download.configure(state=state(has_peer and has_sel))
        self.btn_upload.configure(state=state(inside and writable))
        self.btn_mkdir.configure(state=state(inside and writable))
        self.btn_rename.configure(state=state(inside and writable and len(selection) == 1))
        self.btn_delete.configure(state=state(inside and writable and has_sel))
        self.btn_edit.configure(state=state(inside and writable and len(selection) == 1 and file_sel))
        self.up_btn.configure(state="normal" if inside and not busy else "disabled")

    # ================= 远程操作 =================
    def _remote_join(self, name: str) -> str:
        return f"{self.current_path}/{name}" if self.current_path else name

    def _download_selected(self) -> None:
        entries = self._selected_entries()
        if not entries:
            messagebox.showinfo("提示", "请先选择要下载的文件或文件夹。", parent=self)
            return
        if len(entries) == 1 and not entries[0].get("is_dir"):
            self._download_entry(entries[0])
            return
        folder = filedialog.askdirectory(title="选择保存位置", initialdir=self.ctx.config.download_dir)
        if not folder:
            return
        target_dir = Path(folder)
        clashes = [str(e.get("name") or "") for e in entries if (target_dir / str(e.get("name") or "")).exists()]
        if clashes:
            preview = "\n".join(clashes[:8]) + ("\n…" if len(clashes) > 8 else "")
            if not messagebox.askyesno(
                "覆盖确认",
                f"目标位置已存在以下同名项目：\n\n{preview}\n\n继续将覆盖其中的同名文件，是否继续？",
                parent=self,
            ):
                return
        if self._start_download(entries, target_dir):
            self.ctx.config.download_dir = str(target_dir)
            self.ctx.config.save()

    def _download_entry(self, entry: dict[str, Any]) -> None:
        target = filedialog.asksaveasfilename(
            title="保存文件",
            initialdir=self.ctx.config.download_dir,
            initialfile=entry.get("name"),
        )
        if not target:
            return
        if self._start_download([entry], None, save_as=Path(target)):
            self.ctx.config.download_dir = str(Path(target).parent)
            self.ctx.config.save()

    def _upload_files(self) -> None:
        files = filedialog.askopenfilenames(title="选择要上传的文件", initialdir=self.ctx.config.download_dir)
        if not files:
            return
        paths = [Path(f) for f in files]
        existing = [p.name for p in paths if p.name in self.entries]
        if existing:
            names = "\n".join(existing[:8]) + ("\n…" if len(existing) > 8 else "")
            if not messagebox.askyesno("覆盖确认", f"以下文件已存在，是否覆盖？\n\n{names}", parent=self):
                return
        self._start_upload(paths)

    def _mkdir_remote(self) -> None:
        name = prompt_text(self, "新建文件夹", "文件夹名称：")
        if not name:
            return
        self._call_remote_simple(
            lambda client, share_id, token: client.mkdir(share_id, self._remote_join(name), token),
            f"已创建文件夹「{name}」",
        )

    def _rename_remote(self) -> None:
        entry = self._selected_entry()
        if entry is None:
            return
        new_name = prompt_text(self, "重命名", "新的名称：", entry.get("name", ""))
        if not new_name or new_name == entry.get("name"):
            return
        old_path = self._remote_join(entry.get("name", ""))

        def work(client: PeerClient, share_id: str, token: str) -> dict[str, Any]:
            return client.rename(share_id, old_path, token, new_name)

        self._call_remote_simple(work, "已重命名")

    def _delete_remote(self) -> None:
        entries = self._selected_entries()
        if not entries:
            return
        names = "、".join(e.get("name", "") for e in entries[:5]) + (" 等" if len(entries) > 5 else "")
        has_dir = any(e.get("is_dir") for e in entries)
        answer = messagebox.askyesno(
            "确认删除",
            f"确定删除 {names} 吗？" + ("\n\n目录及其中的全部内容都会被删除，无法恢复。" if has_dir else "\n\n删除后无法恢复。"),
            parent=self,
        )
        if not answer:
            return
        if self.current_peer is None or self.current_share is None:
            return
        peer, share = self.current_peer, self.current_share
        token = self.tokens.get(self._token_key(share), "")
        share_id = str(share.get("id"))
        client = PeerClient(peer.ip, peer.port)
        targets = [self._remote_join(e.get("name", "")) for e in entries]

        def work() -> int:
            for rel in targets:
                client.delete(share_id, rel, token, recursive=True)
            return len(targets)

        def ok(count: int) -> None:
            self.ctx.log(f"删除 {count} 个项目")
            self._load_dir(self.current_path)

        self._run_async(work, ok, lambda exc: self._handle_remote_error(exc, share))

    def _call_remote_simple(self, call: Any, success_message: str) -> None:
        if self.current_peer is None or self.current_share is None:
            return
        peer, share = self.current_peer, self.current_share
        token = self.tokens.get(self._token_key(share), "")
        share_id = str(share.get("id"))
        client = PeerClient(peer.ip, peer.port)

        def work() -> dict[str, Any]:
            return call(client, share_id, token)

        def ok(_data: dict[str, Any]) -> None:
            self._set_footer(success_message)
            self._load_dir(self.current_path)

        self._run_async(work, ok, lambda exc: self._handle_remote_error(exc, share))

    def _edit_remote_text(self) -> None:
        entry = self._selected_entry()
        if entry is None or entry.get("is_dir"):
            return
        if self.current_peer is None or self.current_share is None:
            return
        peer, share = self.current_peer, self.current_share
        token = self.tokens.get(self._token_key(share), "")
        share_id = str(share.get("id"))
        rel = self._remote_join(entry.get("name", ""))
        client = PeerClient(peer.ip, peer.port)
        self._set_footer("正在打开文件…")

        def prepare() -> str:
            info = client.stat(share_id, rel, token)
            if int(info.get("size") or 0) > MAX_EDIT_SIZE:
                raise RemoteError(0, "too_large", "文件超过 2 MB，请先下载后编辑再上传。")
            tmp_dir = Path(tempfile.mkdtemp(prefix="sigmatransfer-"))
            try:
                local = tmp_dir / (entry.get("name") or "file.txt")
                client.download(share_id, rel, token, local)
                raw = local.read_bytes()
            finally:
                shutil.rmtree(tmp_dir, ignore_errors=True)
            for encoding in ("utf-8", "gbk"):
                try:
                    return raw.decode(encoding)
                except UnicodeDecodeError:
                    continue
            raise RemoteError(0, "encoding", "该文件不是文本文件（无法按 UTF-8/GBK 解码）。")

        def ready(text: str) -> None:
            dialog = TextEditorDialog(self, f"编辑 - {entry.get('name')}", text)
            self.wait_window(dialog)
            if dialog.result is None or dialog.result == text:
                return
            tmp_dir = Path(tempfile.mkdtemp(prefix="sigmatransfer-"))
            local = tmp_dir / (entry.get("name") or "file.txt")
            local.write_bytes(dialog.result.encode("utf-8"))

            def work() -> dict[str, Any]:
                try:
                    return client.upload(share_id, rel, token, local)
                finally:
                    shutil.rmtree(tmp_dir, ignore_errors=True)

            def ok(_data: dict[str, Any]) -> None:
                self.ctx.log(f"已保存远程文件「{rel}」")
                self._set_footer("文件已保存")
                self._load_dir(self.current_path)

            self._run_async(work, ok, lambda exc: self._handle_remote_error(exc, share))

        self._run_async(prepare, ready, lambda exc: self._handle_remote_error(exc, share))
