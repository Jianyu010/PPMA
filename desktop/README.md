# PPMA desktop shell

A thin Electron window around the GUI PPMA serves at `/app/` (ADR-0027). The GUI itself lives in
`src/ppma/api/gui_assets/`; this folder only starts PPMA, shows the window and owns the tray.

| File | Role |
|---|---|
| `main.js` | attach to PPMA or start it as a sidecar; startup screen, with the window loading behind it until the page's first paint settles (#1146); window; hide on close; tray (Open, version and channel, Update, Open at login, Quit) |
| `sidecar.js` | the sidecar's `ppma serve` arguments (`--auth strict` by default), the owner-token lookup, and the program holding a busy port, named in the startup error (`lsof`/`ps`, or `netstat`/`tasklist` on Windows; #1600); plain node, tested by `tests/api/test_gui_auth.py` and `tests/api/test_desktop_quit.py` |
| `logfile.js` | the sidecar's log, rotated at 5 MB with 5 files kept; plain node, tested by `tests/api/test_desktop_logfile.py` |
| `update.js` | what is installed (`desktop.json` `install`) and the installer's environment for an update within its channel; plain node, tested by `tests/api/test_install_channels.py` |
| `install.sh` | copied here by the installer, so the tray's *Update* re-runs it for the same channel (ADR-0021 Amendment 4 point 6); once it has fetched the new version it hands over to that version's own installer (#659) |
| `backup.js` | moving the automatic backup (#464): the `ppma-backup` folder in the picked one, the checks, the `desktop.json` write, the same-disk test; plain node, tested by `tests/api/test_backup_page.py` |
| `notices.js` | connectors' notifications and questions (ADR-0038, #614, #621): a loopback service on a random port with a bearer token, both in `~/.local/share/ppma-desktop/notices.json` (0600) while the app runs; plain node, tested by `tests/api/test_desktop_notices.py` |
| `inbox.js` | PPMA's inbox as notifications (ADR-0038 point 4, #629): reads `/_local/feed` as the owner every 5 s, announces each new open question or delivered notice once, and PPMA's reply to the owner's own request while the window is not focused (#919) (the ids seen, per space, in `~/.local/share/ppma-desktop/inbox-seen.json`, 0600), a click opens the window at the item; never answers a question. A window the person closes on purpose — its ×, the Escape key or the OS close button — dismisses the question at once (`POST /_local/feed/{id}/dismiss` as the owner): PPMA never asks it again, and its window never opens again for that id, whether or not the feed could be told (#1043). A question window nobody touches closes itself after 3 min (`PPMA_ASK_IDLE_MS`): not a dismissal and not *Ask me later* — the question stays pending in the feed and its window never opens again — and every window closes at its question's `expires_at` (the item carries it), even while the feed cannot be read (#1043). Plain node, tested by `tests/api/test_desktop_inbox.py` |
| `attention.js` | The page's owner cards as notifications (#919): reads the same `/_local` sources as `blocks.js` every 15 s and shows one banner when *PPMA set some things aside* (an engine not cleared: PPMA stopped reading those events) or *Read missed app events / these imports again?* first appears, or its count at least doubles and grows by 10; the counts announced are kept in `~/.local/share/ppma-desktop/attention-seen.json` (0600). A click opens PPMA at the card. Plain node, tested by `tests/api/test_desktop_attention.py` |
| `notifycheck.js` | can PPMA's notifications reach you? (#908): the OS can hide them while Electron still reports them shown (#891), so the owner confirms a test notification; the answer (`ok`, `off`, or `unknown` until given) is kept in `~/.local/share/ppma-desktop/notify-check.json` (0600), and Settings › Notifications, a home card and the tray offer the check until it is yes. Plain node, tested by `tests/api/test_desktop_notifycheck.py` |
| `askpage.js` | the question window's page: the kind as the title, the whole matter, *Why?* (the decision's `explain`, read by the shell as the owner), one button per choice with what it does, *Ask me later*, and a close mark (×, top right; the Escape key does the same) that dismisses the question at once — PPMA will not ask it again (#1043); typed-but-unsent text is reported so an unattended window is not closed for idle (#1043); tested by the same file |
| `askpreload.js` | exposes `window.ppmaAsk` = `{ choose(i), text(v), later(), dismiss(), why(), activity() }` to a question window; nothing else |
| `preload.js` | exposes `window.ppmaShell` = `{ platform, setupToken(), setLanguage(code), backupDisk(location), moveBackup(), pickFolder(), onOpenItem(callback), notifyCheck(), notifyTest(), notifyAnswer(seen), openNotifySettings(), onOpenNotifyCheck(callback) }` to the page (`onOpenItem`: the feed item whose notification was clicked, #629; the `notify*` calls: the notification check, #908); nothing else |
| `i18n.js`, `i18n-zh.js` | the shell's language (#1042): the one picked in the GUI's Settings → Language, which the page reports at boot (`setLanguage`), kept in `~/.local/share/ppma-desktop/language.json` (0600) so the tray speaks it before a window opens; no pick follows the system. Every string the shell writes itself goes through `t()`, keyed by its English text as in the GUI; `i18n-zh.js` is the Chinese. Plain node, tested by `tests/api/test_desktop_i18n.py` |
| `icons.py` | draws `icon.png`, `icon.ico` (Windows) and the tray template PNGs (stdlib only) |

Config: `~/.config/ppma/desktop.json` (a file that is not a JSON object reads as no settings) (`ppma`, `port`, `auth`, `agent`, optional `agent_model`,
`agent_trust`, `agent_clear` and `backup_dir`), written by the installer; `PPMA_BIN`, `PPMA_PORT`,
`PPMA_AUTH`, `PPMA_AGENT`, `PPMA_AGENT_MODEL`, `PPMA_AGENT_TRUST`, `PPMA_AGENT_CLEAR`,
`PPMA_BACKUP_DIR` override it; `PPMA_ASK_IDLE_MS` (ms) sets how long an untouched question
window stays open before it closes itself (#1043). `backup_dir` is where PPMA's automatic backup goes (default
`~/.local/share/ppma-backup`; `"none"` turns it off; #461). That default is on the disk that
holds PPMA's data, so it does not survive that disk: gear → *Backup and export* → *Move to
another disk…* opens a folder picker, puts the backup in a `ppma-backup` folder inside the chosen
one, writes `backup_dir` and restarts the sidecar (#464). The old copy is left where it was. The
move is offered only for the sidecar this shell started and while `PPMA_BACKUP_DIR` is unset.
`agent_trust`/`agent_clear` say what the engine may see of your data (ADR-0033): a cloud agent
such as `claude-code` sees only `general` information until you list the labels it may see, e.g.
`"agent_clear": ["health", "personal"]`. The sidecar runs PPMA's default path, so what it learns is kept in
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

Set `"auth": "dev"` (or `PPMA_AUTH=dev`) to let apps under development post with any token.

Sidecar log: `ppma.log` in Electron's logs directory (`~/Library/Logs/PPMA/ppma.log` on macOS,
`%APPDATA%\PPMA\logs` on Windows, `~/.config/PPMA/logs` on Linux). It is capped at 5 files of
5 MB (#456): the shell pipes the sidecar's output through `logfile.js`, which moves `ppma.log` to
`ppma.log.1` before a write would take it past 5 MB, shifts older files up to `ppma.log.4` and
deletes the oldest. It can hold personal data from errors, so it stays bounded.

In **Configure model → Dispatch agents**, checking in a CLI enables selection but does not
authorize sensitive data. Expand **Data permissions** to review and save the labels that its
provider may receive. These CLI permissions persist independently of the main model. A missing
label can exclude an otherwise available engine; the Commander receives that reason.
For a custom gateway, also set **Mission model (optional)** to a model ID the gateway allows
(for example `GLM-5.3`). Leaving it empty restores the normal per-task model selection, including
Claude tier aliases. API dispatch agents keep the permissions and model of their existing slot.

Run it during development, without installing (needs Node):

```bash
npx electron@44.4.5 desktop
```

Install it for real: `PPMA_SOURCE=. sh scripts/install.sh` on macOS/Linux, or
`$env:PPMA_SOURCE='.'; ./scripts/install.ps1` on Windows (see the repo README). Windows installs
the Electron runtime as `%LOCALAPPDATA%\Programs\PPMA\PPMA.exe` and creates Start menu and desktop
shortcuts. The bundled GUI is still PPMA's `/app/`; Electron owns the native window and starts the
backend sidecar.


### Approved code missions in the desktop

The desktop reads `mission_repos` (an object of GitHub `owner/repo` names to absolute local Git
worktree paths) and `mission_code` (a boolean) from `~/.config/ppma/desktop.json`. For example,
merge these fields into the existing file, keeping its other settings:

```json
{
  "mission_repos": {"owner/repository": "C:\\projects\\repository"},
  "mission_code": true
}
```

Quit PPMA from its tray and reopen it after editing. This approves execution only in the named
repositories; it does not switch on the experimental managed Missions stack. With no fields,
no repository is approved and code execution stays off. `PPMA_MISSION_REPOS` and
`PPMA_MISSION_CODE` override the saved fields independently, including `off` and `{}`. Windows
environment names match without case sensitivity; other platforms keep their native case rules.
Invalid saved field types or nonabsolute paths produce a startup error; the backend validates that each
approved path is a Git worktree. An already-running backend must be restarted separately: attaching
the desktop does not reconfigure it.

On native Windows, choose **Allow unisolated CLI for this session** from the tray when using a
trusted CLI. The item is available only for a backend this shell started: after attaching to one
started elsewhere it reads **CLI isolation (quit the attached PPMA first)** and stays disabled,
because stopping that server and reopening PPMA from the app is the only supported way to change
the isolation of a process the shell does not own. The permission lasts only until PPMA quits; the
saved mission settings never disable the isolation check. Commands then run with your Windows user
permissions, not in a Claude sandbox.
Check the CLI in **Configure model → Dispatch agents**, choose its allowed data labels, and set a
custom gateway's Mission model to an ID that actually works. A CLI login check or a custom-model
context-window warning does not prove inference works: run a bounded `claude -p` probe with that
model, then a disposable mission. Do not replace model names at random after a provider rejection.

A successful mission returns a report and patch for Core review. Publishing remains a separate,
owner-confirmed `POST /_local/deliveries` step: `PPMA_GITHUB_TOKEN` must be available to the backend
process (never put it in desktop.json). A `gh` login alone does not configure that environment
variable. The target creates a draft PR; neither these desktop fields nor checking in an agent
publish automatically. See `docs/contract.md` for the delivery request and artifact rules.
