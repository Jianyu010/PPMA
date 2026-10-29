- 2026-10-29 — **The board draws the weekly layer, and names its authoritative copy (#2015)**: the
  `weekly` lane is pinned in `dashboard/board-config.ppma.json` — the pin repeats the collector's
  default words so `Weekly proof`, `Weekly checkpoint` and `Weekly manual rollback` do not fall out
  of the lane when a configured kind replaces the defaults, and adds `^Cadence evidence` so the
  report-only commitment, whose name carries no `weekly`, is drawn at all.
  `tests/ci/test_dashboard_workflow.py` fails if the pin stops drawing one of the four, if a
  configured pattern other than those defaults matches no workflow, or if the pin drops a default
  word. `dashboard/README.md` and `docs/dashboard.md` describe the lane as configured and state
  which copy answers: the `ppma-ci-cn` team copy re-collects every 30 minutes and keeps the local
  history, so it is authoritative, while the daily `Dashboard` artifact is one snapshot with no
  stored history. No new lane kind, run or check.
