# PPMA — Persistent Proactive Management Agent

![The PPMA app's main page](docs/images/ppma-app-main.webp)

An agent that manages open-ended projects persistently and proactively. Built memory-first: it
maintains a project's living state, turns every event into propagation through that state, and acts
proactively through apps. Goal-driven agents are bounded tools it launches, not the system itself.

![PPMA system map](docs/architecture/system-map.svg)

Apps report facts from the north (natively or through `ppma-bridge`); agents consult its memory from
the west; third-party agents take delegated missions to the east; model vendors and storage sit to
the south. Details: [`ARCHITECTURE.md`](ARCHITECTURE.md) §2.

- Start here: [`AGENTS.md`](AGENTS.md) (for agents and humans alike)
- Architecture: [`ARCHITECTURE.md`](ARCHITECTURE.md)
- North contract (apps ⇄ PPMA): [`docs/contract.md`](docs/contract.md)
- Decisions: [`docs/adr/`](docs/adr/README.md)
- Vision: [`docs/vision/`](docs/vision/)

## Install the PPMA app

One step installs **PPMA itself** (the `ppma` package: API, Runtime, Epistemic Core, HyperAgent,
Storage, the same code as `uv run ppma serve`) **and the desktop app** that runs it and shows its GUI.
On **macOS, Linux, or Windows**. While the repo is private this needs your GitHub access,
through `gh auth login` or a git credential/SSH setup:

```bash
gh api repos/Jianyu010/PPMA/contents/scripts/install.sh -H 'Accept: application/vnd.github.raw' | sh
```

On Windows, run this in PowerShell:

```powershell
gh api repos/Jianyu010/PPMA/contents/scripts/install.ps1 -H 'Accept: application/vnd.github.raw' | iex
```

It installs the newest **stable** version, the newest `ppma-v*` tag (released every other Friday,
ADR-0021 Amendment 4); until the first one exists it installs `main` and says so. `PPMA_CHANNEL=main`
installs the **rolling** version (`main` as it is now), `PPMA_REF=<branch or tag>` pins one:

```bash
gh api repos/Jianyu010/PPMA/contents/scripts/install.sh -H 'Accept: application/vnd.github.raw' | PPMA_CHANNEL=main sh
```

From a checkout: `sh scripts/install.sh` on macOS/Linux, or `PPMA_SOURCE=. sh scripts/install.sh` to
install that tree. On Windows run `./scripts/install.ps1` (or set `$env:PPMA_SOURCE='.'` first).
The installers bring their own Python (through `uv`) and need no Node.

Native Windows CLI sandboxing is not yet available (#466). Claude Code, Codex and OpenCode calls
therefore fail closed by default. For trusted local development only, right-click PPMA's tray icon,
choose **Allow unisolated CLI for this session**, and confirm the warning. This restarts PPMA's
backend; the opt-in is cleared when PPMA quits. An unisolated CLI can access local PPMA data and
the owner token, so do not enable it for untrusted tools, prompts or files.

What it does:
1. installs `uv` if it is missing, then PPMA as the `ppma` command (`uv tool install`, into
   `~/.local/bin`; usable from a terminal too);
2. downloads the Electron runtime (pinned version, checksum verified) and installs the desktop app:
   `~/Applications/PPMA.app` on macOS, a menu entry plus `ppma-app` on Linux, or `PPMA.exe` with
   Start menu and desktop shortcuts on Windows;
3. writes `~/.config/ppma/desktop.json` and opens PPMA.

Open PPMA like any other app. It starts its own PPMA in the background on `127.0.0.1:8765` and shows
the feed; closing the window keeps PPMA running, and you quit from the menu bar / tray. The gear in the
bottom-left corner opens *Configure your model*, *Link your apps* and *Import*. The screens and their
backend seams are described in [`docs/specs/ppma-app.md`](docs/specs/ppma-app.md).

**What works today:** the install, the app, and PPMA's core running behind it on the real path:
everything it learns is kept in `~/.local/share/ppma` and survives a restart (ADR-0031). The agent
behind it is Claude Code when the installer found the `claude` CLI, else the fake agent (no model
calls); `"agent"` in `desktop.json` changes it. The backends behind some screens are still being
built (HyperAgent #289, bridge #290/#137), so those screens say *Preview* until their backend
answers.

| Where | What |
|---|---|
| `~/.config/ppma/desktop.json` | `port`, `auth`, `agent`, the path to `ppma`, and `install`: the channel, ref, version and exact commit installed; an upgrade keeps your settings |
| `~/.local/share/ppma/` | PPMA's data: `ppma.sqlite` (ledger and state), `files/` (imports), `sandbox/` |
| `~/.local/share/ppma-backup/` | PPMA's automatic backup: one copy, refreshed about every 5 minutes when something changed |
| `~/Library/Logs/PPMA/ppma.log` (macOS) | the background PPMA's log, if the app says it couldn't start |

Re-run the same command to upgrade, or use the tray's *Update* item: it shows the installed version
and channel (and the commit, for `main`) and re-runs the installer for that channel. To uninstall, pass `--uninstall` (`… | sh -s -- --uninstall`, or
`sh scripts/install.sh --uninstall`). That removes the app and the `ppma` command and keeps
`~/.config/ppma` (your settings) and `~/.local/share/ppma` (your data). A signed `.dmg` and a Windows installer built on release
tags come later (#284). On Windows, run `./scripts/install.ps1 -Uninstall` to remove the app and
`ppma` tool while keeping settings and data.

### Backup and restore

While it runs, PPMA backs itself up into `~/.local/share/ppma-backup/` about every 5 minutes, when
something changed since the last copy (#461, ADR-0035). A new copy is written next to the old one,
checked, and only then takes its place, so a failed or interrupted backup leaves the last good copy
as it was. After an upgrade, the copy the previous version made is kept for 7 days as well.
`ppma serve --backup-dir <dir>` (or `"backup_dir"` in `desktop.json`) puts it elsewhere and
`--backup-dir none` turns it off; `/_local/status` shows the last backup and its result.

```bash
ppma backup /Volumes/USB/ppma-backup     # one copy elsewhere, now (PPMA may be running)
ppma restore ~/.local/share/ppma-backup  # into an empty data directory, with PPMA stopped
```

`ppma restore` takes a backup made by the same or an older PPMA and refuses one made by a newer
one; it checks the copy before it writes anything. A backup holds your data unencrypted, as PPMA
does: keep it where you would keep the data itself. Copying `~/.local/share/ppma` by hand is a
valid backup only while PPMA is stopped (a live database file can be caught mid-write).

### One-command Git & GitHub setup on Windows

From a PPMA checkout in PowerShell, run:

```powershell
.\scripts\setup-github.ps1
```

This installs or updates PPMA and its Git & GitHub connector, reuses an existing `gh` login (or
opens GitHub's one-time browser sign-in), stores the credential in Windows Credential Manager,
watches the current checkout, starts the connector, and links it to PPMA. It verifies the final
command-stream status. If Task Scheduler refuses per-user startup registration, setup falls back
to the current user's Run key; neither route requires administrator privileges. To watch a
different repository, pass `-Repository 'E:\code\project'`. Credentials are sent directly from
`gh` to the connector and never written to a plaintext file or printed by the script.

## Native Windows: Claude Code or Codex CLI (developer mode)

After installing `uv` and signing into the native Windows `claude` or `codex` CLI,
run from this checkout in PowerShell:

```powershell
.\scripts\serve-windows-cli.ps1 -Provider claude-code -AllowUnsandboxedCli
# or
.\scripts\serve-windows-cli.ps1 -Provider codex -AllowUnsandboxedCli
```

Then use `http://127.0.0.1:8765/app/` → *Configure your model* → choose
Claude Code or Codex → **Save** → **Test connection**. The model can be
switched while PPMA is running. **Security:** Windows native CLI process
isolation is not implemented yet, so the script deliberately requires an
explicit unsandboxed opt-in. Use it only for trusted local development;
normal CLI execution remains fail-closed. Details and Windows host
validation: [HyperAgent runtime settings](docs/specs/hyperagent-runtime-settings.md)
and [#466](https://github.com/Jianyu010/PPMA/issues/466).

## Run the fake backend

```bash
uv run ppma serve --profile fake            # 127.0.0.1:8765, in-memory + fake adapters
```

This serves the north contract v0 (docs/contract.md §8) on deterministic fake models and
in-memory storage — the mock backend app repos develop against. It also serves PPMA's own GUI at
<http://127.0.0.1:8765/app/>; add `?sample=1` for sample cards and tiles while designing. The conformance suite runs against
any running backend: `PPMA_BASE_URL=http://127.0.0.1:8765 uv run pytest --pyargs ppma_conformance.suite`.

To work on the desktop shell without installing it, run PPMA as above and start the shell from the
repo: `npx electron@44.4.5 desktop` (needs Node; see [`desktop/README.md`](desktop/README.md)).

Status: see `AGENTS.md` §2 and, for changes since the last night, `docs/status/`.
