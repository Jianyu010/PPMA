# ADR-0027: An Electron desktop shell around a GUI that PPMA serves

- Status: Accepted (2026-10-17, owner, #285)
- Date: 2026-10-16

## Context

PPMA has to be a real app (#283): installed in one step, opened with a click, never a terminal. #285
asked which desktop shell: Electron, Tauri, pywebview or a PWA. What PPMA needs from a shell: keep
running when the window closes, quit explicitly from a tray / menu bar, start at login, later raise
native notifications, and install without a developer toolchain.

The GUI must also reach PPMA's loopback-only setup routes (`/_local/*`, PR #325), which accept only
same-origin browser requests carrying a per-install setup token.

Options considered:
- **Electron**: mature tray, login items, notifications, auto-update; Node/pnpm already used in the
  suite. Large download (~100 MB); Python runs as a sidecar.
- **Tauri**: small, good tray; needs a Rust toolchain to build; Python is still a sidecar.
- **pywebview**: one language, but weaker tray/notification/updater story and more per-OS glue.
- **PWA**: no native build, but can't keep PPMA running, start at login or own a tray.

## Decision

1. **The GUI is plain web files served by PPMA itself** at `/app/` (`src/ppma/api/gui_assets/`,
   mounted by `ppma.api.gui`). No build step. It talks to PPMA over HTTP only, through one client
   module (`js/client.js`); its seams are specified in `docs/specs/ppma-app.md`.
2. **The desktop shell is Electron** (`desktop/`), kept thin: start PPMA as a sidecar or attach to
   one already listening, open `/app/` in a window, hide on close, quit from the tray, offer "Open at
   login", and pass the setup token to the page over IPC (contextIsolation + sandbox; no Node in the
   page). The shell never renders UI of its own beyond the tray and an error dialog.
3. **Install without Node.** `scripts/install.sh` downloads the official Electron runtime (pinned
   version, SHA-256 checked) and places `desktop/` in it as the app (Electron's manual
   distribution). Signed `.dmg` / Windows installers built in CI come later (#284 step 2) and wrap
   the same files.
4. Suite apps may use the same shell technology, but each app is its own install (ADR-0012).

## Consequences

- Any other shell (Tauri, a browser tab during development) works by opening `/app/`; switching
  shells replaces `desktop/` only.
- PPMA's wheel carries the GUI, so the backend and the GUI it serves are always the same version.
- Download size is Electron's (~100 MB per platform), cached by the installer across upgrades.
- The ad-hoc signed macOS app runs on the machine that installed it; distributing a downloadable
  `.dmg` needs Apple notarization (open in #284: who holds the keys).
- The page trusts only its own origin (CSP `connect-src 'self'`); the shell enforces it for
  navigation and hands the setup token only to that origin.
