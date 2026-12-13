"""共享目录页：管理本机共享、分享码与拒绝名单。"""

from __future__ import annotations

import os
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from ..config import MAX_AUTH_FAILURES
from .dialogs import prompt_code, prompt_text

FONT_BOLD = ("Microsoft YaHei UI", 9, "bold")
COLOR_MUTED = "#6b7785"


class SharesTabMixin:
    ctx: Any

    def _build_shares_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="共享目录")

        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 8))
        ttk.Button(bar, text="添加共享目录", style="Accent.TButton", command=self._add_share).pack(side="left")
        ttk.Button(bar, text="移除", command=self._remove_share).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="修改名称", command=self._rename_share).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="切换读写权限", command=self._toggle_share_writable).pack(side="left", padx=(8, 0))
        ttk.Button(bar, text="打开目录", command=self._open_share_folder).pack(side="left", padx=(8, 0))

        code_row = ttk.Frame(tab)
        code_row.pack(fill="x", pady=(0, 6))
        self.code_status_var = tk.StringVar()
        ttk.Label(code_row, textvariable=self.code_status_var, style="Hint.TLabel").pack(side="left")
        ttk.Button(code_row, text="设置访问分享码", command=self._set_share_code).pack(side="right")

        tree_box = ttk.Frame(tab)
        tree_box.pack(fill="both", expand=True)
        columns = ("name", "path", "perm", "state")
        self.share_tree = ttk.Treeview(tree_box, columns=columns, show="headings", selectmode="browse")
        for key, text, width, stretch in (
            ("name", "名称", 180, False),
            ("path", "本地路径", 560, True),
            ("perm", "权限", 80, False),
            ("state", "状态", 140, False),
        ):
            self.share_tree.heading(key, text=text)
            self.share_tree.column(key, width=width, anchor="w", stretch=stretch)
        yscroll = ttk.Scrollbar(tree_box, orient="vertical", command=self.share_tree.yview)
        self.share_tree.configure(yscrollcommand=yscroll.set)
        self.share_tree.pack(side="left", fill="both", expand=True)
        yscroll.pack(side="right", fill="y")
        self.share_tree.tag_configure("missing", foreground="#b03a2e")
        self.share_tree.bind("<Double-1>", lambda _e: self._open_share_folder())

        ttk.Label(
            tab,
            text="提示：默认共享为只读；切换为读写后对方才能上传、编辑、删除文件。所有共享目录共用一个访问分享码，"
            "分享码仅保存摘要，忘记后重新设置即可。",
            style="Hint.TLabel",
        ).pack(anchor="w", pady=(6, 4))

        blocked = ttk.LabelFrame(tab, text=f"拒绝名单（分享码连续输错 {MAX_AUTH_FAILURES} 次）", padding=8)
        blocked.pack(fill="x", pady=(4, 0))
        box = ttk.Frame(blocked)
        box.pack(side="left", fill="both", expand=True)
        self.block_tree = ttk.Treeview(
            box, columns=("ip", "share", "time"), show="headings", height=4, selectmode="browse"
        )
        for key, text, width in (("ip", "客户端地址", 190), ("share", "范围", 240), ("time", "拦截时间", 170)):
            self.block_tree.heading(key, text=text)
            self.block_tree.column(key, width=width, anchor="w")
        self.block_tree.pack(side="left", fill="both", expand=True)
        btns = ttk.Frame(blocked)
        btns.pack(side="right", fill="y", padx=(8, 0))
        ttk.Button(btns, text="解除选中", command=self._unblock_selected).pack(fill="x")
        ttk.Button(btns, text="全部解除", command=self._unblock_all).pack(fill="x", pady=(6, 0))

    # ---------------- 共享管理 ----------------
    def _selected_share(self):
        sel = self.share_tree.selection()
        if not sel:
            return None
        return next((s for s in self.ctx.config.shares if s.id == sel[0]), None)

    def _refresh_shares(self) -> None:
        self.share_tree.delete(*self.share_tree.get_children())
        total = 0
        for share in self.ctx.config.shares:
            exists = Path(share.path).is_dir()
            state = "共享中" if (exists and share.enabled) else ("目录不存在" if not exists else "已停用")
            self.share_tree.insert(
                "",
                "end",
                iid=share.id,
                values=(share.name, share.path, "读写" if share.writable else "只读", state),
                tags=() if exists else ("missing",),
            )
            total += 1
        configured = self.ctx.config.has_code
        self.code_status_var.set(
            "访问分享码：已设置（全部共享目录共用一个分享码，连续 3 次输错将拒绝访问）"
            if configured
            else "访问分享码：未设置（局域网内任何人都可访问全部共享目录）"
        )
        self._set_footer(f"已配置 {total} 个共享目录 · 访问分享码{'已设置' if configured else '未设置'}")
        if hasattr(self, "self_status_var"):
            self._refresh_self_status()

    def _add_share(self) -> None:
        path = filedialog.askdirectory(title="选择要共享的目录", mustexist=True)
        if not path:
            return
        path = str(Path(path))
        if any(Path(s.path) == Path(path) for s in self.ctx.config.shares):
            messagebox.showinfo("提示", "该目录已在共享列表中。", parent=self)
            return
        share = self.ctx.config.add_share(path)
        self.ctx.log(f"添加共享目录「{share.name}」：{path}")
        self._refresh_shares()
        self.share_tree.selection_set(share.id)

    def _remove_share(self) -> None:
        share = self._selected_share()
        if share is None:
            messagebox.showinfo("提示", "请先选择一个共享目录。", parent=self)
            return
        if not messagebox.askyesno("移除共享", f"确定不再共享「{share.name}」吗？\n本地文件不会被删除。", parent=self):
            return
        self.ctx.config.remove_share(share.id)
        self.ctx.log(f"移除共享目录「{share.name}」")
        self._refresh_shares()
        self._refresh_blocked()

    def _rename_share(self) -> None:
        share = self._selected_share()
        if share is None:
            return
        name = prompt_text(self, "修改名称", "共享显示名称：", share.name)
        if name is None:
            return
        share.alias = name
        self.ctx.config.save()
        self.ctx.log(f"共享目录改名为「{name}」")
        self._refresh_shares()

    def _toggle_share_writable(self) -> None:
        share = self._selected_share()
        if share is None:
            messagebox.showinfo("提示", "请先选择一个共享目录。", parent=self)
            return
        share.writable = not share.writable
        self.ctx.config.save()
        self.ctx.log(f"共享「{share.name}」权限切换为{'读写' if share.writable else '只读'}")
        self._refresh_shares()

    def _set_share_code(self) -> None:
        cfg = self.ctx.config
        if cfg.has_code:
            summary = "访问分享码已设置，重新设置会覆盖旧分享码，已连接的对方需要重新输入。"
        else:
            summary = "当前未设置访问分享码，局域网内任何人都可以访问全部共享目录。"
        code = prompt_code(
            self,
            "设置访问分享码",
            f"{summary}\n\n所有共享目录共用同一个分享码，请输入 4 位以上分享码：",
            confirm=True,
            allow_clear=True,
        )
        if code is None:
            return
        cfg.set_code(code)
        cfg.save()
        self.ctx.log("已设置全局访问分享码（对所有共享目录生效）" if code else "已清除全局访问分享码")
        self._refresh_shares()

    def _open_share_folder(self) -> None:
        share = self._selected_share()
        if share is None:
            messagebox.showinfo("提示", "请先选择一个共享目录。", parent=self)
            return
        try:
            os.startfile(share.path)  # noqa: S606 - 仅打开本地目录
        except OSError as exc:
            messagebox.showerror("打开失败", str(exc), parent=self)

    # ---------------- 拒绝名单 ----------------
    def _refresh_blocked(self) -> None:
        self.block_tree.delete(*self.block_tree.get_children())
        for idx, entry in enumerate(self.ctx.config.blocked):
            share = self.ctx.config.find_share(entry.share_id)
            share_name = share.name if share else "全部共享"
            stamp = time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(entry.since))
            self.block_tree.insert("", "end", iid=str(idx), values=(entry.ip, share_name, stamp))

    def _unblock_selected(self) -> None:
        sel = self.block_tree.selection()
        if not sel:
            messagebox.showinfo("提示", "请先选择要解除的客户端。", parent=self)
            return
        for iid in sel:
            entry = self.ctx.config.blocked[int(iid)]
            self.ctx.config.unblock(entry.ip, entry.share_id)
            self.ctx.service.reset_failures(entry.ip)
            self.ctx.log(f"已解除对 {entry.ip} 的访问限制")
        self.ctx.config.save()
        self._refresh_blocked()

    def _unblock_all(self) -> None:
        if not self.ctx.config.blocked:
            return
        if not messagebox.askyesno("全部解除", "确定解除所有客户端的访问限制吗？", parent=self):
            return
        self.ctx.config.unblock()
        self.ctx.service.reset_failures()
        self.ctx.log("已解除全部访问限制")
        self._refresh_blocked()
