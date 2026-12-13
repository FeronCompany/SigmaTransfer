"""一键打包：自动安装 PyInstaller 并把 exe 输出到隔壁 output 目录。

用法：python build.py
"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
APP_NAME = "SigmaTransfer"


def log(message: str) -> None:
    print(f"[build] {message}", flush=True)


def ensure_pyinstaller() -> None:
    if importlib.util.find_spec("PyInstaller") is not None:
        return
    log("未检测到 PyInstaller，正在自动安装…")
    subprocess.check_call([sys.executable, "-m", "pip", "install", "--upgrade", "pyinstaller"])
    if importlib.util.find_spec("PyInstaller") is None:
        raise SystemExit("PyInstaller 安装失败，请手动执行：pip install pyinstaller")


def resolve_output_dir() -> Path:
    parent = ROOT.parent
    for name in ("output", "Output"):
        candidate = parent / name
        if candidate.is_dir():
            return candidate
    target = parent / "output"
    target.mkdir(parents=True, exist_ok=True)
    return target


def main() -> int:
    if sys.version_info < (3, 9):
        raise SystemExit("需要 Python 3.9 或更高版本")
    ensure_pyinstaller()

    output_dir = resolve_output_dir()
    build_dir = ROOT / "build"
    build_dir.mkdir(exist_ok=True)
    log(f"输出目录：{output_dir}")

    exe = output_dir / f"{APP_NAME}.exe"
    if exe.exists():
        try:
            exe.unlink()
        except OSError:
            log("警告：旧 exe 正被占用，请先关闭正在运行的 SigmaTransfer")

    icon = ROOT / "assets" / "sigma.ico"
    assets = ROOT / "assets"
    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        APP_NAME,
        "--paths",
        str(ROOT / "src"),
        "--distpath",
        str(output_dir),
        "--workpath",
        str(build_dir),
        "--specpath",
        str(build_dir),
    ]
    if icon.is_file():
        cmd += ["--icon", str(icon), "--add-data", f"{assets}{os.pathsep}assets"]
    else:
        log("警告：未找到 assets/sigma.ico，将使用默认图标")
    cmd.append(str(ROOT / "run.py"))
    log("正在打包…")
    subprocess.check_call(cmd)
    if not exe.exists():
        log("打包失败：未生成 exe")
        return 1
    log(f"完成：{exe}（{exe.stat().st_size / 1024 / 1024:.1f} MB）")
    subprocess.call(["explorer", "/select,", str(exe)])
    return 0


if __name__ == "__main__":
    sys.exit(main())
