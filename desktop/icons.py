"""Draw the desktop shell's icons (stdlib only): ``python3 desktop/icons.py``.

Writes ``trayTemplate.png`` / ``trayTemplate@2x.png`` (menu-bar template: black + alpha) and
``icon.png`` (1024 px app icon, same mark as ``src/ppma/api/gui_assets/icon.svg``) and ``icon.ico``
(the same icon in Windows' shell sizes, as 32-bit PNG frames). The macOS installer turns
``icon.png`` into the ``.icns``; the Windows installer ships ``icon.ico`` as it is, so both come
from one master (#850). Re-run after changing the mark; commit the PNGs and the ICO.
"""

import math
import struct
import zlib
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).parent
Pixel = tuple[int, int, int, int]


ICO_SIZES = (16, 24, 32, 48, 64, 128, 256)


def png(size: int, pixel: Callable[[float, float], Pixel], samples: int = 4) -> bytes:
    """Render ``pixel(x, y)`` on a unit square, supersampled, as an RGBA PNG."""
    rows = bytearray()
    for y in range(size):
        rows.append(0)
        for x in range(size):
            acc = [0.0, 0.0, 0.0, 0.0]
            for sy in range(samples):
                for sx in range(samples):
                    u = (x + (sx + 0.5) / samples) / size
                    v = (y + (sy + 0.5) / samples) / size
                    r, g, b, a = pixel(u, v)
                    acc[0] += r * a
                    acc[1] += g * a
                    acc[2] += b * a
                    acc[3] += a
            alpha = acc[3] / samples**2
            color = [int(acc[i] / acc[3]) if acc[3] else 0 for i in range(3)]
            rows.extend((*color, int(alpha)))

    def chunk(kind: bytes, data: bytes) -> bytes:
        crc = struct.pack(">I", zlib.crc32(kind + data))
        return struct.pack(">I", len(data)) + kind + data + crc

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", header)
        + chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + chunk(b"IEND", b"")
    )


def ico(frames: dict[int, bytes]) -> bytes:
    """Pack PNG frames into an ICO (Windows Vista+ reads PNG-compressed entries)."""
    header = struct.pack("<HHH", 0, 1, len(frames))
    offset = len(header) + 16 * len(frames)
    entries, body = b"", b""
    for size, data in sorted(frames.items()):
        entries += struct.pack("<BBBBHHII", size % 256, size % 256, 0, 0, 1, 32, len(data), offset)
        offset += len(data)
        body += data
    return header + entries + body


def ring(d: float, radius: float, width: float) -> bool:
    return abs(d - radius) <= width / 2


def mark(x: float, y: float, ink: tuple[int, int, int], fade: bool) -> Pixel | None:
    """The PPMA mark: a dot inside two rings (outer rings fainter)."""
    d = math.hypot(x - 0.5, y - 0.5)
    if d <= 0.075:
        return (*ink, 255)
    if ring(d, 0.18, 0.05):
        return (*ink, 170 if fade else 255)
    if ring(d, 0.30, 0.05):
        return (*ink, 95 if fade else 150)
    return None


def tray(x: float, y: float) -> Pixel:
    # Template images are drawn black; macOS recolours them for light and dark menu bars.
    scaled = mark(0.5 + (x - 0.5) * 0.82, 0.5 + (y - 0.5) * 0.82, (0, 0, 0), fade=False)
    return scaled or (0, 0, 0, 0)


def app_icon(x: float, y: float) -> Pixel:
    # macOS icon grid: an 824 px rounded square centred on a 1024 canvas.
    inset, radius = 100 / 1024, 185 / 1024
    cx = min(max(x, inset + radius), 1 - inset - radius)
    cy = min(max(y, inset + radius), 1 - inset - radius)
    if math.hypot(x - cx, y - cy) > radius:
        return (0, 0, 0, 0)
    inner = mark(0.5 + (x - 0.5) * 1.25, 0.5 + (y - 0.5) * 1.25, (233, 228, 216), fade=True)
    if inner is None:
        return (47, 74, 60, 255)
    # blend the mark over the sage background
    a = inner[3] / 255
    return (
        int(inner[0] * a + 47 * (1 - a)),
        int(inner[1] * a + 74 * (1 - a)),
        int(inner[2] * a + 60 * (1 - a)),
        255,
    )


if __name__ == "__main__":
    (HERE / "trayTemplate.png").write_bytes(png(18, tray))
    (HERE / "trayTemplate@2x.png").write_bytes(png(36, tray))
    (HERE / "icon.png").write_bytes(png(1024, app_icon, samples=2))
    (HERE / "icon.ico").write_bytes(ico({size: png(size, app_icon) for size in ICO_SIZES}))
