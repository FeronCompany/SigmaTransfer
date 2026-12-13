"""自定义对话框。"""

from __future__ import annotations

import tkinter as tk
from tkinter import ttk
from typing import Callable

FONT_UI = ("Microsoft YaHei UI", 9)


class _BaseDialog(tk.Toplevel):
    def __init__(self, parent: tk.Misc, title: str) -> None:
        super().__init__(parent)
        self.title(title)
        self.resizable(False, False)
        self.transient(parent.winfo_toplevel())
        self.result: object = None
        self.body = ttk.Frame(self, padding=16)
        self.body.pack(fill="both", expand=True)
        self.protocol("WM_DELETE_WINDOW", self._cancel)

    def _center(self, parent: tk.Misc) -> None:
        self.update_idletasks()
        pw, ph = parent.winfo_toplevel().winfo_width(), parent.winfo_toplevel().winfo_height()
        px, py = parent.winfo_toplevel().winfo_rootx(), parent.winfo_toplevel().winfo_rooty()
        w, h = self.winfo_width(), self.winfo_height()
        self.geometry(f"+{px + max(0, (pw - w) // 2)}+{py + max(0, (ph - h) // 3)}")

    def _cancel(self) -> None:
        self.result = None
        self.destroy()

    def show(self) -> object:
        self.grab_set()
        self._center(self.master)
        self.wait_window()
        return self.result


def prompt_code(
    parent: tk.Misc,
    title: str,
    prompt: str,
    confirm: bool = False,
    allow_clear: bool = False,
) -> str | None:
    """输入分享码；allow_clear 时返回空字符串表示清除。"""
    dlg = _BaseDialog(parent, title)
    ttk.Label(dlg.body, text=prompt, wraplength=340, justify="left").pack(anchor="w", pady=(0, 10))

    entry = ttk.Entry(dlg.body, show="*", width=34, font=FONT_UI)
    entry.pack(fill="x")
    entry.focus_set()

    confirm_entry: ttk.Entry | None = None
    if confirm:
        ttk.Label(dlg.body, text="再次输入以确认：").pack(anchor="w", pady=(10, 4))
        confirm_entry = ttk.Entry(dlg.body, show="*", width=34, font=FONT_UI)
        confirm_entry.pack(fill="x")

    show_var = tk.BooleanVar(value=False)

    def toggle() -> None:
        char = "" if show_var.get() else "*"
        entry.configure(show=char)
        if confirm_entry is not None:
            confirm_entry.configure(show=char)

    ttk.Checkbutton(dlg.body, text="显示分享码", variable=show_var, command=toggle).pack(anchor="w", pady=(8, 0))

    hint = tk.StringVar()
    ttk.Label(dlg.body, textvariable=hint, foreground="#c0392b").pack(anchor="w", pady=(6, 0))

    buttons = ttk.Frame(dlg.body)
    buttons.pack(fill="x", pady=(14, 0))

    def submit() -> None:
        code = entry.get().strip()
        if confirm:
            if len(code) < 4:
                hint.set("分享码至少 4 位字符")
                return
            if confirm_entry is not None and confirm_entry.get().strip() != code:
                hint.set("两次输入的分享码不一致")
                return
        dlg.result = code
        dlg.destroy()

    def clear() -> None:
        dlg.result = ""
        dlg.destroy()

    if allow_clear:
        ttk.Button(buttons, text="清除分享码", command=clear).pack(side="left")
    ttk.Button(buttons, text="取消", command=dlg._cancel).pack(side="right")
    ttk.Button(buttons, text="确定", command=submit).pack(side="right", padx=(0, 8))

    dlg.bind("<Return>", lambda _e: submit())
    dlg.bind("<Escape>", lambda _e: dlg._cancel())
    result = dlg.show()
    return result if isinstance(result, str) else None


def prompt_text(parent: tk.Misc, title: str, label: str, initial: str = "") -> str | None:
    dlg = _BaseDialog(parent, title)
    ttk.Label(dlg.body, text=label).pack(anchor="w", pady=(0, 8))
    var = tk.StringVar(value=initial)
    entry = ttk.Entry(dlg.body, textvariable=var, width=36, font=FONT_UI)
    entry.pack(fill="x")
    entry.select_range(0, "end")
    entry.focus_set()

    buttons = ttk.Frame(dlg.body)
    buttons.pack(fill="x", pady=(16, 0))

    def ok() -> None:
        value = var.get().strip()
        if not value:
            return
        dlg.result = value
        dlg.destroy()

    ttk.Button(buttons, text="取消", command=dlg._cancel).pack(side="right")
    ttk.Button(buttons, text="确定", command=ok).pack(side="right", padx=(0, 8))
    dlg.bind("<Return>", lambda _e: ok())
    dlg.bind("<Escape>", lambda _e: dlg._cancel())
    result = dlg.show()
    return result if isinstance(result, str) else None


