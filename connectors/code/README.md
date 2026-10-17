# Git & GitHub — the `code` connector

Makes the user's local Git repos and their GitHub activity one PPMA app, `code` (PPMA#430).
It imports only `ppma_contracts`; PPMA never imports it.

**Status:** the sensing and the tools are built and tested offline, and the sensing was checked
read-only against the owner's real repo and account. It is not runnable as an app yet: pairing,
the outbox and the command loop come from the App SDK (#409), and this connector is wired onto it
when that lands (then also loaded by the bridge host, #423).

## What PPMA can and cannot do here

- **Sees, locally:** each configured repo's reflog, all worktrees included (`.git/logs/HEAD`,
  `.git/worktrees/*/logs/HEAD`): commits, branch switches, merges, rebases, pulls. The sha, the
  branch and the reflog's subject line; no diffs, no file names, no authors.
- **Sees, on GitHub:** issues and pull requests that involve the user (`involves:@me`), updated since
  the last poll: opened, updated, merged, closed, reopened, review requested, review submitted,
  checks passed or failed on the head, new comments (a count, not the text). The user's own open
  pull requests also get their checks refreshed each poll, since CI results do not move
  `updated_at`.
- **Acts as drafts only:** `draft_review_comment` writes into a pending review the connector
  created (GitHub shows it to no one else until the user submits it). If the user already has
  their own pending review on that pull request, it refuses rather than touch it.
  `discard_draft_review` deletes only a review it created. Which pending reviews are its own is
  saved state (`Tools.dump`/`load`), since GitHub shows them as the user's. A line comment is on
  the diff's new side unless `side` is `LEFT`. `pr_status` reads. Nothing is ever
  submitted, sent, merged, labelled or closed.
- **History on link:** the last 30 days of each reflog (200 lines per worktree at most), every open
  item involving the user (however old), and items closed in the last 7 days (each search capped
  at 500, newest first). Each reflog line names the branch it happened on, and a GitHub event is
  dated by GitHub's `updated_at`. Closed items leave the saved state after 7 days.
- **Token:** read from `GITHUB_TOKEN` or `gh auth token` in this process; it never reaches PPMA
  (#137). The bridge vault (#423) takes it over.

## Modules

| Module | Job |
|---|---|
| `manifest.py` | events, the three tools, thresholds (0.5 draft, 0.7 discard), `personal` labels |
| `reflog.py` | find a repo's worktree logs, read new lines once (inode + offset), classify them |
| `github.py` | the REST calls (search, PR, reviews, checks, pending review) |
| `changes.py` | two views of an item → events (pure) |
| `sensor.py` | `observe(first)` → changes + `adopt`, the shape the runtime saves with its outbox |
| `tools.py` | the draft tools and the own-review rule |
