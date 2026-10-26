- 2026-10-26 — **The board counts the real 30-day PR window and names Nightly failures (#1299)**:
  30-day merged/closed counts come from the search API's `total_count` (the list endpoint reached
  back one day), the median and P90 state their 500-row sample, the stale threshold is 7 days,
  authors show in the overview and kanban, `ci.latest_daily` carries the failing job and steps,
  the trend cards stop saying "history still backfilling" once the item rows are complete, and
  `dashboard/deploy/` hosts a read-only copy on the tier-1 box behind basic auth.
