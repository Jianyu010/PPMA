# PPMA dashboard

PPMA's own read-only board, vendored from the
[`agent-CI-Infra/dashboard`](https://github.com/agent-CI-Infra/dashboard) **single-repo** template
(`single-repo/`, pinned in [`UPSTREAM.md`](UPSTREAM.md)). It shows:

- open and closed issues and pull requests, with daily trends and age buckets;
- Actions runs split into the PR, main, merge-queue, daily, weekly, bi-weekly and release lanes,
  the scheduled ones carrying an expected-runs-per-window hint;
- test reports, coverage and E2E records the source workflows upload as artifacts;
- the Nightly's real-model performance trends (latency P95, tokens per ask, failed-ask rate);
- the repository's recent releases and the health of the default branch.

The collector is Python 3.10+ with no third-party dependencies. The site is static HTML/JS.

## Private by construction

`Jianyu010/PPMA` is private, so this copy is **local only**:

- collection requires `GSB_ALLOW_PRIVATE=1`, which the upstream code accepts only for a
  loopback/local export;
- `publish.py` is never called with `--publish-repo`; the upstream publisher refuses a private
  publishing target, and this integration does not bypass that check;
- `.github/workflows/dashboard.yml` runs the collector with read-only permissions (`contents`,
  `actions`, `issues`, `pull-requests`, `checks` and `statuses`, all `read`) and uploads
  `dashboard/dist` as a run artifact. It does not commit, push, deploy Pages or call the
  multi-repo public dashboard.

The generated snapshot contains issue and PR titles, bodies, authors and links, plus run metadata.
Keep `dashboard/dist` and `dashboard/.cache` out of commits; they are ignored here.

## Local use

From the repository root (Linux, macOS, or WSL):

```bash
export GITHUB_TOKEN="$(gh auth token)"   # or GH_TOKEN
make dashboard                            # collect into dashboard/dist and serve on 127.0.0.1:8790
```

`make dashboard` runs:

```bash
GSB_ALLOW_PRIVATE=1 python3 dashboard/publish.py \
  --repo Jianyu010/PPMA --output dashboard/dist \
  --settings dashboard/board-config.ppma.json
python3 dashboard/server.py
```

A run collects the current issues, PRs and releases, then pages each lane's own trigger back over
the 30-day calendar (`gsb/run_window.py`, #1468): `schedule`, `workflow_dispatch`, `push` and
`merge_group` are separate run lists, so `Nightly` and `Release` show a cell per night while the
PR lane follows the busy newest page. Each lane reports how far it reached and hatches only the
empty days it did not. Reading the newest page alone covers minutes on a repository that fans out
per PR push — that is the defect #1468 fixes.

## Morning brief

The overview opens with one card meant to replace the morning Nightly review (`gsb/morning.py`):

- **Verdict** — 红 / 黄 / 绿 plus the headline reason; a missing, late or cancelled Nightly is never
  green.
- **Nightly** — latest run, age, stage chips, and whether soak and live actually ran. Proof is the
  `Soak night (make soak)` / `Live tests (make live)` step conclusion, not the job conclusion: the
  soak and live jobs still succeed when the night is switched off.
- **Release readiness** — every-other-Friday schedule (anchor `2026-10-23`, 14 days), last tag,
  next version, candidate commit (newest Nightly with soak + live proof), open release PR, and the
  blockers.
- **Triage** — one row per distinct problem, deduplicated by fingerprint, with kind (infra / flake
  / regression / model / config), seen count, last-seen age, suggested action and link.
- **Trends** — Nightly success rate, green streak, MTTR, median/p95 duration, open findings, and
  the main branch's red streak.

It is a read-only projection over the snapshot: no extra API calls and no writes. The section is
enveloped like the others, so a failure shows as `sections.morning.status = "error"` and the rest
of the board still renders. Detailed runs are chosen Nightly-first (`select_detailed_runs`), so a
busy PR day no longer spends the whole detail budget on gate runs. `release_anchor` and
`release_period_days` are optional settings in `board-config.ppma.json`; the defaults above apply
when they are absent.

## PPMA E2E page: actual Nightly evidence

The E2E tab for `Jianyu010/PPMA` is intentionally **not** the upstream template's
ScienceDiscovery Playwright history, Real E2E quality score or `tagged/catalog.json` matrix:
PPMA's Nightly does not publish those artifacts. Instead `gsb/ppma_e2e.py` projects the latest
default-branch `Nightly` attempts into five distinct, linked execution classes:

| Class | Evidence that can make it green | What it does **not** prove |
| --- | --- | --- |
| Soak (real-model load) | `Soak night (make soak)` **step** success | External App integration |
| Live model (synthetic inputs) | `Live tests (make live)` **step** success | External App-origin input or ACK |
| GUI Fake | Exact-SHA Nightly `gui-report-<sha>-<attempt>-<run>` ZIP, both bilingual case reports, canonical zero-call cases and verified job steps | Real-model configure/Test/request/feed, Electron or real App E2E |
| Live app E2E | Exact-run `live-app-e2e-<run>-<attempt>` classifier report, with nonempty authenticated receipt data for PASS | Release readiness; unprovisioned job is `NOT_RUN`/`BLOCKED` |
| Bounded scenario E2E | The trusted Nightly's `e2e-evidence` job and link; green job alone remains `UNVERIFIED` | A verified real-app pass without external event + readback |

The board retains job URLs, artifact links, source SHA, run attempt and a short recent-Nightly
history. It shows `UNKNOWN` when the job detail is unreadable, `NOT_RUN` for an absent/skipped
job, `BLOCKED` for a green model job without its execution step, and `UNVERIFIED` for a green
advisory job without receipt. A real-app count/pass rate is displayed **only** for a validated
exact-SHA/run/attempt classifier; `0/0` is **N/A**, never 100%. An expired, oversized, malformed or
stale report cannot make a cell green. Only the newest Nightly real-app classifier ZIP (up to 1 MiB) and fake GUI report ZIP
(up to 2 MiB) are read. The real-app classifier accepts its optional read-only
`preflight.json` next to `report.json`, but that alone cannot attest an App PASS.
The GUI matrix is green only when the checked Nightly report job, EN/ZH normal and
broken-route observations, and canonical zero-model-call evidence all agree.
Only bounded aggregates enter the snapshot; raw app events and logs stay in Actions.

The repo-tree test-file distribution is still accessible inside the collapsed **辅助信息** section;
its file counts are *not* executed E2E cases. Future #1708/#988 work must provision a trusted
real-App executor before the live-app lane can earn PASS. This view changes no release gates,
workflows, schedules, or live-call budgets (part of #1468).

Upstream's incremental mode (`--incremental`) keeps `.sync/` and `site/data/history/` between runs
through its publisher, which commits them to a target repository; this copy never publishes, so
that path is off. Instead, a local per-day store carries history (`gsb/daily_history.py`,
`gsb/history_sync.py`, #1468): every collection reads the days since the stored frontier, freezes
whole days only, and the calendar and trend cards fall back to those counts for days it did not
re-read. The store lives in `dashboard/.cache/<owner>_<name>/history.json` (one per repository)
and can be rebuilt at any time:

```bash
make dashboard-backfill   # once: every Actions run, PR and issue back to the first day
```

The server binds loopback only.

Separate commands, if you prefer:

```bash
GSB_ALLOW_PRIVATE=1 python3 dashboard/publish.py --repo Jianyu010/PPMA --output dashboard/dist \
  --settings dashboard/board-config.ppma.json
python3 dashboard/server.py --port 8790
```

On native Windows, run the commands from WSL. The vendored `Path.read_text` calls that read
repository-authored JSON are pinned to UTF-8, but the rest of the toolchain (and the repo's
`make check`) is validated on Linux.

## Nightly performance

The **性能** page and the overview tile read back what the Nightly's real-model performance
watchdog (`scripts/ci_nightly_perf.py`, spec
[`docs/specs/nightly-model-performance.md`](../docs/specs/nightly-model-performance.md)) wrote into
the night's soak artifact. `gsb/perf.py` is the only collector that opens that artifact:

- **Source** — the `soak-perf.json` at the root of artifact `soak-<run_id>-<attempt>`; the raw
  `soak-<timestamp>.json` beside it contributes the current measurements. The artifact is only
  uploaded when the cassette is marked synthetic, so a mocked night is not shown as a real one.
- **Metrics** — `model_latency_p95_s`, `tokens_per_ask`, `failed_ask_rate`, each with its
  current value, the median of the last three comparable passing nights and the alert limit
  (baseline × threshold). The rows carry a `breached` flag and a sample count.
- **Verdicts** — a breach is `REGRESSION`; a night where every metric has a comparable baseline
  and no breach is `STABLE`; anything else, including a legacy report with no P95 baseline, is
  `INCOMPLETE`. A night with no readable artifact is `MISSING` (shown as 无评估). Missing evidence
  is never drawn as a pass, and the label the script wrote cannot turn it green.
- **Advisory** — per ADR-0021 Amendment 16 a regression opens or updates the alert issue
  (`Nightly model performance regression (<model>, <digest>)`) and blocks neither the Nightly nor a
  release. The page says so, and the overview lists a regression as a warning, not a freeze.
- **Cost** — one artifacts listing per selected night (at most 14 default-branch runs, latest
  attempt each) plus one bounded download (≤ 16 MB) per night. No cache is written; on the hosted
  board the code tree is read-only anyway.
- **Privacy** — only numeric aggregates and the model/agent scope leave the artifact. Prompts,
  answers, logs, cassette paths and the raw report's case data are dropped in `parse_artifact`, so
  they never reach `snapshot.json`.

The section is enveloped like the others: a failure here is `sections.perf.status = "error"` and
the rest of the board still renders.

## OpenCode review rounds

The PR page's **OpenCode 评审轮次** block (`gsb/review_rounds.py`) asks how expensive a merged PR
was to get through review: the average and P95 number of OpenCode rounds per PR, and which PRs
needed the most.

- **A round** — one OpenCode review of one head commit, identified by the
  `<!-- opencode-review:sha=<head> -->` marker in the review body. Pushing a fix makes the reviewer
  look again and is a second round; re-running the workflow on the same commit is not, so a flaky
  re-run cannot inflate the count. Reviews without the marker (human reviews, other bots) are
  ignored.
- **打回** — a round whose verdict line is `⛔`. A PR can take several rounds without a rejection
  (each push gets a fresh clean review), which is why both numbers are shown.
- **Sample** — merged PRs of the last 30 days, capped at 40. Statistics are taken over PRs that
  were actually reviewed: a PR merged without an OpenCode review did not take zero rounds, it has
  no round count, and the panel says how many were excluded.
- **Review page** — the search reads the last 100 reviews of each PR (one GraphQL page). A PR with
  more reviews than that is flagged, and the panel says which PRs had older rounds cut off, rather
  than reporting a silently short count.
- **Percentiles** — nearest-rank, the same definition the soak P95 uses, so P95 of 40 PRs is the
  38th value; the tile says what it means instead of implying a smooth distribution.
- **Cost** — a single GraphQL search (one request). If GraphQL is unavailable the collector falls
  back to a REST search plus at most 8 per-PR review reads and says so in its notes.

## From an Actions run

`Dashboard` runs daily at 03:17 UTC and on `workflow_dispatch`. Download the `ppma-dashboard`
artifact from the run, unzip it, then:

```bash
python3 dashboard/server.py --directory <unzipped-directory>
```

The artifact is private to the repository and expires with the run's retention.

## Configuration

[`board-config.ppma.json`](board-config.ppma.json) maps PPMA's workflow names to the board's
lanes. The upstream [`board-config.json`](board-config.json) stays in place as the template's
default so the vendored unit tests keep testing upstream behaviour; it is never used for PPMA:

| Lane | Workflows |
| --- | --- |
| `gate` | `CI`, `Gate`, `Gate queue` |
| `daily` | `Nightly` |
| `weekly` | `Weekly proof`, `Weekly checkpoint`, `Weekly manual rollback` (collector default `weekly`), and `Cadence evidence (report-only)` (pinned here) |
| `biweekly` | recognised by name from the collector's defaults (`bi-weekly` / `biweekly` / `双周` / `雙週` / `每两周` / `每兩週`) |
| `release` | `Release PPMA`, `Release contracts` |

`biweekly` is matched before `weekly`, because "bi-weekly" contains "weekly". A lane key in this
file **replaces** the collector's defaults for that kind instead of extending them, so the `weekly`
pin repeats the default `weekly` word: dropping it would take the three `Weekly*` workflows off the
calendar. Only patterns that match a real workflow name may be configured —
`tests/ci/test_dashboard_workflow.py` checks that — which is why the Chinese aliases stay with the
defaults. The `biweekly` lane is not listed because PPMA has no such workflow yet; give one a
default name (`Bi-weekly regression`, …) and it appears on the next collection with no code change.

`Cadence evidence (report-only)` is pinned because its name carries no `weekly`, and it is the one
periodic job whose silence says nothing: a report-only run that stopped firing would leave no
trace anywhere else.

Other workflows (`PR hygiene`, `OpenCode Review`, `Perf xdist A/B`, …) still appear in the run
records and PR checks; they are just not drawn on the lane calendar.

`deployments` names this repository as its own source, which is what
`collection_context.py` expects. The board is not published anywhere.

## One-click runs from the overview

The hosted copy on `ppma-ci-cn` can start a Nightly or a Weekly run from the overview page
(#2112). `server.py` answers two endpoints, and only the page on a copy that answers them shows
the buttons — a local static preview and any published site keep the plain read-only board:

| Request | What it does |
| --- | --- |
| `GET /api/run` | each lane's latest run and whether this copy may dispatch |
| `POST /api/run` `{"lane": "nightly"\|"weekly"}` | dispatch that lane's workflow on `main` |

- **Nightly** dispatches `nightly.yml` with `inputs.night=true` and no `soak`: every job of that
  workflow is gated on `schedule || inputs.night`, so a bare dispatch would start nothing, and the
  soak/live steps still follow the repository's `SOAK_NIGHTLY` variable.
- **Weekly** dispatches `cadence-evidence.yml`, the report-only lane that runs the weekly tier and
  consumes the latest authenticated Nightly. It cannot promote anything.
- A lane with a run already queued or running answers `409`: the button never queues a duplicate
  and never cancels someone else's run.
- The token is the one in the unit's `EnvironmentFile`; it travels in the Authorization header
  only, never in a URL, a log line or a response. A copy without a token still serves and shows
  the lanes' latest runs, with the buttons disabled.
- The POST needs `X-PPMA-Run: 1`, `Content-Type: application/json` and a same-origin `Origin`, so
  a form or a cross-site fetch cannot dispatch.

Both buttons spend CI (and, for the Weekly lane, model) quota: the first click asks for a second
confirmation in the card.

## What is not collected

- No source file is read and no test is executed by the collector; the only dispatch is the
  button above, which a person presses on the hosted copy.
- No token, environment file, local path or artifact body is written to the snapshot; the
  upstream collector also refuses to export a credential it finds in its output.
- Collection itself calls no write API against the source repository; `POST /api/run` is the one
  write, and it only starts a `workflow_dispatch`.

## Tests

```bash
make dashboard-test
```

This runs the vendored unit tests (`dashboard/tests`, stdlib `unittest`). The tree keeps its own
style — it is out of ruff, mypy and the repository's pytest paths — and `make check` runs these
tests through this target, in the same way it runs `tools/opencode-review`'s suite.

## License

The vendored `single-repo/` template carries **Apache-2.0** ([`LICENSE`](LICENSE)); the upstream
repository's root `LICENSE` (MIT) is a different file and does not cover this subtree. The files
PPMA changed carry a notice naming the change, and [`NOTICE`](NOTICE) records the source and the
modifications. [`UPSTREAM.md`](UPSTREAM.md) pins the commit.

## Updating from upstream

1. Fetch the wanted `agent-CI-Infra/dashboard` commit.
2. Copy `single-repo/gsb`, `single-repo/static` and `single-repo/tests`, plus `publish.py`,
   `server.py`, `setup.py`, `collection_context.py`, `collect_with_oidc.py`, `run_records.py` and
   `run.sh`, over this directory.
3. Re-apply the local patches listed in [`UPSTREAM.md`](UPSTREAM.md) and keep
   `board-config.ppma.json`.
4. `make dashboard-test` and a local collection against `Jianyu010/PPMA`.

Do not copy the template's `.github/`, `site/` or `test/` directories: PPMA uses its own workflow,
serves `dist/`, and does not run the template's Playwright journey.

## Upstream limitations this integration accepts

- The gate card needs a `ci-gates-reports` artifact with `ci-gates/gate-report@1` documents. PPMA's
  Gate is commit-status based and does not emit one yet; the CI page works without it. See
  [#1299](https://github.com/Jianyu010/PPMA/issues/1299).
- The template's public-Pages and OIDC-bot paths are unused here.

