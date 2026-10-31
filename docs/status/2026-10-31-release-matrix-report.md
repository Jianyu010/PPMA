- 2026-10-31 — **The release run keeps its matrix verdict as report-only evidence (#1288)**:
  a new report-only step (`scripts/ci_release_report.py`) evaluates the same authenticated
  evidence seam `prepare`/`publish` use — the frozen candidate, the #988 receipts and the
  owner's §6 sign-off — and uploads `release-matrix-<sha>-<run_id>-<attempt>` (retention 365
  days). Every document carries `report_only: true` and `release_allowed: false`, no release
  decision reads it, and a missing or unauthenticated candidate is written as `BLOCKED` rather
  than invented. The job now fetches the writer too (`ci_release_report.py`), and
  `tests/ci/test_ci_release_fetch.py` walks the import closure of every `python -m scripts.*`
  command the workflow runs, so a new transitive import cannot silently break the next release
  run (the six-file list that `#2168` fixed stays covered by the same test). The issue stays
  open: the candidate still needs real receipts and the owner's sign-off, and #1283 owns any
  matrix gate.
