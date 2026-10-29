# PPMA's own board

PPMA keeps a read-only board of its development activity, built from
[`agent-CI-Infra/dashboard`](https://github.com/agent-CI-Infra/dashboard)'s single-repo template
(#1299). The vendored copy lives in [`dashboard/`](../dashboard/README.md); this page covers why it
is private, what it reads, and how it fits the repository.

## What it shows

- Issues and pull requests, with daily trends, age buckets and a table/board switch;
- Actions runs split into PR, main, merge-queue, daily, weekly, bi-weekly and release lanes, each
  read back over the 30-day calendar from its own trigger, with a local per-day history so earlier
  days keep their counts;
- test and coverage reports, and E2E records that source workflows publish as artifacts;
- verified per-attempt pytest case counts on the overview, CI and Tests/E2E tabs (#1837);
- recent releases and the default branch's health.

The collector computes all of this from GitHub's API. It does not run tests, read the source tree
or change anything.

## CI test-case totals (pytest only)

The Tier-1 `CI` workflow's existing `Tests (make test)` step exports a JUnit XML report — through
`PYTEST_JUNIT_XML`, which `make test` turns into `--junitxml`, so the job's pinned
`PYTEST_ADDOPTS` stays exactly the tee-sys capture — and uploads `ut-junit-<run_id>-<attempt>` as
a short-retention Actions artifact, also when pytest fails. The report file itself is named per run
and attempt (`ppma-pytest-<run_id>-<attempt>.xml`), so an upload can only ever carry the file that
exact attempt wrote.

The upload is advisory and cannot turn a red test gate green or mask a failed step: it is the one
step in the required job that tolerates its own failure (the pin test names it, so no gate can
become fail-open), and a tolerated failure skips no later step, so an artifact-service outage
neither makes the run red nor hides a red test. It stays inside the required job because the other
self-hosted pools refuse a pull request's workflow file and GitHub-hosted runners are
billing-blocked (#342). A run that never wrote the report is tolerated (`if-no-files-found: ignore`)
and simply becomes unknown evidence. This is evidence for **pytest cases only**, not a count of the
other `make check` targets (reviewer tool, dashboard, conformance, contract checks and so on).

The dashboard reads that structured report through its existing ZIP/JUnit parser and displays the
latest `CI` push to the default branch, latest `CI` pull request and the canonical latest
default-branch Nightly's nested CI **separately** (when that Nightly emits the report). It shows
passed, failed, skipped, flaky/retry-passed, total, and *executed pass rate* defined as
`passed / (passed + failed)`; skipped cases are visible but excluded from that rate. A run link,
artifact link, commit SHA, attempt and timestamp accompany the counts. The Tests/E2E tab keeps
these CI counts separate from simulated GUI, synthetic model soak/live and real external-App
E2E proof. An ordinary green CI job cannot attest real-App delivery.

The **latest run is authoritative**: running, skipped, cancelled, missing/expired/malformed
artifact, unavailable job detail and zero actual test executions show a corresponding status or
`N/A`, not zero passed and not the previous run's green total. An old snapshot without these
fields stays readable. Artifact ZIPs and case names are not published by the board; only bounded
aggregate counts and provenance links enter its private snapshot.

The PR section's 30-day counts come from the search API (`is:merged merged:>=…` and
`is:unmerged is:closed closed:>=…`), because the list endpoint pages by *update* time and its first
page reaches back only a day in this repository. `total_count` is the whole window; the newest 500
merged rows are read only to measure time-to-merge, so the median and P90 tiles state their sample
size. The overview's Nightly line names the failing job and step from the latest completed daily
run (`prs`/`ci` sections' `latest_daily`), not just that the run is red.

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

A scheduled fallback may start hours after the `night=true` dispatch and cancel itself
when the duplicate guard detects the existing nightly (#1304). For Morning, E2E and
Nightly trends, the board drops only a cancelled **schedule** with a completed
**dispatch** from the same branch and Beijing-local night. An unpaired cancellation
remains cancelled; an underlying failed dispatch remains failed. Raw Actions
run history is unchanged.

The brief is a projection over the same snapshot: no extra API calls, no writes, and a failure is
contained to `sections.morning` (`status: "error"`) so the rest of the board still renders. The
collector spends its detailed-run budget on the Nightly first (`select_detailed_runs`), so the
nightly's jobs are inspected even when the PR gate has dominated the newest runs.

`release_anchor` and `release_period_days` can be set in `dashboard/board-config.ppma.json`; both
default to the values above, so existing configurations need no change.

## Performance: a release-manager and developer reading guide

The **性能** tab is a read-only projection of the Nightly **real-model soak** watchdog's
`soak-perf.json` (not a fresh model call). It is **advisory** under ADR-0021 Amendment 16:
confirmed regressions create/update issues, not release-blocking checks. The release manager
still uses the morning brief's actual CI, soak/live, release-candidate and upgrade evidence.

1. **Read the latest Nightly, not the newest available artifact.** The top verdict follows
   the most recent selected Nightly attempt; if its report is missing, the verdict is **无评估**.
   The last assessed night is explicitly historical and has its own Actions link. A previous
   stable run cannot make a missing current run green. A window's `assessed/nights` is coverage,
   not success rate; the missing-night list distinguishes old pre-watchdog nights from missing,
   expired, too-large, unreadable, or unlisted artifacts (fixed reason codes only).
2. **Confirm comparison readiness.** For P95 model ask latency, tokens per completed ask and
   failed-ask rate, three *prior passing nights with the same model/agent/call cap/timeout* are
   needed to establish each indicator's baseline. The card shows `n/3` and the number of current
   physical asks/latency samples when available. A metric marked normal is not an overall pass if
   another metric has no baseline. A zero failure rate with few asks is not a reliability proof.
3. **Drill down before acting.** Charts connect only records with the same comparable scope;
   changed model/config records remain in the evidence table but are excluded from that line.
   Each Nightly and artifact has an Actions/SHA link. The alert list links to any existing
   watchdog issue; missing results require inspecting the corresponding soak job/artifact.
4. **Read the prompt-cache split within the token card.** For newly produced soak reports,
   the live `/_local/status.inference.live` tally provides `cache_read_tokens`,
   `cache_write_tokens` and per-side `cache_unreported` request counts. When every completed
   ask reported cache-read usage, the card displays `cache hit input`, `cache miss input`, and
   `output` as a stacked token bar and per-completed-ask amounts, with
   `hit rate = cache_read_tokens / input_tokens`. The breakdown is an explanation of the
   existing `tokens_per_ask` watchdog metric, **not** a fourth watchdog gate.
   `input = hit + miss`, `total = input + output`; cache-write tokens are already included
   in input and are displayed separately (never added to total). The historical table shows
   a cache-hit percentage only for nights with complete read usage reporting.

   **Missing/partial provider usage is not a cache miss.** A legacy soak report, absent read
   count, missing coverage count, or zero input is shown as `未采集`; if some asks did not
   report their cache-read usage the card says `部分上报`, retains the known read count,
   but suppresses miss and hit-rate calculations. A fully reported zero read count *is*
   genuinely `0%`. The tally's separate `hits` metric counts cassette replay answers,
   not prompt-cache hit tokens. Cache writes may be unavailable independently of reads.

The P95 is **physical model-request duration**, not time-to-first-token, entire PPMA task or
GUI E2E duration. Token volume is a **cost proxy**, not a USD bill; cache hit-rate does not
imply a particular dollar saving. Accuracy/judge, provider USD cost, CPU/RSS and
cross-scenario/release baselines are **not present** in this tab: the full release metrics
work remains #1287, with cadence evidence tracked by #1284
and GUI evidence by #1293. Never synthesize those figures, infer a trend from two points or
promote a performance warning into a release gate without the #1283 policy decision.

## Hosting

`Jianyu010/PPMA` is a private repository on a personal Free account, so GitHub Pages cannot host
it. Public hosting would also publish issue bodies, PR text and test results, which the multi-repo
dashboard is not allowed to receive.

The team copy therefore runs on the tier-1 CI box (`ppma-ci-cn`, 113.44.239.137), not on Pages:
a 30-minute systemd timer collects into `/var/lib/ppma-dashboard/dist`, and nginx puts basic auth
in front of the loopback server. [`dashboard/deploy/`](../dashboard/deploy/README.md) holds the
units, the nginx site and the install steps. Anyone with the URL and the shared password can read
the board; no one can write to the repository through it.

The publisher path stays closed:

- `dashboard/publish.py` is only run with `GSB_ALLOW_PRIVATE=1` and without `--publish-repo`; the
  upstream publisher refuses a private publishing target, and this integration does not add a
  bypass;
- `Dashboard` (`.github/workflows/dashboard.yml`) has read-only permissions and uploads
  `dashboard/dist` as a run artifact;
- `dashboard/dist`, `dashboard/.sync` and `dashboard/.cache` are ignored by git.

Basic auth over HTTP keeps the page private but does not encrypt the password on the wire; add a
TLS terminator (a domain, or a tunnel in front of 8088) before sharing the URL beyond the team.

### Which copy answers

Two copies of the same board read the same `board-config.ppma.json`, so a workflow that is invisible
on one is invisible on both — but they are not equally fresh:

| Copy | Where | Freshness |
| --- | --- | --- |
| Team copy | `http://113.44.239.137:8088/` on `ppma-ci-cn`, behind basic auth | a systemd timer collects every 30 minutes (plus the length of a collection), so it is the copy to read for "what happened this morning" |
| Workflow snapshot | the `ppma-dashboard` artifact of the newest `Dashboard` run on `main` | one collection a day at 03:17 UTC (11:17 Asia/Shanghai; scheduled jobs can run late), kept 30 days, and it is the only copy without the host's local history cache |

The team copy is the authoritative one: it is collected more often and it keeps
`dashboard/.cache/<owner>_<name>/history.json` on the host between collections. The artifact is a
snapshot of one collection and starts with no stored history, so its calendar reaches only as far
as that collection paged back. If the two disagree, the team copy is the newer read; if the team
copy is stale by hours, check the timer and the collector's log on the host rather than reading
the artifact as "today".

## Use

```bash
export GITHUB_TOKEN="$(gh auth token)"
make dashboard-backfill  # once: read the whole repo history into dashboard/.cache
make dashboard           # collect, then serve http://127.0.0.1:8790/
make dashboard-collect   # collect only (extends the stored history by the new days)
make dashboard-test      # the vendored collector's unit tests
```

From a `Dashboard` run, download the `ppma-dashboard` artifact, unzip it and run
`python3 dashboard/server.py --directory <unzipped-directory>`.

A run collects the current issues, PRs and releases, and pages each lane's own trigger
(`schedule`, `workflow_dispatch`, `push`, `merge_group`) back over the calendar instead of reading
the newest page of runs (#1468). That difference is what fills the lanes: on a repository that
fans out into several workflows per PR push, the newest 100 runs cover minutes, so only the PR
lane ever had cells, and `Nightly` never appeared at all. Each lane now reports how far it got and
hatches only the empty days it did not reach — the scheduled lanes (daily, weekly, bi-weekly) and
the release lane cover the window, the main lane a few days, the PR lane the current day — so an
empty cell is never mistaken for a night that did not run. A lane fed by two triggers (a push and a
manual dispatch, say) is read only as deep as the shallower of them: if the push page stopped at
three days, the days before that stay hatched even when the dispatch page reached the window
start, because that day's push runs were never read; a refused page marks the whole window unread.

### Periodic layers

Nightly, weekly and bi-weekly are calendar promises rather than events, so each of those lanes
carries its interval (1, 7 and 14 days) and the head prints `节奏 N 天 · 应 M 天 · 实 K 天` over the
whole days that lane actually reached — "the window should have carried M days with a run, K did".
It counts days, not runs, it never compares against the cron's exact date, and today is left out of
the expectation because its slot may not have fired yet, so it is an estimate of a missing layer,
not a slot audit; a lane with no run at all prints "窗口内没有 run（还没有匹配的定时工作流跑过）"
instead of a shortfall. All three layers are read from the `schedule` list, so one read sets the
same coverage for each; a workflow joins its lane by name — `weekly` / `每周` for the weekly lane,
`bi-weekly` / `biweekly` / `双周` / `每两周` for the bi-weekly one, with the longer name matched
first. The board therefore shows a layer the day its workflow starts running, and an increasing
`估算缺 K` is what surfaces a layer that stopped firing.

PPMA now has weekly workflows — `Weekly proof (read-only)`, `Weekly checkpoint (create-only)`,
`Weekly manual rollback (attested)` and the report-only `Cadence evidence (report-only)` — so the
weekly lane is **pinned** in `board-config.ppma.json`, keeping the collector's default words
(`weekly` / `每周` / `每週`) and adding `^Cadence evidence`, whose name carries no `weekly`. A
configured kind replaces the collector's defaults rather than extending them, so pinning without
repeating the words would drop the three `Weekly*` workflows instead. The lane shows a layer once
its workflow runs, and — because a report-only job that stops firing is the failure nobody
notices — the pin is what puts `Cadence evidence` on the calendar at all. There is still no
bi-weekly workflow, so that row reads "窗口内没有 run" until one exists; it is recognised by the
collector's defaults and can be pinned on the day it lands.
`tests/ci/test_dashboard_workflow.py` fails if a configured pattern matches no workflow (the
collector's own default words excepted, since they name Chinese-titled workflows this repository
does not have), or if the weekly pin stops drawing one of the four.

### History between collections

A collection reads only the window it pages back, so without stored history the calendar knows
nothing before that window and no trend card has a series at all. `dashboard/gsb/daily_history.py`
keeps it in `dashboard/.cache/<owner>_<name>/history.json`, one file per repository (ignored by
git, re-creatable at any time):

- **runs** — per local day, per lane, per outcome counts. A day is written only from a read that
  saw every run newer than its start, and a later read replaces the day instead of adding to it, so
  a rerun is never counted twice and a short window never shrinks a stored day. The read is
  newest-first, so its oldest page may stop inside a day: that day is not written, and the days
  below it keep what an earlier read stored. The frontier (`final_through`) only moves over days
  that are stored, so a read that stopped early leaves the gap for the next one instead of drawing
  it as days nothing ran;
- **items** — one row per pull request and issue with its created, closed and merged days, which
  the trend cards read as daily series.

`make dashboard-backfill` (`dashboard/backfill.py`) walks every Actions run and every pull request
and issue back to the repository's first day — one time, ~450 requests for a three-week-old
repository. Each collection after that stops as soon as it reaches the stored frontier, so it pays
for the days since the previous one (a page or two of runs) and nothing more. Days the collection
did not re-read are drawn from the stored counts (a proportional block per lane, no run links) and
are hatched only when neither a run nor a stored count exists and the day is outside the stored
range — a stored day with no runs really did not run.

PPMA is the exception that proves the page budget: every PR push fans out into several workflows,
so a day carries hundreds to thousands of runs and one page covers minutes. `history_run_pages`
(default 600) caps the runs part of a collection; PPMA sets it to 40 so `make dashboard` stays a
few minutes, which keeps the stored **runs** days shallow. The pull and issue lists are small
enough to read to their end in one go, so the **items** — what the Issue / PR trend cards draw —
are complete, and the trend note stops saying "历史仍在回填" once they are.

The template's own incremental history keeps `.sync/` state and publishes `site/data/history/` to a
target repository; since this board is never published, that path stays off (#1299 follow-up) and
the local store above is what carries history instead.

## Configuration

[`dashboard/board-config.ppma.json`](../dashboard/board-config.ppma.json) maps PPMA's workflow
names to the lanes:

| Lane | Workflows |
| --- | --- |
| `gate` | `CI`, `Gate`, `Gate queue` |
| `daily` | `Nightly` |
| `weekly` | pinned: `weekly` / `每周` / `每週` plus `^Cadence evidence` |
| `biweekly` | by the collector's defaults: `bi-weekly` / `biweekly` / `双周` / `雙週` / `每两周` / `每兩週` |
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
