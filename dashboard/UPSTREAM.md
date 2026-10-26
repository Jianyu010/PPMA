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

1. `publish.py`: `--repo` defaults to `Jianyu010/PPMA`; `board-config.json` is read as UTF-8.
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

## Added, not patched

- `board-config.ppma.json`: PPMA's workflows, branch line and self-deployment mapping. The
  upstream `board-config.json` is left untouched as the template default, so `dashboard/tests`
  keeps exercising upstream behaviour; every PPMA command passes `--settings` explicitly.
- `gsb/run_window.py`: PPMA's lane run window (patch 6 above); upstream has no equivalent module.
- `tests/test_run_window.py`: the tests for that module (its paging, the per-trigger bound, the
  refused and truncated slices, and the feeds each lane reads).
- `gsb/morning.py` and `tests/test_morning.py`: the morning brief (patch 8 above) and its tests;
  upstream has no equivalent.
- `README.md`: upstream's template README is replaced by PPMA's integration notes (how to run
  this copy, what stays private). `UPSTREAM.md` (this file) and `NOTICE` are new.

Everything else is upstream. Prefer fixing a defect upstream and re-vendoring over growing this
list.
