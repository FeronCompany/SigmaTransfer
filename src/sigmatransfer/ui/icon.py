"""窗口与程序图标。"""

from __future__ import annotations

import sys
import tkinter as tk
from pathlib import Path


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        bundled = getattr(sys, "_MEIPASS", None)
        return Path(bundled) if bundled else Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[3]


def icon_path() -> Path:
    return _base_dir() / "assets" / "sigma.ico"


def apply_window_icon(window: tk.Misc) -> None:
    """设置窗口及后续所有对话框的图标；图标缺失时静默跳过。"""
    path = icon_path()
    if not path.is_file():
        return
    try:
        window.iconbitmap(default=str(path))
    except tk.TclError:
        try:
            window.iconbitmap(str(path))
        except tk.TclError:
            pass
