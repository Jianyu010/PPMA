- 2026-10-22 — **The one-time `until` backfill is bounded (#1178)**: episodes already past their
  natural end leave one a minute instead of all at once; the migration checks its marker and its
  expiry (2026-11-30) before reading any entry; and the rule-10 exemption accepts only the
  migration's own Core actor and only an end still ahead.
