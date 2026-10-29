- 2026-10-29 — **A release week's Tuesday now runs the biweekly tier, still report-only
  (#1284, #1283 D11)**: the two cadences share the one Tuesday lane instead of needing a second
  workflow. A new `tier` job runs first in `cadence-evidence.yml` and
  `scripts/ci_cadence_week.py` classifies the run from its own `created_at` (the most recent
  Tuesday 15:00 UTC within 36 hours, so the 4h58m delay #1284 measured on 2026-10-27 still runs
  the tier it was scheduled for; a manual dispatch stays weekly, because only the scheduled run
  was anchored to that Tuesday). The checkpoint observer reads the same `event`, so the lane and
  the observer never disagree about which tier a run executed. Interval weeks run
  `--tier weekly` as before; the Tuesday before a release Friday (`2026-10-23` + 14 days) runs
  `--tier biweekly` through the same scenario runner, soak and live lanes. Nothing else moves:
  both tiers stay `state: BLOCKED` report-only, no candidate is frozen, no tag is written, no
  release is authorized, and an unknown tier stops the lane instead of defaulting to one.
  `weekly-checkpoint.yml` now reports `SKIPPED` ("biweekly week: no weekly checkpoint is due") and
  stays green on such a Tuesday instead of failing to authenticate a Weekly proof that does not
  exist, so no `weekly-YYYY-MM-DD` tag is created that week. First biweekly week: 2026-11-03,
  release Friday 2026-11-06.
