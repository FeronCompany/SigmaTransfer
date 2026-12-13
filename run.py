"""SigmaTransfer 启动入口。"""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SRC = ROOT / "src"
if SRC.is_dir() and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))


def _enable_dpi_awareness() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - 旧系统不支持时忽略
        try:
            ctypes.windll.user32.SetProcessDPIAware()  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass


def main() -> int:
    _enable_dpi_awareness()
    from sigmatransfer.app import AppContext
    from sigmatransfer.ui.main_window import MainWindow

    ctx = AppContext()
    window = MainWindow(ctx)
    window.mainloop()
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - 启动失败时给出可读提示
        import traceback

        detail = traceback.format_exc()
        try:
            import tkinter as tk
            from tkinter import messagebox

            root = tk.Tk()
            root.withdraw()
            messagebox.showerror("SigmaTransfer 启动失败", f"{exc}\n\n{detail}")
            root.destroy()
        except Exception:  # noqa: BLE001
            pass
        print(detail, file=sys.stderr)
        sys.exit(1)
