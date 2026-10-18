# Git & GitHub — the `code` connector

Makes the user's local Git repos and their GitHub activity one PPMA app, `code` (PPMA#430). It
runs standalone on the App SDK (`ppma_bridge.sdk`), imports only `ppma_contracts` and the SDK, and
PPMA never imports it.

## Use it

```bash
gh auth token | uv run ppma-code --set-token          # once: keep the token in the OS keyring
uv run ppma-code --repo ~/code/proj --repo ~/code/lib # serve, then link it in PPMA
```

`--repo PATH` is repeatable and replaces the saved list (kept in `<data dir>/config.json`, 0600).
With none saved and none given, the connector exits with a clear message.

## Change the repositories later (#663)

- **In PPMA:** *Link your apps* → **Git & GitHub** → *Repositories* lists the watched ones, with
  *Add a folder…* (the desktop app's folder picker; a path field in a browser) and *Remove*. The
  request goes PPMA `/_local/apps/code/folders` → the bridge (which holds the pairing key) → the
  connector's own `/_ppma/folders` routes on its pairing port, behind that key.
- **On the command line:** `ppma-code --add-repo PATH` / `--remove-repo PATH` (repeatable) edit the
  saved list in place, print it and exit (with `--login on` they then refresh the agent).

Either way the folder must be a Git work tree, and the last one cannot be removed (unlink the
connector to stop watching). The running connector picks the change up without a restart: at once
from PPMA, by its next poll from the CLI (it rereads `config.json`), and on start for an edit made
while it was stopped. A repository added after the first report is watched **from now**: its past
reflog lines are not imported (only the first link imports 30 days). One added before the first
report joins that history import. A removed one's cursors are dropped, so adding it back later also
starts from then. Then open PPMA →
*Link your apps* → **Git & GitHub** → Link. Linking imports the last 30 days of each reflog and
every issue or pull request involving the user as one import session; after that it polls every
`--poll` seconds (default 60).

To keep it running, install it with PPMA and turn on starting at login:

```bash
PPMA_CONNECTORS=code sh scripts/install.sh            # its own tool, upgraded with PPMA
gh auth token | ppma-code --set-token
ppma-code --repo ~/code/proj --login on               # save the repos, serve them at every login
ppma-code --login off                                 # stop; no longer start at login
```

`--login on` writes a LaunchAgent (`~/Library/LaunchAgents/com.ppma.connector.code.login.plist`)
that runs the connector on the saved repos and restarts it whenever it stops. It hands on the
shell's proxy variables, and its log is `~/Library/Logs/ppma-code.log`. It refuses when no repo is
saved. `--login refresh` restarts the connector only when the agent is on. An install or update of
PPMA upgrades an installed connector and refreshes it (ADR-0037). The data directory, the token
and the link are never touched. macOS only for now.

Without a token the connector runs local-only (reflogs only); GitHub is `None` and the draft tools
report that a token is missing. `PPMA_CODE_GITHUB_TOKEN` overrides the keyring (tests and a live
check). `--forget-token` deletes the saved token. The token is never written to a file and never
logged.

`--check` prints a counts-only report and exits, creating nothing: repos and reflogs found, whether
a token is set, and — when one is — the GitHub login and how many items involve the user.

Other flags: `--port` (default 8791), `--data-dir` (default `~/.local/share/ppma-suite/code`),
`--no-dialogs` (log notifications and never ask; the default off a Mac).

## What PPMA can and cannot do here

- **Sees, locally:** each configured repo's reflog, all worktrees included (`.git/logs/HEAD`,
  `.git/worktrees/*/logs/HEAD`): commits, branch switches, merges, rebases, pulls. The sha, the
  branch and the reflog's subject line; no diffs, no file names, no authors.
- **Sees, on GitHub:** issues and pull requests that involve the user (`involves:@me`), updated since
  the last poll: opened, updated, merged, closed, reopened, assignees (on every event, and
  `assignees_changed` when they change), review requested, review submitted (with its text),
  checks passed or failed on the head, and new comments others wrote, with their text (the user's
  own comments and reviews are not news): conversation comments and a pull request's line
  comments (`path`, `line`, review), at most 20 per item and poll, each cut to 2000 characters
  (#717). Comments that cannot be read hold the item back for up to five polls, then it goes out
  as `commented` with `unread` and the conversation's count. The user's own open pull requests also get their checks refreshed each poll,
  since CI results do not move `updated_at`.
- **Acts as drafts only** — the three tools:
  - `draft_review_comment` (threshold 0.5) writes into a pending review the connector created
    (GitHub shows it to no one else until the user submits it). If the user already has their own
    pending review on that pull request, it refuses rather than touch it. A line comment is on the
    diff's new side unless `side` is `LEFT`.
  - `discard_draft_review` (threshold 0.7) deletes only a review it created.
  - `pr_status` (effect `none`) reads a pull request's state, head, checks and reviews.
  Which pending reviews are its own is saved state (`Tools.dump`/`load`), since GitHub shows them as
  the user's. Nothing is ever submitted, sent, merged, labelled or closed.
- **Asked commands:** below a tool's threshold the App SDK holds the command and the connector
  asks you in PPMA's question window when the PPMA app is running (ADR-0038: the whole request, *Why?*, what each button does), else a macOS dialog ("PPMA wants to: …", *Allow* / *Don't allow* / *Ask me later*).
  Allow executes it, Don't allow rejects it, *Ask me later* shows it again in ten minutes, and a
  closed window leaves it for the SDK to expire.

## How it is built

| Module | Job |
|---|---|
| `manifest.py` | events, the three tools, thresholds (0.5 draft, 0.7 discard), `personal` labels |
| `reflog.py` | find a repo's worktree logs, read new lines once (inode + offset), classify them |
| `github.py` | the REST calls (search, PR, reviews, checks, comments, pending review) |
| `changes.py` | two views of an item → events (pure) |
| `sensor.py` | `observe(first)` → changes + `adopt`, the connector's own sensing contract |
| `tools.py` | the draft tools and the own-review rule |
| `app.py` | `CodeApp`: register the tools, poll and queue events, show confirmations |
| `pairing.py` | the App SDK pairing, skipping one unreadable stream frame (#550) |
| `repos.py` | the watched repositories as `/_ppma/folders` on the pairing port, and reloading them |
| `credentials.py`, `config.py` | the keyring token, the saved repos, `main.py`'s CLI |

Tests run offline (`connectors/code/tests`): real temp Git repos, a fake GitHub behind an
`httpx.MockTransport`, and a fake PPMA backend for the App SDK runtime.
