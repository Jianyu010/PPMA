"""Windows uses the same app icon as macOS (#850).

The macOS installer turns ``desktop/icon.png`` into the ``.icns``; Windows ships the committed
``desktop/icon.ico`` that ``desktop/icons.py`` renders from the same mark. GDI+'s
``GetHicon``/``Icon.Save`` wrote a 16-colour icon, which is why the colours drifted.
"""

from __future__ import annotations

import struct
import zlib
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
DESKTOP = REPO / "desktop"
INSTALLER = REPO / "scripts" / "install.ps1"
MAIN = DESKTOP / "main.js"

Pixels = list[tuple[int, int, int, int]]


def decode_png(data: bytes) -> tuple[int, Pixels]:
    """Decode an 8-bit RGBA, non-interlaced PNG (all five row filters)."""
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    pos, idat, width = 8, b"", 0
    while pos < len(data):
        (length,) = struct.unpack(">I", data[pos : pos + 4])
        kind, body = data[pos + 4 : pos + 8], data[pos + 8 : pos + 8 + length]
        if kind == b"IHDR":
            width, height, depth, color, _, _, interlace = struct.unpack(">IIBBBBB", body)
            assert (depth, color, interlace, width) == (8, 6, 0, height)
        elif kind == b"IDAT":
            idat += body
        pos += 12 + length
    raw, stride, prev = zlib.decompress(idat), width * 4, bytearray(width * 4)
    pixels: Pixels = []
    for y in range(width):
        row_filter = raw[y * (stride + 1)]
        line = bytearray(raw[y * (stride + 1) + 1 : (y + 1) * (stride + 1)])
        for i in range(stride):
            a = line[i - 4] if i >= 4 else 0
            b, c = prev[i], prev[i - 4] if i >= 4 else 0
            if row_filter == 1:
                line[i] = (line[i] + a) & 0xFF
            elif row_filter == 2:
                line[i] = (line[i] + b) & 0xFF
            elif row_filter == 3:
                line[i] = (line[i] + (a + b) // 2) & 0xFF
            elif row_filter == 4:
                p = a + b - c
                pa, pb, pc = abs(p - a), abs(p - b), abs(p - c)
                line[i] = (line[i] + (a if pa <= pb and pa <= pc else b if pb <= pc else c)) & 0xFF
        pixels.extend((line[i], line[i + 1], line[i + 2], line[i + 3]) for i in range(0, stride, 4))
        prev = line
    return width, pixels


def ico_frames(data: bytes) -> dict[int, bytes]:
    reserved, kind, count = struct.unpack("<HHH", data[:6])
    assert (reserved, kind) == (0, 1)
    frames = {}
    for i in range(count):
        w, _, _, _, _, _, size, offset = struct.unpack("<BBBBHHII", data[6 + 16 * i : 22 + 16 * i])
        frames[w or 256] = data[offset : offset + size]
    return frames


def mean_opaque(pixels: Pixels) -> tuple[float, float, float]:
    opaque = [p for p in pixels if p[3] == 255]
    assert opaque
    r, g, b = (sum(p[i] for p in opaque) / len(opaque) for i in range(3))
    return r, g, b


def test_windows_icon_has_every_shell_size_in_full_colour() -> None:
    frames = ico_frames((DESKTOP / "icon.ico").read_bytes())
    assert sorted(frames) == [16, 24, 32, 48, 64, 128, 256]
    for size, frame in frames.items():
        width, _ = decode_png(frame)  # 32-bit RGBA PNG frames, never a 16-colour bitmap
        assert width == size


def test_windows_icon_colours_match_the_macos_master() -> None:
    _, master = decode_png((DESKTOP / "icon.png").read_bytes())
    want = mean_opaque(master)
    assert (
        max(abs(a - b) for a, b in zip(want, (47, 74, 60), strict=True)) < 40
    )  # sage, as icon.svg
    for size, frame in ico_frames((DESKTOP / "icon.ico").read_bytes()).items():
        got = mean_opaque(decode_png(frame)[1])
        assert max(abs(a - b) for a, b in zip(want, got, strict=True)) < 6, (size, want, got)
        assert (47, 74, 60, 255) in decode_png(frame)[1]  # the exact background colour survives


def test_windows_installer_ships_the_committed_icon_instead_of_converting() -> None:
    script = INSTALLER.read_text(encoding="utf-8")
    assert "GetHicon" not in script
    assert "Convert-PngToIcon" not in script
    assert "desktop\\icon.ico" in script
    assert "desktop\\icon.png" in script


def test_windows_window_and_tray_use_the_colour_icon() -> None:
    main = MAIN.read_text(encoding="utf-8")
    # The window's taskbar icon would otherwise be electron.exe's own, and a template image is
    # recoloured only by macOS: on Windows the tray would show a black mark.
    window_blocks = main.split("new BrowserWindow({")[1:]
    assert len(window_blocks) >= 1
    for block in window_blocks:
        options = block.split("});")[0]
        assert "icon: APP_ICON" in options
    assert 'APP_ICON ?? path.join(__dirname, "trayTemplate.png")' in main
    # An app directory an older installer filled has no icon.png (#1611 F1).
    assert "fs.existsSync(COLOUR_ICON) ? COLOUR_ICON : undefined" in main


def test_splash_start_error_and_question_windows_use_colour_icon() -> None:
    main = MAIN.read_text(encoding="utf-8")
    for fn in ("showStartup", "showStartError", "showAsk"):
        fn_body = main.split(f"function {fn}")[1].split("function ")[0]
        assert "icon: APP_ICON" in fn_body, f"{fn} must specify icon: APP_ICON"


def test_windows_installer_still_installs_a_ref_without_the_ico() -> None:
    # Refs older than #850 have no desktop/icon.ico; the copy must not abort the install (#1611 F2).
    script = INSTALLER.read_text(encoding="utf-8")
    assert "if (Test-Path -LiteralPath $sourceIco) { 'ppma.ico' } else { 'PPMA.exe' }" in script
    assert "(Join-Path $ProgramDir $shortcutIcon)" in script
