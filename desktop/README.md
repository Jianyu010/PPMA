# PPMA desktop shell

A thin Electron window around the GUI PPMA serves at `/app/` (ADR-0027). The GUI itself lives in
`src/ppma/api/gui_assets/`; this folder only starts PPMA, shows the window and owns the tray.

| File | Role |
|---|---|
| `main.js` | attach to PPMA or start it as a sidecar; window; hide on close; tray (Open, Open at login, Quit) |
| `preload.js` | exposes `window.ppmaShell` = `{ platform, setupToken() }` to the page; nothing else |
| `icons.py` | draws `icon.png` and the tray template PNGs (stdlib only) |

Config: `~/.config/ppma/desktop.json` (`ppma`, `port`, `profile`), written by the installer;
`PPMA_BIN`, `PPMA_PORT`, `PPMA_PROFILE` override it. Sidecar log: `~/Library/Logs/PPMA/ppma.log`
(macOS). The sidecar runs `--profile fake` until a profile for real users exists (#113).

Run it during development, without installing (needs Node):

```bash
npx electron@44.4.5 desktop
```

Install it for real: `PPMA_SOURCE=. sh scripts/install.sh` (see the repo README).
