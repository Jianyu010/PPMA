# Upstream pin

Vendored from [`agent-CI-Infra/dashboard`](https://github.com/agent-CI-Infra/dashboard)'s
`single-repo/` template.

- Commit: `be80e33e4a6b33ead619f45069ed460494a94613` (2026-10-23)
- License: Apache-2.0; see [`LICENSE`](LICENSE), copied from the template's `single-repo/LICENSE`.
  The upstream repository's root `LICENSE` is a different (MIT) file and does not cover this
  subtree. [`NOTICE`](NOTICE) names the source and the files PPMA changed.

## What was copied

`gsb/`, `static/`, `tests/`, `publish.py`, `server.py`, `setup.py`, `collection_context.py`,
`collect_with_oidc.py`, `run_records.py`, `run.sh`, `LICENSE` (Apache-2.0), `.gitignore`.

Not copied: `.github/` (PPMA uses `.github/workflows/dashboard.yml`), `site/` (generated),
`test/` (the template's Playwright journey and fixture site), `docs/` (upstream documentation
describes the public Pages deployment this copy does not use).

## Local patches

These are the only changes from the upstream commit. Re-apply them when updating. Each patched
file also carries a one-line notice naming the change (Apache-2.0 section 4(b)).

1. `publish.py`: `--repo` defaults to `Jianyu010/PPMA`; `board-config.json` is read as UTF-8;
   the `--history` store defaults to one file per repository, so a store built for another
   repository cannot claim its days.
2. `gsb/config.py`: `Config.repo` defaults to `Jianyu010/PPMA`.
3. `collection_context.py`, `gsb/history.py`, `gsb/run_changes.py`: JSON files are read as UTF-8
   so a Windows checkout with a non-UTF-8 locale can still run a local collection.
4. `gsb/e2e_records.py`: `bundle.json` is written as UTF-8.
5. `.gitignore`: `.sync/` and `site/` are ignored in addition to the upstream runtime directories.
6. `gsb/run_window.py` (new module): pages each displayed lane's own trigger back over the calendar
   window instead of reading one page of the repository's newest runs, and reports how far each
   lane reached. One page of the newest runs covers minutes on a repository that fans out into
   several workflows per PR push, which left every lane but the PR lane empty.
7. `gsb/project.py`, `gsb/incremental_project.py`, `gsb/collectors.py`, `gsb/ci_lanes.py`,
   `static/app.js`: the export and the CI section read that window; each lane reports its own
   `collected_since` and hatches only the days it did not reach; the incrementally built views pass
   the board's rules to the same aggregate, so the class of a run does not depend on which of the
   two entry points built the page; the push slice keeps only the workflows the board's patterns
   name, so a branch pushing an unrelated workflow file cannot drown the main lane.
8. `gsb/morning.py` (new) and the morning card in `gsb/project.py`, `static/app.js` and
   `static/style.css`: one read-only projection for the daily Nightly review. It reads the
   soak/live **step** conclusions (the jobs still succeed when the night is off), the schedule and
   last release, deduplicates problems by fingerprint, and degrades to unknown rather than green.
   `gsb/project.py` also spends its detailed-run budget Nightly-first, so the nightly's jobs are
   inspected on a busy PR day.
9. `gsb/daily_history.py` (new module): the per-day store — per lane and outcome run counts for
   whole days only, and one row per pull request and issue with its created / closed / merged days.
   It replaces the day-count part of upstream's incremental aggregate, which only exists while the
   publisher keeps `.sync/` in a target repository; this copy never publishes. Only the days a
   read covered whole are frozen (the day a page stopped inside keeps what an earlier read stored),
   and the stored frontier only moves over days that are stored.
10. `gsb/history_sync.py` (new module) and `backfill.py` (new script): read the store back from
    GitHub. A collection reads the days since the stored frontier; the backfill reads everything to
    the repository's first day. `gsb/project.py`, `gsb/ci_lanes.py`, `static/app.js`,
    `static/style.css` and `publish.py` then draw the stored counts where a collection has no runs,
    and set the Issue / PR trend cards from the stored item rows.
11. `gsb/github.py`: a response that is cut short while it is read (`http.client` errors, a dropped
    connection) is a retryable `network` failure with the same shape as a refused request, instead
    of escaping as a raw exception that aborts the caller mid-read.
12. `gsb/ci_lanes.py`, `gsb/run_window.py`, `static/app.js`, `static/style.css`: the calendar gains
    `weekly` and `bi-weekly` rows so the periodic test layers are visible (#1468 step ②).
    `lane_of()` recognises them by workflow name with the longer cadence matched first ("bi-weekly"
    contains "weekly"), both follow the same `schedule` read as the daily lane, and each scheduled
    row carries `cadence_days` (1 / 7 / 14) that the lane head turns into "N days expected, K days
    with a run" — day counts over the days the lane reached, not a cron-slot audit.
13. `gsb/collection_health.py` (new), `gsb/project.py`, `static/app.js`, and
    `tests/test_collection_health.py`: #1739 exports explicitly partial/unknown
    collection evidence (historical sync stop reasons and dates, Actions lane windows,
    and most recently observed GitHub API rate-limit headers). The overview exposes
    these without treating missing rate/coverage as healthy or leaking credentials.
14. `gsb/collectors.py`, `static/app.js`: #1726 replaces opaque per-person Issue/PR bars with a
    read-only lifecycle table. Current open counts come from the sampled lists (a clipped list is
    explicitly a lower bound); historical Issue closed-assignee and authored totals, and the last
    30 days of merged/closed-unmerged PRs, come from one bounded batched GraphQL search per section.
    Missing search data is unknown, not zero; bot history is not inferred. `tests/test_person_lifecycle.py`
    exercises the new counters and their negative cases.
15. `gsb/ppma_e2e.py` (new), `gsb/project.py`, `static/app.js`, `static/index.html`: PPMA's E2E
    tab now reads its own Nightly's job steps and `soak-*`/`live-*`/`live-app-e2e-*` evidence instead
    of showing empty ScienceDiscovery-specific Playwright/Real E2E sections. Synthetic model,
    fake GUI and external real-app status remain distinct; missing receipts fail closed.

16. `gsb/morning.py`, `tests/test_nightly_duplicate.py`: a delayed cancelled `schedule` fallback is
    ignored in Nightly-derived views only when the same Beijing night and branch has a
    completed, exact-workflow `workflow_dispatch` result. Real cancellations stay visible;
    the morning brief, E2E panel and Nightly trends use the same canonical result (#1829).

17. `gsb/ci_pytest.py` (new), `gsb/project.py`, `static/app.js`, `static/index.html`, and
    `tests/test_ci_pytest.py`: #1837 exposes only exact-attempt JUnit pytest counts from the
    existing CI run (main and PR separately). CI now uploads a read-only JUnit artifact even
    when tests fail; missed, expired, malformed, wrong-attempt and zero-execution records
    cannot produce a green case count. This is not the sum of all `make check` targets or
    an attestation of real external-App E2E.

18. `server.py`, `static/app.js`, `static/style.css`, `static/index.html`: #2112 adds the overview's
    two one-click buttons. `server.py` keeps serving the site and also answers `GET /api/run` (each
    lane's latest run, and whether this copy may dispatch) and `POST /api/run` (dispatch one lane on
    `--ref`), with the token read from the unit's `EnvironmentFile` — it travels in the Authorization
    header only, never in a URL, a log line or a response. The POST needs `X-PPMA-Run: 1`, JSON, and a
    same-origin `Origin`, which a form or a cross-site fetch cannot supply; a lane with a run already
    in progress answers 409 instead of queueing a second one. The nightly lane is dispatched with
    `inputs.night=true`, because `nightly.yml` gates every job on `schedule || inputs.night`. The page
    builds the panel from `GET /api/run`, so a copy without that endpoint (the local static preview,
    any published site) shows no button at all.

19. `gsb/project.py`, `gsb/ppma_e2e.py`, `tests/test_ppma_e2e.py`: #1293's
    Nightly fake GUI artifact has a SHA-first `gui-report-<sha>-<attempt>-<run>`
    name, rather than the model lane's run-first convention. Keep its bounded
    artifact metadata, check the executed/validated/uploaded job steps and both
    bilingual positive/negative reports plus canonical zero-call cases before
    projecting synthetic PASS. Read the real-app classifier's optional
    `preflight.json` without ever treating a disabled/unprovisioned App as PASS.

## Added, not patched

- `board-config.ppma.json`: PPMA's workflows, branch line and self-deployment mapping. The
  upstream `board-config.json` is left untouched as the template default, so `dashboard/tests`
  keeps exercising upstream behaviour; every PPMA command passes `--settings` explicitly.
- `gsb/run_window.py`: PPMA's lane run window (patch 6 above); upstream has no equivalent module.
- `tests/test_run_window.py`: the tests for that module (its paging, the per-trigger bound, the
  refused and truncated slices, and the feeds each lane reads).
- `gsb/morning.py`, `tests/test_morning.py`, `tests/test_nightly_duplicate.py`: the morning
  brief (patches 8 and 16 above) and its tests;
  upstream has no equivalent.
- `gsb/daily_history.py`, `gsb/history_sync.py`, `backfill.py`: the local per-day store and the
  reads that fill it (patches 9 and 10 above).
- `tests/test_github.py`: the client's classification of a truncated response (patch 11 above).
- `gsb/collection_health.py` and `tests/test_collection_health.py`: collection credibility evidence
  and regressions (patch 13).
- `gsb/collectors.py`, `tests/test_person_lifecycle.py`: the per-person lifecycle table behind the
  PR/Issue tabs (patch 14).
- `gsb/ppma_e2e.py`, `tests/test_ppma_e2e.py`: read-only Nightly E2E execution/evidence matrix
  and strict offline negative tests (patch 15).
- `gsb/ci_pytest.py`, `tests/test_ci_pytest.py`: verified, scoped CI pytest case-count
  projection and its negative tests (patch 17).
- `tests/test_server_run.py`: the dispatch endpoint's guards, its two lane payloads, and the HTTP
  wrapper (patch 18).
- `README.md`: upstream's template README is replaced by PPMA's integration notes (how to run
  this copy, what stays private). `UPSTREAM.md` (this file) and `NOTICE` are new.

Everything else is upstream. Prefer fixing a defect upstream and re-vendoring over growing this
list.
