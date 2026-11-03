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

- **In PPMA:** *Configure app* → **Git & GitHub** → *Repositories* lists the watched ones, with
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
*Configure app* → **Git & GitHub** → Link. Linking imports the last 30 days of each reflog and
every issue or pull request involving the user as one import session; after that it polls every
`--poll` seconds (default 60).

To keep it running, install it with PPMA and turn on starting at login:

```bash
PPMA_CONNECTORS=code sh scripts/install.sh            # its own tool, upgraded with PPMA
gh auth token | ppma-code --set-token
ppma-code --repo ~/code/proj --login on               # save the repos, serve them at every login
ppma-code --login off                                 # stop; no longer start at login
```

On macOS, `--login on` writes a LaunchAgent (`~/Library/LaunchAgents/com.ppma.connector.code.login.plist`)
that runs the connector on the saved repos and restarts it whenever it stops. It hands on the
shell's proxy variables, and its log is `~/Library/Logs/ppma-code.log`. On Windows, `--login on`
registers a per-user Task Scheduler task, starts it immediately, and retries up to three times if
the connector exits. On both platforms it refuses when no repository is saved. `--login off`
stops and removes the login item; `--login refresh` restarts the connector only when it is already
enabled. An install or update of PPMA upgrades an installed connector and refreshes it (ADR-0037).
The data directory, token and link are never touched.

### Windows

From a PPMA checkout in PowerShell, install PPMA and the standalone connector with:

```powershell
$env:PPMA_SOURCE = (Get-Location).Path
$env:PPMA_CONNECTORS = 'code'
.\scripts\install.ps1
```

After installation, make the `uv` tool directory available in `PATH` if the installer reported
that it is missing, then save a GitHub CLI token in Windows Credential Manager and start watching
one or more native Git work trees:

```powershell
gh auth token | ppma-code.exe --set-token
ppma-code.exe --repo 'E:\code\project' --login on
```

The second command saves the repository and starts the connector now and at the next user login.
Open PPMA → *Configure app* → **Git & GitHub** → Link. To add another repository later, use
*Repositories* on the linked app, or `ppma-code.exe --add-repo 'E:\code\another-project'`.
`ppma-code.exe --login off` stops the connector and removes its login task; it keeps the saved
token, repositories, connector data and link. Re-running `scripts/install.ps1` upgrades the
connector when installed; `PPMA_CONNECTORS=code` also installs it on a fresh setup.

Without a token the connector runs local-only (reflogs only); GitHub is `None` and the tools
report that a token is missing. `PPMA_CODE_GITHUB_TOKEN` overrides the keyring (tests and a live
check). `--forget-token` deletes the saved token. The token is never written to a file and never
logged.

**PPMA's own GitHub account (optional, #126).** `gh auth token | ppma-code --set-acting-token`
(run while logged in as that account) keeps a second token in the keyring (account
`github-acting`; `PPMA_CODE_ACTING_TOKEN` overrides it, `--forget-acting-token` deletes it). When
its login differs from the user's, PPMA claims issues by assigning that account and the manifest
says `acts_as: own_account`; otherwise (none set, the same login, or GitHub unreachable at start)
it is `acts_as: user` and claims are a marked comment and a label made with the user's token.
Restart the connector after setting it.

`--check` prints a counts-only report and exits, creating nothing: repos and reflogs found, whether
a token is set, and — when one is — the GitHub login, how many items involve the user, and how
PPMA appears there (`acts_as`, and `ppma_account` with an acting token).

