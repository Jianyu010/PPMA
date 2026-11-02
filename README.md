# Linkie

**Linkie is the new product name for PPMA**, the Persistent Proactive Management Agent.
The rename starts on 2026-11-02. Existing `ppma` packages, commands, configuration,
data paths and app contracts remain compatible during the transition.

**Start the transition here: [Linkie refactor roadmap](docs/linkie-roadmap.md).**
It records the current baseline, intended package structure, migration phases, open decisions
and the evidence required to complete each phase. The [documentation index](docs/README.md)
separates the running architecture from the preserved Linkie design.

The repository URL, installer names and older product screenshots still use PPMA.
The refactor is being prepared on `codex/linkie-transition`; it is not yet implemented.

![The PPMA app's main page](docs/images/ppma-app-main.webp)

An agent that manages open-ended projects persistently and proactively. Built memory-first: it
maintains a project's living state, turns every event into propagation through that state, and acts
proactively through apps. Goal-driven agents are bounded tools it launches, not the system itself.

![PPMA system map](docs/architecture/system-map.svg)

Apps report facts from the north (natively or through `ppma-bridge`); agents consult its memory from
the west; third-party agents take delegated missions to the east; model vendors and storage sit to
the south. The second panel follows one trigger into a running mission: the Core commits the routes
it subscribes by; the runtime applies them where they belong, a subscribed event is copied
rather than diverted, and the committed `MissionTask` — not a Missions-side copy — stays the task
record. Details: [`ARCHITECTURE.md`](ARCHITECTURE.md) §2.

- Start here: [`AGENTS.md`](AGENTS.md) (for agents and humans alike)
- Architecture: [`ARCHITECTURE.md`](ARCHITECTURE.md)
- North contract (apps ⇄ PPMA): [`docs/contract.md`](docs/contract.md)
- Decisions: [`docs/adr/`](docs/adr/README.md)
- Development board: [`docs/dashboard.md`](docs/dashboard.md)
- Vision: [`docs/vision/`](docs/vision/)

## Apps

PPMA learns from the apps you already use instead of asking you to move into new ones
([#137](https://github.com/Jianyu010/PPMA/issues/137)). Seven are connected today; more are tracked
as issues, not promised.

Already connected — each connector's own README or directory says exactly what it reads and what it
may change:

| App (`app_id`) | PPMA receives | PPMA may change | Runs as |
|---|---|---|---|
| Gmail (`gmail`) | mail and threads — read-only | — | a connector inside `ppma-bridge` |
| Google Calendar (`gcal`) | events and their changes | calendar blocks, then verifies the write | a connector inside `ppma-bridge` |
| Outlook Calendar & To Do (`outlook`) | events and open or completed to-dos | blocks and reminders | `ppma-outlook`, its own tool |
| Calendar & Reminders, macOS (`eventkit`) | events, reminders, free time | blocks and reminders | `ppma-eventkit`, its own tool (macOS only) |
| Git & GitHub (`code`) | local repository history and GitHub activity | draft review comments — only the author sees them | `ppma-code`, its own tool |
| Obsidian (`obsidian`) | note changes in the vaults you name | read-only by default; opt-in note creation and updates | `ppma-obsidian`, its own tool |
| Feishu / Lark (`feishu`) | text messages in the chats the app was added to | one plain-text message per approval, never as you | `ppma-feishu`, its own tool |

Planned, each with the issue that carries its scope:

| App | Scope | Issue |
|---|---|---|
| Slack | channels, threads and mentions — read-only | [#997](https://github.com/Jianyu010/PPMA/issues/997) |
| WeChat | personal chats — read-only, feasibility first | [#996](https://github.com/Jianyu010/PPMA/issues/996) |
| QQ Mail | the inbox — read-only | [#994](https://github.com/Jianyu010/PPMA/issues/994) |
| NetEase 163 Mail | the inbox — read-only | [#993](https://github.com/Jianyu010/PPMA/issues/993) |
| Anki | review outcomes in, confirmed card writes out | [#1002](https://github.com/Jianyu010/PPMA/issues/1002) |
| Zotero | references and reading state — read-only in v1 | [#1004](https://github.com/Jianyu010/PPMA/issues/1004) |

The epic names other examples — Strava, Apple Health, Notion — with no scoped issue yet. Every app
reports through the north contract ([`docs/contract.md`](docs/contract.md)), so connecting one is a
connector, never a change to PPMA's core.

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

It installs the newest **release**, the newest `ppma-vX.Y.Z` tag: every green full night tags its
commit and publishes that release as a prerelease (ADR-0021 Amendments 14 and 18), so this is the
newest build the nightly proved. Until a tag exists it installs `main` and says so. That is
`PPMA_CHANNEL=nightly`, the default (Amendment 19); `PPMA_CHANNEL=stable` installs the newest
**stable** version, the newest `ppma-vX.Y.0` tag (every other Friday, Amendment 4) — GitHub's
*Latest*. Both are tagged releases, so both download their own signed connectors. `PPMA_CHANNEL=main`
installs the **rolling** version (`main` as it is now), and `PPMA_REF=<branch or tag>` pins one:

```bash
gh api repos/Jianyu010/PPMA/contents/scripts/install.sh -H 'Accept: application/vnd.github.raw' | PPMA_CHANNEL=main sh
```

From a checkout: `sh scripts/install.sh` on macOS/Linux, or
`PPMA_SOURCE=. sh scripts/install.sh` to install that tree. On Windows run
`./scripts/install.ps1` (or set `$env:PPMA_SOURCE='.'` first to install that tree).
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
bottom-left corner opens *Configure your model*, *Configure app* and *Import*. The screens and their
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

### Activate a withheld publication

A delivery target may publish something without activating it: PPMA opens pull requests as drafts,
and a repository that runs no CI on drafts would leave one sitting indefinitely (ADR-0053). Such
a publication is recorded as waiting for you — the Feed shows it as a card with an **Activate**
button — and, with PPMA running, a terminal can do the same:

```bash
ppma deliveries                          # what was delivered, and which publication waits for you
ppma promote 01K8Z3Q4R5S6T7V8W9X0Y1Z2A4  # activate exactly that delivery
```

Both use the owner token the server was started with (`PPMA_OWNER_TOKEN`, else
`~/.config/ppma/setup-token`) and go through the running server's owner route, never to the data
directory behind its back; the token is never a command-line argument. `--json` prints the
records for a script, `--server` points them at another port or at a server behind a tunnel, and
`ppma promote` exits non-zero with the target's own reason when it refuses. Because the token is
the whole install, a plain `http://` server is accepted only on this machine's loopback
(`localhost`, `127.0.0.0/8`, `::1`); any other host needs `https://`.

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
