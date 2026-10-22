- 2026-10-22 — **The one-time `until` backfill is bounded (#1178)**: episodes already past their
  natural end leave one a minute instead of all at once; the migration checks its marker before
  reading any entry; and the rule-10 exemption accepts only the one fixed migration actor
  (`primitives.BACKFILL_ACTOR`) and only an end still ahead.
