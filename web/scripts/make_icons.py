"""Draw the PWA icons as PNGs (no image libraries): the favicon's rising line.

Full-bleed square with the mark inside the maskable safe zone, so one image
works as a normal icon, an Android maskable icon and an iOS home-screen icon
(iOS rounds the corners itself).

    uv run python web/scripts/make_icons.py
"""

from __future__ import annotations

import math
import struct
import sys
import zlib
from itertools import pairwise
from pathlib import Path

BG = (0x1F, 0x6F, 0x5C)
FG = (0xFF, 0xFF, 0xFF)
# The favicon's path (64x64 box), scaled to sit inside the maskable safe zone.
POINTS = [(14, 44), (26, 32), (34, 40), (50, 22)]
STROKE = 7.0
SAMPLES = 3  # per axis, for anti-aliasing
OUT = Path(__file__).resolve().parent.parent / "static"
SIZES = {"icon-192.png": 192, "icon-512.png": 512, "apple-touch-icon.png": 180}


Point = tuple[float, float]


def _segment_distance(px: float, py: float, a: Point, b: Point) -> float:
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(px - (ax + t * dx), py - (ay + t * dy))


def render(size: int) -> bytes:
    scale = size * 0.75 / 64  # the mark spans ~55% (inside the 80% maskable safe zone)
    offset = size * 0.125
    pts = [(offset + x * scale, offset + (y - 1) * scale) for x, y in POINTS]
    half = STROKE * scale / 2
    rows = []
    for y in range(size):
        row = bytearray([0])  # PNG filter: none
        for x in range(size):
            hits = 0
            for sy in range(SAMPLES):
                for sx in range(SAMPLES):
                    px = x + (sx + 0.5) / SAMPLES
                    py = y + (sy + 0.5) / SAMPLES
                    d = min(_segment_distance(px, py, a, b) for a, b in pairwise(pts))
                    hits += d <= half
            cover = hits / (SAMPLES * SAMPLES)
            row += bytes(round(b + (f - b) * cover) for b, f in zip(BG, FG, strict=True))
        rows.append(bytes(row))
    return png(size, b"".join(rows))


def png(size: int, raw: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + crc

    header = struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0)  # 8-bit RGB
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


if __name__ == "__main__":
    for name, size in SIZES.items():
        (OUT / name).write_bytes(render(size))
        sys.stdout.write(f"wrote static/{name} ({size}x{size})\n")
