"""传输记录页与设置页。"""

from __future__ import annotations

import os
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from typing import Any

from .. import APP_TITLE, APP_VERSION
from ..config import app_dir
from ..network import local_ipv4_addresses

FONT_MONO = ("Consolas", 9)
FONT_BOLD = ("Microsoft YaHei UI", 9, "bold")


class SettingsTabMixin:
    ctx: Any

    # ---------------- 传输记录 ----------------
    def _build_log_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=10)
        self.notebook.add(tab, text="传输记录")
        bar = ttk.Frame(tab)
        bar.pack(fill="x", pady=(0, 6))
        ttk.Label(bar, text="运行日志", font=FONT_BOLD).pack(side="left")
        ttk.Button(bar, text="打开日志目录", command=self._open_log_dir).pack(side="right")
        ttk.Button(bar, text="清空显示", command=self._clear_log).pack(side="right", padx=(0, 8))

        box = ttk.Frame(tab)
        box.pack(fill="both", expand=True)
        self.log_text = tk.Text(box, wrap="none", font=FONT_MONO, state="disabled", relief="flat", borderwidth=1)
        scroll = ttk.Scrollbar(box, orient="vertical", command=self.log_text.yview)
        self.log_text.configure(yscrollcommand=scroll.set)
        self.log_text.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

    def _append_log(self, line: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > 2000:
            self.log_text.delete("1.0", f"{lines - 1500}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _clear_log(self) -> None:
        self.log_text.configure(state="normal")
        self.log_text.delete("1.0", "end")
        self.log_text.configure(state="disabled")

    def _open_log_dir(self) -> None:
        try:
            os.startfile(str(app_dir()))  # noqa: S606
        except OSError as exc:
            messagebox.showerror("打开失败", str(exc), parent=self)

    # ---------------- 设置 ----------------
    def _build_settings_tab(self) -> None:
        tab = ttk.Frame(self.notebook, padding=16)
        self.notebook.add(tab, text="设置")

        form = ttk.LabelFrame(tab, text="本机设置", padding=14)
        form.pack(fill="x")
        self.var_device_name = tk.StringVar(value=self.ctx.config.device_name)
        self.var_http_port = tk.StringVar(value=str(self.ctx.config.http_port))
        self.var_udp_port = tk.StringVar(value=str(self.ctx.config.discovery_port))
        self.var_download_dir = tk.StringVar(value=self.ctx.config.download_dir)
        self.var_autostart = tk.BooleanVar(value=self.ctx.config.auto_start_server)

        rows = [
            ("设备名称", "局域网内其他用户看到的名称", self.var_device_name, "entry"),
            ("共享服务端口", "对方通过该 TCP 端口访问（默认 50777）", self.var_http_port, "entry"),
            ("发现服务端口", "局域网广播使用该 UDP 端口（默认 50778）", self.var_udp_port, "entry"),
            ("默认下载目录", "保存对方共享文件的默认位置", self.var_download_dir, "dir"),
        ]
        for idx, (label, hint, var, kind) in enumerate(rows):
            ttk.Label(form, text=label, font=FONT_BOLD).grid(row=idx, column=0, sticky="w", pady=6)
            if kind == "dir":
                holder = ttk.Frame(form)
                holder.grid(row=idx, column=1, sticky="ew", pady=6)
                ttk.Entry(holder, textvariable=var, width=48).pack(side="left", fill="x", expand=True)
                ttk.Button(holder, text="浏览…", command=self._choose_download_dir).pack(side="left", padx=(8, 0))
            else:
                ttk.Entry(form, textvariable=var, width=50).grid(row=idx, column=1, sticky="w", pady=6)
            ttk.Label(form, text=hint, style="Hint.TLabel").grid(row=idx, column=2, sticky="w", padx=(14, 0))
        form.columnconfigure(1, weight=1)

        ttk.Checkbutton(form, text="启动程序时自动开启共享服务（默认关闭）", variable=self.var_autostart).grid(
            row=len(rows), column=1, sticky="w", pady=(4, 0)
        )
        ttk.Button(form, text="保存并重启服务", style="Accent.TButton", command=self._save_settings).grid(
            row=len(rows) + 1, column=1, sticky="w", pady=(14, 0)
        )

        opts = ttk.LabelFrame(tab, text="传输选项", padding=14)
        opts.pack(fill="x", pady=(12, 0))
        self.var_error_policy = tk.StringVar(value=self.ctx.config.on_file_error)
        self.var_skip_over = tk.StringVar(value=str(self.ctx.config.skip_over_mb))
        self.var_reconnect = tk.BooleanVar(value=self.ctx.config.auto_reconnect)
        self.var_retries = tk.StringVar(value=str(self.ctx.config.transfer_retries))

        ttk.Label(opts, text="遇到文件错误时（没有权限、文件被占用、读取失败等）：", font=FONT_BOLD).grid(
            row=0, column=0, columnspan=3, sticky="w"
        )
        policy_row = ttk.Frame(opts)
        policy_row.grid(row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))
        for value, text in (
            ("ask", "每次询问（可重试该文件或跳过）"),
            ("skip", "自动跳过并继续传输其余文件"),
            ("abort", "立即停止整批传输"),
        ):
            ttk.Radiobutton(policy_row, text=text, value=value, variable=self.var_error_policy).pack(
                side="left", padx=(0, 18)
            )
        ttk.Checkbutton(
            opts, text="连接中断后自动重连（最多尝试 8 次，期间保留当前目录视图）", variable=self.var_reconnect
        ).grid(row=2, column=0, columnspan=3, sticky="w", pady=(8, 0))

        size_row = ttk.Frame(opts)
        size_row.grid(row=3, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Label(size_row, text="跳过超过").pack(side="left")
        ttk.Entry(size_row, textvariable=self.var_skip_over, width=8).pack(side="left", padx=(6, 6))
        ttk.Label(size_row, text="MB 的文件（0 表示不限制）").pack(side="left")
        ttk.Label(size_row, text="断线重试次数").pack(side="left", padx=(18, 0))
        ttk.Entry(size_row, textvariable=self.var_retries, width=6).pack(side="left", padx=(6, 6))
        ttk.Button(size_row, text="保存传输选项", command=self._save_transfer_options).pack(side="left", padx=(8, 0))
        ttk.Label(opts, text="修改后立即生效，无需重启共享服务。", style="Hint.TLabel").grid(
            row=4, column=0, columnspan=3, sticky="w", pady=(8, 0)
        )

        info = ttk.LabelFrame(tab, text="关于", padding=14)
        info.pack(fill="both", expand=True, pady=(12, 0))
        ips = "、".join(local_ipv4_addresses()) or "未获取到局域网地址"
        text = (
            f"{APP_TITLE}  v{APP_VERSION}\n\n"
            f"本机地址：{ips}\n"
            f"配置文件：{app_dir() / 'config.json'}\n"
            f"运行日志：{app_dir() / 'sigma.log'}\n\n"
            "使用说明：\n"
            "  1. 在「共享目录」中添加要分享的目录，按需切换读写权限，并设置对所有共享生效的访问分享码。\n"
            "  2. 只有被访问的一端需要点击窗口右上角「开启共享」；访问端无需开启也能发现并浏览他人目录。\n"
            "  3. 对方在「局域网访问」中即可看到本机设备，输入一次分享码后即可浏览全部共享目录。\n"
            "  4. 分享码连续输错 3 次，本机会拒绝该客户端访问全部共享，可在「拒绝名单」中解除。\n"
            "  5. 传输全程仅在本机所在的局域网内进行，数据不经过互联网服务器。\n\n"
            "提示：首次运行如出现 Windows 防火墙提示，请选择「允许访问」，否则对方无法发现本机。"
        )
        ttk.Label(info, text=text, justify="left", wraplength=900).pack(anchor="w")

    def _choose_download_dir(self) -> None:
        folder = filedialog.askdirectory(title="选择默认下载目录", initialdir=self.var_download_dir.get() or None)
        if folder:
            self.var_download_dir.set(folder)

    def _save_settings(self) -> None:
        name = self.var_device_name.get().strip() or "SigmaTransfer"
        try:
            http_port = int(self.var_http_port.get().strip())
            udp_port = int(self.var_udp_port.get().strip())
        except ValueError:
            messagebox.showerror("保存失败", "端口必须是数字。", parent=self)
            return
        if not (1024 <= http_port <= 65535 and 1024 <= udp_port <= 65535):
            messagebox.showerror("保存失败", "端口范围应在 1024 - 65535 之间。", parent=self)
            return
        if http_port == udp_port:
            messagebox.showerror("保存失败", "共享服务端口与发现服务端口不能相同。", parent=self)
            return
        cfg = self.ctx.config
        cfg.device_name = name
        cfg.http_port = http_port
        cfg.discovery_port = udp_port
        cfg.download_dir = self.var_download_dir.get().strip() or str(Path.home())
        cfg.auto_start_server = bool(self.var_autostart.get())
        cfg.save()
        Path(cfg.download_dir).mkdir(parents=True, exist_ok=True)
        self.ctx.log(f"设置已更新：设备名「{name}」，HTTP {http_port}，UDP {udp_port}")
        if self.ctx.server.running:
            self._restart_network(notify=True)
        else:
            self.ctx.restart_network()
            self._refresh_server_status()
            self._refresh_peers()
            messagebox.showinfo(
                "已保存",
                "设置已保存。共享当前处于关闭状态，点击窗口右上角「开启共享」即可开始分享。",
                parent=self,
            )

    def _save_transfer_options(self) -> None:
        try:
            skip_over = int(self.var_skip_over.get().strip() or 0)
            retries = int(self.var_retries.get().strip() or 0)
        except ValueError:
            messagebox.showerror("保存失败", "「跳过大小」与「重试次数」必须是整数。", parent=self)
            return
        if skip_over < 0 or not (0 <= retries <= 10):
            messagebox.showerror("保存失败", "「跳过大小」不能小于 0，「重试次数」应在 0 - 10 之间。", parent=self)
            return
        cfg = self.ctx.config
        cfg.on_file_error = str(self.var_error_policy.get() or "ask")
        cfg.skip_over_mb = skip_over
        cfg.auto_reconnect = bool(self.var_reconnect.get())
        cfg.transfer_retries = retries
        cfg.save()
        policy_text = {"ask": "每次询问", "skip": "自动跳过", "abort": "立即停止"}.get(cfg.on_file_error, "每次询问")
        self.ctx.log(
            f"传输选项已更新：文件错误处理={policy_text}，跳过超过 {skip_over} MB，"
            f"自动重连={cfg.auto_reconnect}，断线重试 {retries} 次"
        )
        self._set_footer("传输选项已保存")
        messagebox.showinfo("已保存", "传输选项已保存，立即生效。", parent=self)

    def _restart_network(self, notify: bool = False) -> None:
        ok, error = self.ctx.restart_network()
        self._refresh_server_status()
        if ok:
            self._refresh_peers()
            if notify:
                messagebox.showinfo("已保存", f"设置已保存，共享服务已重启（端口 {self.ctx.server.port}）。", parent=self)
        else:
            messagebox.showerror("服务启动失败", error or "端口不可用", parent=self)