Other flags: `--port` (default 8791), `--data-dir` (default `~/.local/share/ppma-suite/code`),
`--no-dialogs` (log notifications and never ask). Questions open in the PPMA desktop app on any
OS; without it, a Mac shows its own dialog and other systems ask nobody (#1607).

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
- **Reports a round of activity once (#1147):** after the history import, each item's changes (a
  GitHub issue or pull request, a local worktree) are held until it has been quiet for 15
  minutes, or for an hour at most, and go out as one event: an older update, check result,
  review by the same reviewer or branch switch is dropped as superseded, new comments become one
  `commented`, and the rest ride in the report's `also` list under the most telling change's
  type — at most 20 of them, the newest kept, with `also_omitted` counting the older ones left
  out and `also_omitted_types` naming their types (#1160, #1234); a change that is itself a
  settled report adds the omissions it already recorded. An item opened, merged, closed or
  reopened, an assignment and a review request go out at once with whatever the item held.
  `python -m ppma_code.replay EVENTS.json` replays a day of ledger events through this and
  prints what PPMA would have heard.
- **Browses source files on request (#1536):** `code.list_repository_files` lists one directory
  (root by default) on GitHub; `code.read_repository_file` reads 1-based UTF-8 line/column windows.
  Both use the linked GitHub token, including private repositories the user can access; they are
  read-only (`effect: none`), do not search local disk or execute code, and accept an optional
  branch, tag or commit ref. Directory pages are capped at 100 entries with `next_offset`; a
  directory at GitHub's 1000-entry cap reports `incomplete`. Files are limited to 1 MiB total
  and 200 lines / 16000 characters returned per call. Continue with the pair `next_line` and
  `next_column` for more text, including long minified lines; empty files report zero lines.
  binary/non-UTF-8 and oversize files fail clearly, as do missing files and GitHub authorization
  failures. The connector does **not** clone into a dispatched agent's workspace; that remains
  a separate environment capability.
- **Searches public repositories on request:** `code.search_repositories` accepts a GitHub search
  query, optional minimum stars, and a sort order, and returns at most 30 repository candidates
  with metadata. Existing PPMA plans can call it on a cadence; the connector does not schedule
  scans by itself or judge technical merit or novelty. This is GitHub repository search, not
  general web search.
- **Reports who holds each piece of work** (ADR-0039): after every poll, an `app.holder` event
  for each open issue or pull request it watches (those involving the user), `none` included,
  whenever its holder changes; one with `closed: true` when a reported item closes or merges.
  The work is `code://github/<owner>/<repo>/issues/<n>` (`…/pulls/<n>` for a pull request).
  First match wins:

  | GitHub | `app.holder` |
  |---|---|
  | assigned to the user | `user`, `hard` |
  | assigned to someone else | `other`, `hard`, `who` |
  | PPMA's own account assigned (an issue or a pull request) | `ppma`, `hard`; `causation_id` = the claim command when its claim assigned it |
  | a pull request with no assignee | its author: `user`, `ppma`, or `other` with `who` |
  | an open pull request that closes an unassigned issue (read when the issue moves, and every 5 minutes) | its author, as above |
  | PPMA's own claim with the user's token | `user`, `hard`, `causation_id` = the claim command |
  | `status/claimed` | `user`, `hard` |
  | a local branch or worktree named for the issue (`fix/734-x`, `734-x`, `issue-734`) moved in the reflog, or a comment of the user, in the last 24 h | `user`, `soft`, `until` 24 h after it |
  | none of these | `none` |

  Label `agent/ok` sets `offered: true`. A hold PPMA's claim did not make (the user, or someone
  else, assigned) carries no `causation_id`, so PPMA never mistakes it for its own. The user's
  comments (not PPMA's claim comments) are seen from the second poll on (history reads no
  comments), and a branch counts
  for the repository its `origin` (else any GitHub remote, else its folder name) names.
- **Claims an issue, or gives it back** — its only writes others see (ADR-0039 point 6):
  - Both take the issue as `{"work": "code://github/<owner>/<repo>/issues/<n>"}`, the URI of
    its `app.holder` (as the Core sends it, contract §5), or as `repo` and `number`.
  - `claim_issue` (`holding: claim`, threshold 0.8, so a less confident claim is asked) refuses
    a closed issue, a pull request, one assigned to anyone or already labelled `status/claimed`.
    With the user's token it comments "PPMA is working on this issue." with a hidden marker
    (`<!-- ppma-claim command=<id> -->`) and adds `status/claimed`; with PPMA's own account it
    assigns that account (already assigned: that is the claim); a failure while it writes or reads
    back undoes the whole claim and fails. Then it reads the issue
    again (assignees, and the newest five pages of events and comments): the earliest claim wins
    (another marker comment, an assignment, or a `status/claimed` label someone else added, or
    added before PPMA's comment; a tie goes against PPMA). A lost claim is undone (its comment deleted, its
    assignment removed; a winner's label stays) and the command is rejected, naming who was first.
    Claiming an issue PPMA holds is a no-op.
  - `release_claim` (`holding: release`, threshold 0.5) removes only PPMA's claim: its marker
    comment and the label (kept when someone is assigned, whose claim it may be), or its
    account's assignment. Which claims are PPMA's is saved state (`Tools.dump`/`load`), since
    GitHub shows them as the user's.
- **Review tools** — PR status and private review drafts:
  - `draft_review_comment` (threshold 0.5) writes into a pending review the connector created
    (GitHub shows it to no one else until the user submits it). If the user already has their own
    pending review on that pull request, it refuses rather than touch it. A line comment is on the
    diff's new side unless `side` is `LEFT`.
  - `discard_draft_review` (threshold 0.7) deletes only a review it created.
  - `pr_status` (effect `none`) reads a pull request's state, head, checks and reviews. Optional
    `required_checks` names the gates to verify. `gate` includes current-SHA check runs and commit
    statuses (including `merge-gate` when requested); missing/skipped/unknown evidence, a draft,
    incomplete reads and a changed head cannot pass. No required list means no gate-pass claim.
  - `ready_for_review` always asks for confirmation. It takes `repo`, `number`, `expected_head`,
    promotes that open draft and reads the result back; it never merges. Read `pr_status` again
    after promotion or any new push. A concurrent head change is reported, not hidden.
  Which pending reviews are its own is saved state (`Tools.dump`/`load`), since GitHub shows them as
  the user's. Apart from claims and confirmed ready-for-review transitions, nothing is submitted,
  sent, merged, labelled, assigned, commented or closed.
- **Issue operations** — creating and reading issues:
  - `open_issue` (`effect: external`, threshold 0.85, irreversible): creates a new issue on GitHub
    with the linked user's token. Requires `repo` (`owner/name`), `title`, and `body`, with
    optional `labels`. Returns the created issue's `number`, its `work` URI
    (`code://github/<owner>/<repo>/issues/<n>`), and `url`. Below threshold 0.85 it is held for
    owner clearance like the connector's other external writes.
  - `issue_status` (effect `none`) reads an issue's title, description, state,
    labels and assignees by its work URI or repo and number. The sensor reports an item's title and
    comments, never its description, so this is how a delegation learns what an issue asks for
    before a mission is dispatched on it. The description is cut at 8000 characters and marked
    `truncated`; a pull request's number is refused (`pr_status` is its tool), and nothing is
    written.
- **Repository directory/file reads** — `list_repository_files` and `read_repository_file`
  are read-only and use the user's token, not a public-only search. No GitHub write happens for a
  browse request. Paths are repo-relative and reject traversal or URL control characters;
  responses contain only bounded metadata or source text and a blob SHA, never tokens.
- **Public repository search** — `search_repositories` is read-only. It accepts `query` (up to 200
  characters), optional `min_stars`, `sort` (`stars` or `updated`) and `limit` (1–30). GitHub API
  failures fail the command; they are not reported as zero matches.
- **Asked commands:** below a tool's threshold the App SDK holds the command and the connector
  asks you in PPMA's question window when the PPMA app is running (ADR-0038: the whole request, *Why?*, what each button does), else a macOS dialog ("PPMA wants to: …", *Allow* / *Don't allow* / *Ask me later*).
  Allow executes it, Don't allow rejects it, *Ask me later* shows it again in ten minutes, and a
  closed window leaves it for the SDK to expire.

## How it is built

| Module | Job |
|---|---|
| `manifest.py` | events, the tools, thresholds (0.5 draft, 0.7 discard, 0.8 claim, 0.85 open issue / ready for review), `acts_as`, `personal` labels |
| `reflog.py` | find a repo's worktree logs, read new lines once (inode + offset), classify them |
| `github.py` | the REST calls (search, PR, reviews, checks, comments, pending review) |
| `changes.py` | two views of an item → events (pure) |
| `holders.py` | an item's view → its `app.holder` payload, reported on change (pure) |
| `claiming.py` | claim and release an issue, and settle the race |
| `sensor.py` | `observe(first)` → changes + `adopt`, the connector's own sensing contract |
| `tools.py` | the tools, the own-review rule and PPMA's own claims |
| `settle.py` | hold each item's changes until it is quiet and fold them into one report (pure) |
| `replay.py` | replay a day of ledger events through settling: events, asks and entries before/after |
| `app.py` | `CodeApp`: register the tools, poll, settle and queue events, show confirmations |
| `repos.py` | the watched repositories as `/_ppma/folders` on the pairing port, and reloading them |
| `credentials.py`, `config.py` | the keyring token, the saved repos, `main.py`'s CLI |

Tests run offline (`connectors/code/tests`): real temp Git repos, a fake GitHub behind an
`httpx.MockTransport`, and a fake PPMA backend for the App SDK runtime.
