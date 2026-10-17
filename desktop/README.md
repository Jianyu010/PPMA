# PPMA desktop shell

A thin Electron window around the GUI PPMA serves at `/app/` (ADR-0027). The GUI itself lives in
`src/ppma/api/gui_assets/`; this folder only starts PPMA, shows the window and owns the tray.

| File | Role |
|---|---|
| `main.js` | attach to PPMA or start it as a sidecar; window; hide on close; tray (Open, Open at login, Quit) |
| `sidecar.js` | the sidecar's `ppma serve` arguments (`--auth strict` by default) and the owner-token lookup; plain node, tested by `tests/api/test_gui_auth.py` |
| `preload.js` | exposes `window.ppmaShell` = `{ platform, setupToken() }` to the page; nothing else |
| `icons.py` | draws `icon.png` and the tray template PNGs (stdlib only) |

Config: `~/.config/ppma/desktop.json` (`ppma`, `port`, `auth`, `agent`, optional `agent_model`),
written by the installer; `PPMA_BIN`, `PPMA_PORT`, `PPMA_AUTH`, `PPMA_AGENT`, `PPMA_AGENT_MODEL`
override it. The sidecar runs PPMA's default path, so what it learns is kept in
`~/.local/share/ppma` (ADR-0031); it puts `~/.local/bin` and Homebrew's bin first on `PATH` so the
agent's CLI is found from Finder.

Auth (ADR-0030): a new install's sidecar runs `ppma serve --auth strict`; an install configured
before `auth` existed keeps dev auth until you set `"auth": "strict"`. The tray shows the mode. The window is the owner: the shell
hands the page the owner token (`PPMA_OWNER_TOKEN`, else `~/.config/ppma/setup-token`, which PPMA
creates on its first strict start), and the page sends it as the bearer and as
`X-PPMA-Setup-Token`. An app needs its own token, minted by the owner:

```bash
curl -X POST -H "Authorization: Bearer $(cat ~/.config/ppma/setup-token)" -H "Content-Type: application/json" -d '{}' http://127.0.0.1:8765/v0/apps/<app>/token
```

Set `"auth": "dev"` (or `PPMA_AUTH=dev`) to let apps under development post with any token. Sidecar log: `~/Library/Logs/PPMA/ppma.log`
(macOS).

Run it during development, without installing (needs Node):

```bash
npx electron@44.4.5 desktop
```

Install it for real: `PPMA_SOURCE=. sh scripts/install.sh` (see the repo README).


On Windows 11, `scripts/install.ps1` installs the same shell to
`%LOCALAPPDATA%\\Programs\\PPMA` with a Start-menu shortcut and a
`%USERPROFILE%\\.config\\ppma\\desktop.json` config. A later `-Uninstall`
removes the app and Python tool, but keeps user data/settings. Clean-machine
verification is pending (#336).
