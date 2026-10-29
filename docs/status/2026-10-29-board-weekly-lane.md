- 2026-10-29 — **The board draws its weekly cadence lane, and says which copy is authoritative
  (#2015)**: `dashboard/board-config.ppma.json` now pins the `weekly` kind with the collector's
  default `weekly` word plus `cadence evidence`. The default word is repeated on purpose — a
  configured lane key replaces the collector's defaults for that kind instead of extending them, so
  pinning only the new name would have taken `Weekly proof`, `Weekly checkpoint` and `Weekly manual
  rollback` off the calendar. `Cadence evidence (report-only)` is pinned because its name carries no
  `weekly`, and it is the one periodic job whose silence would otherwise leave no trace anywhere.
  `tests/ci/test_dashboard_workflow.py` fails if any of the four names stops matching the pin, and
  if the pin drops the default word. `docs/dashboard.md` also records which copy to read: the
  `ppma-ci-cn` team copy re-collects every 30 minutes, while the `Dashboard` workflow's artifact is
  a once-a-day snapshot retained for 30 days, and both read the same config, so a workflow outside
  the lanes is missing from both. No lane kind, collector or gate behaviour changes.
