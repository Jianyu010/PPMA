# PPMA's own board

PPMA keeps a read-only board of its development activity, built from
[`agent-CI-Infra/dashboard`](https://github.com/agent-CI-Infra/dashboard)'s single-repo template
(#1299). The vendored copy lives in [`dashboard/`](../dashboard/README.md); this page covers why it
is private, what it reads, and how it fits the repository.

## What it shows

- Issues and pull requests, with daily trends, age buckets and a table/board switch;
- Actions runs split into PR, main, merge-queue, daily and release lanes, each read back over the
  30-day calendar from its own trigger;
- test and coverage reports, and E2E records that source workflows publish as artifacts;
- recent releases and the default branch's health.

The collector computes all of this from GitHub's API. It does not run tests, read the source tree
or change anything.

## Morning brief

The overview opens with one card meant to be read once each morning (`dashboard/gsb/morning.py`,
added for the Nightly/release watch). It contains:

- **A verdict** — 红 / 黄 / 绿 with the headline reason. A Nightly that is missing, late or
  cancelled is never green.
- **The Nightly** — latest run, its age, its stage chips, and whether soak and live *actually ran*.
  Proof is read from the `Soak night (make soak)` and `Live tests (make live)` **steps**, because
  the soak/live jobs still succeed when the owner has turned the night off.
- **Release readiness** — the every-other-Friday schedule (anchor `2026-10-23`, 14-day period),
  the last `ppma-vX.Y.Z` tag, the next version, the candidate commit (newest Nightly with soak +
  live proof), an open release PR, and what blocks the release.
- **Triage** — one row per distinct problem, deduplicated by fingerprint (job, finding marker, run
  id). Each row carries its kind (infra / flake / regression / model / config), how often it has
  been seen and when it was last seen, the suggested action and a link.
- **Trends** — Nightly success rate, green streak, MTTR, median/p95 duration, open findings, and
  the main branch's red streak.

The brief is a projection over the same snapshot: no extra API calls, no writes, and a failure is
contained to `sections.morning` (`status: "error"`) so the rest of the board still renders. The
collector spends its detailed-run budget on the Nightly first (`select_detailed_runs`), so the
nightly's jobs are inspected even when the PR gate has dominated the newest runs.

`release_anchor` and `release_period_days` can be set in `dashboard/board-config.ppma.json`; both
default to the values above, so existing configurations need no change.

## Why it is local only

`Jianyu010/PPMA` is a private repository on a personal Free account, so GitHub Pages cannot host
it. Public hosting would also publish issue bodies, PR text and test results, which the multi-repo
dashboard is not allowed to receive.

Therefore:

- `dashboard/publish.py` is only run with `GSB_ALLOW_PRIVATE=1` and without `--publish-repo`; the
  upstream publisher refuses a private publishing target, and this integration does not add a
  bypass;
- `Dashboard` (`.github/workflows/dashboard.yml`) has read-only permissions and uploads
  `dashboard/dist` as a run artifact;
- `dashboard/dist`, `dashboard/.sync` and `dashboard/.cache` are ignored by git.

## Use

```bash
export GITHUB_TOKEN="$(gh auth token)"
make dashboard        # collect, then serve http://127.0.0.1:8790/
make dashboard-collect  # collect only
make dashboard-test     # the vendored collector's unit tests
```

From a `Dashboard` run, download the `ppma-dashboard` artifact, unzip it and run
`python3 dashboard/server.py --directory <unzipped-directory>`.

A run collects the current issues, PRs and releases, and pages each lane's own trigger
(`schedule`, `workflow_dispatch`, `push`, `merge_group`) back over the calendar instead of reading
the newest page of runs (#1468). That difference is what fills the lanes: on a repository that
fans out into several workflows per PR push, the newest 100 runs cover minutes, so only the PR
lane ever had cells, and `Nightly` never appeared at all. Each lane now reports how far it got and
hatches only the empty days it did not reach — the daily and release lanes cover the window, the
main lane a few days, the PR lane the current day — so an empty cell is never mistaken for a night
that did not run. A lane fed by two triggers (a push and a manual dispatch, say) is read only as
deep as the shallower of them: if the push page stopped at three days, the days before that stay
hatched even when the dispatch page reached the window start, because that day's push runs were
never read; a refused page marks the whole window unread.

The template's incremental history keeps `.sync/` state and `site/data/history/` between runs
through its publisher, which writes to a target repository; since this board is never published,
that path is off (#1299 follow-up), so there is no `.sync` checkpoint or cache yet.

## Configuration

[`dashboard/board-config.ppma.json`](../dashboard/board-config.ppma.json) maps PPMA's workflow
names to the five lanes:

| Lane | Workflows |
| --- | --- |
| `gate` | `CI`, `Gate`, `Gate queue` |
| `daily` | `Nightly` |
| `release` | `Release PPMA`, `Release contracts` |

The merge-queue lane is filled by `merge_group` events. Other workflows still appear in run records
and PR checks; they are not drawn on the lane calendar.

## Quality-gate card

The upstream CI page can show a five-lane gate card from a `ci-gates-reports` artifact containing
`ci-gates/gate-report@1` documents. PPMA's Gate is built on `merge-gate` commit statuses and does
not emit that artifact, so the card is empty for now. Mapping PPMA's tiers to
`build`/`pr-ready`/`pr-merge`/`daily`/`release` reports is a follow-up in #1299.

## Maintaining the vendored copy

The upstream commit, the files copied and the small local patches are recorded in
[`dashboard/UPSTREAM.md`](../dashboard/UPSTREAM.md). To update:

1. Fetch the wanted upstream commit.
2. Copy the collector, site, tests and top-level scripts over `dashboard/`.
3. Re-apply the local patches and keep `board-config.ppma.json`.
4. Run `make dashboard-test`, then a local collection against `Jianyu010/PPMA`.

The template's public-Pages workflow, OIDC bot and Playwright journey are intentionally not
vendored.
