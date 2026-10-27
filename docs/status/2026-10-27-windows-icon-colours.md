- 2026-10-27 — **Windows shows the macOS icon's colours (#850)**: `desktop/icons.py` now also
  writes `desktop/icon.ico` (16–256 px, 32-bit PNG frames) from the master that becomes the macOS
  `.icns`; `install.ps1` ships it instead of re-encoding `icon.png` through GDI+ `GetHicon`, which
  saved a 16-colour icon. On Windows and Linux the window and tray use the colour `icon.png`
  rather than Electron's icon and the black macOS template. `tests/api/test_desktop_icons.py`
  compares every ICO frame's colours with the master.
