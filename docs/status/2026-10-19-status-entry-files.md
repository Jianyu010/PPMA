- 2026-10-19 — **Status entries are files (#809)**: a PR records its status entry as a new file
  `docs/status/YYYY-MM-DD-<slug>.md` (one bullet, `docs/status/README.md`), never by editing
  AGENTS.md §2, so parallel PRs no longer conflict after every merge. The nightly
  `scripts/ci_status_summary.py` folds the files (and any dated entry still in §2) into §2's
  summary, moves them to `docs/status-log.md` and deletes them.