def prompt_connect(parent: tk.Misc) -> tuple[str, int] | None:
    dlg = _BaseDialog(parent, "手动连接")
    ttk.Label(dlg.body, text="输入对方设备的地址（IP:端口），例如 192.168.1.20:50777").pack(anchor="w", pady=(0, 10))
    var = tk.StringVar(value="192.168.1.2:50777")
    entry = ttk.Entry(dlg.body, textvariable=var, width=36, font=FONT_UI)
    entry.pack(fill="x")
    entry.focus_set()
    entry.select_range(0, "end")
    hint = tk.StringVar()
    ttk.Label(dlg.body, textvariable=hint, foreground="#c0392b").pack(anchor="w", pady=(6, 0))

    buttons = ttk.Frame(dlg.body)
    buttons.pack(fill="x", pady=(12, 0))

    def ok() -> None:
        raw = var.get().strip().replace("http://", "")
        host, _, port_text = raw.partition(":")
        host = host.strip()
        if not host:
            hint.set("请输入 IP 地址")
            return
        try:
            port = int(port_text) if port_text else 50777
        except ValueError:
            hint.set("端口必须是数字")
            return
        if not 1 <= port <= 65535:
            hint.set("端口超出范围")
            return
        dlg.result = (host, port)
        dlg.destroy()

    ttk.Button(buttons, text="取消", command=dlg._cancel).pack(side="right")
    ttk.Button(buttons, text="连接", command=ok).pack(side="right", padx=(0, 8))
    dlg.bind("<Return>", lambda _e: ok())
    dlg.bind("<Escape>", lambda _e: dlg._cancel())
    result = dlg.show()
    return result if isinstance(result, tuple) else None


def ask_file_error(
    parent: tk.Misc,
    name: str,
    reason: str,
    attempt: int = 1,
    remaining: int = 0,
) -> tuple[str, bool]:
    """单个文件传输失败时的选择：返回 (retry|skip|abort, 是否对本次传输剩余失败项沿用)。"""
    dlg = _BaseDialog(parent, "文件传输失败")
    ttk.Label(dlg.body, text=f"「{name}」传输失败", font=("Microsoft YaHei UI", 10, "bold")).pack(anchor="w")
    detail = f"原因：{reason}"
    if attempt > 1:
        detail += f"（已尝试 {attempt} 次）"
    if remaining > 0:
        detail += f"\n本次传输还剩 {remaining} 个项目未处理。"
    ttk.Label(dlg.body, text=detail, wraplength=380, justify="left").pack(anchor="w", pady=(6, 0))

    ttk.Label(
        dlg.body,
        text="可以重试该文件，或跳过它继续传输其余文件。",
        wraplength=380,
        justify="left",
        style="Hint.TLabel",
    ).pack(anchor="w", pady=(8, 0))

    apply_rest = tk.BooleanVar(value=False)
    ttk.Checkbutton(dlg.body, text="本次传输中其余失败项也这样处理", variable=apply_rest).pack(
        anchor="w", pady=(10, 0)
    )

    buttons = ttk.Frame(dlg.body)
    buttons.pack(fill="x", pady=(14, 0))

    def choose(value: str) -> None:
        dlg.result = (value, bool(apply_rest.get()))
        dlg.destroy()

    ttk.Button(buttons, text="放弃剩余传输", command=lambda: choose("abort")).pack(side="left")
    ttk.Button(buttons, text="跳过此文件", command=lambda: choose("skip")).pack(side="right")
    ttk.Button(buttons, text="重试该文件", style="Accent.TButton", command=lambda: choose("retry")).pack(
        side="right", padx=(0, 8)
    )

    dlg.bind("<Escape>", lambda _e: choose("skip"))
    result = dlg.show()
    if isinstance(result, tuple) and len(result) == 2:
        return str(result[0]), bool(result[1])
    return "skip", False


class TextEditorDialog(tk.Toplevel):
    """远程文本文件编辑器。"""

    def __init__(self, parent: tk.Misc, title: str, text: str) -> None:
        super().__init__(parent)
        self.title(title)
        self.geometry("880x600")
        self.transient(parent.winfo_toplevel())
        self.result: str | None = None

        frame = ttk.Frame(self, padding=10)
        frame.pack(fill="both", expand=True)
        self.text = tk.Text(frame, wrap="none", undo=True, font=("Consolas", 10), relief="flat", borderwidth=1)
        yscroll = ttk.Scrollbar(frame, orient="vertical", command=self.text.yview)
        xscroll = ttk.Scrollbar(frame, orient="horizontal", command=self.text.xview)
        self.text.configure(yscrollcommand=yscroll.set, xscrollcommand=xscroll.set)
        self.text.grid(row=0, column=0, sticky="nsew")
        yscroll.grid(row=0, column=1, sticky="ns")
        xscroll.grid(row=1, column=0, sticky="ew")
        frame.rowconfigure(0, weight=1)
        frame.columnconfigure(0, weight=1)
        self.text.insert("1.0", text)

        bar = ttk.Frame(self, padding=(10, 0, 10, 10))
        bar.pack(fill="x")
        ttk.Label(bar, text="Ctrl+S 保存并上传；编码 UTF-8").pack(side="left")
        ttk.Button(bar, text="取消", command=self._cancel).pack(side="right")
        ttk.Button(bar, text="保存并上传", command=self._save).pack(side="right", padx=(0, 8))

        self.bind("<Control-s>", lambda _e: self._save())
        self.bind("<Escape>", lambda _e: self._cancel())
        self.protocol("WM_DELETE_WINDOW", self._cancel)
        self.grab_set()
        self.update_idletasks()
        pw, ph = parent.winfo_toplevel().winfo_width(), parent.winfo_toplevel().winfo_height()
        px, py = parent.winfo_toplevel().winfo_rootx(), parent.winfo_toplevel().winfo_rooty()
        self.geometry(f"+{px + max(0, (pw - 880) // 2)}+{py + max(0, (ph - 600) // 3)}")
        self.text.focus_set()

    def _save(self) -> None:
        self.result = self.text.get("1.0", "end-1c")
        self.destroy()

    def _cancel(self) -> None:
        self.result = None
        self.destroy()
