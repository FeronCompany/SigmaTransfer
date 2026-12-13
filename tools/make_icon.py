"""生成 SigmaTransfer 图标：黑底白色大写 Σ，输出多尺寸 ico 与预览 png。

用法：python tools/make_icon.py
仅使用标准库（zlib/struct），不需要 Pillow。
"""

from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "assets"
SIZES = (16, 24, 32, 48, 64, 128, 256)

BG = (0, 0, 0)
FG = (255, 255, 255)
STROKE = 0.14
MARGIN = 0.04
RADIUS = 0.16

SIGMA_SEGMENTS = (
    (0.15, 0.13, 0.85, 0.13),
    (0.15, 0.87, 0.85, 0.87),
    (0.15, 0.13, 0.62, 0.50),
    (0.62, 0.50, 0.15, 0.87),
)


def _seg_distance(x: float, y: float, x1: float, y1: float, x2: float, y2: float) -> float:
    dx, dy = x2 - x1, y2 - y1
    length_sq = dx * dx + dy * dy
    if length_sq <= 1e-12:
        return math.hypot(x - x1, y - y1)
    t = ((x - x1) * dx + (y - y1) * dy) / length_sq
    t = 0.0 if t < 0.0 else (1.0 if t > 1.0 else t)
    return math.hypot(x - (x1 + t * dx), y - (y1 + t * dy))


def _in_glyph(x: float, y: float) -> bool:
    half = STROKE / 2
    return any(_seg_distance(x, y, *seg) <= half for seg in SIGMA_SEGMENTS)


def _in_background(x: float, y: float) -> bool:
    x0 = y0 = MARGIN
    x1 = y1 = 1.0 - MARGIN
    if not (x0 <= x <= x1 and y0 <= y <= y1):
        return False
    qx = max(x0 + RADIUS - x, 0.0, x - (x1 - RADIUS))
    qy = max(y0 + RADIUS - y, 0.0, y - (y1 - RADIUS))
    return qx * qx + qy * qy <= RADIUS * RADIUS


def render_rgba(size: int) -> bytes:
    samples = 6 if size <= 32 else 4 if size <= 64 else 3 if size <= 128 else 2
    total = samples * samples
    step = 1.0 / samples
    scale = 1.0 / size
    data = bytearray(size * size * 4)
    br, bg_, bb = BG
    for py in range(size):
        for px in range(size):
            covered = 0
            inked = 0
            for sy in range(samples):
                y = (py + (sy + 0.5) * step) * scale
                for sx in range(samples):
                    x = (px + (sx + 0.5) * step) * scale
                    if _in_background(x, y):
                        covered += 1
                        if _in_glyph(x, y):
                            inked += 1
            if covered == 0:
                continue
            idx = (py * size + px) * 4
            mix = inked / covered
            data[idx] = int(round(br + (FG[0] - br) * mix))
            data[idx + 1] = int(round(bg_ + (FG[1] - bg_) * mix))
            data[idx + 2] = int(round(bb + (FG[2] - bb) * mix))
            data[idx + 3] = int(round(255 * covered / total))
    return bytes(data)


def write_png(path: Path, rgba: bytes, size: int) -> None:
    raw = b"".join(b"\x00" + rgba[y * size * 4 : (y + 1) * size * 4] for y in range(size))

    def chunk(tag: bytes, payload: bytes) -> bytes:
        return struct.pack(">I", len(payload)) + tag + payload + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    path.write_bytes(
        b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")
    )


def dib_image(rgba: bytes, size: int) -> bytes:
    rows = []
    for y in range(size - 1, -1, -1):
        row = bytearray()
        for x in range(size):
            i = (y * size + x) * 4
            row += bytes((rgba[i + 2], rgba[i + 1], rgba[i], rgba[i + 3]))
        rows.append(bytes(row))
    xor = b"".join(rows)
    mask_stride = ((size + 31) // 32) * 4
    mask = b"\x00" * (mask_stride * size)
    header = struct.pack("<IiiHHIIiiII", 40, size, size * 2, 1, 32, 0, len(xor) + len(mask), 0, 0, 0, 0)
    return header + xor + mask


def write_ico(path: Path, images: list[tuple[int, bytes]]) -> None:
    count = len(images)
    directory = bytearray()
    payload = bytearray()
    offset = 6 + 16 * count
    for size, data in images:
        directory += struct.pack(
            "<BBBBHHII",
            size if size < 256 else 0,
            size if size < 256 else 0,
            0,
            0,
            1,
            32,
            len(data),
            offset,
        )
        payload += data
        offset += len(data)
    path.write_bytes(struct.pack("<HHH", 0, 1, count) + bytes(directory) + bytes(payload))


def main() -> int:
    ASSETS.mkdir(parents=True, exist_ok=True)
    images: list[tuple[int, bytes]] = []
    for size in SIZES:
        rgba = render_rgba(size)
        images.append((size, dib_image(rgba, size)))
        if size == 256:
            write_png(ASSETS / "sigma.png", rgba, size)
        print(f"rendered {size}x{size}")
    ico = ASSETS / "sigma.ico"
    write_ico(ico, images)
    print(f"ico  -> {ico} ({ico.stat().st_size} bytes)")
    print(f"png  -> {ASSETS / 'sigma.png'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
