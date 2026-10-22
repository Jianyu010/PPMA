- 2026-10-22 — **The newest `writable` report wins (#1123)**: once EventKit reports a calendar
  item `writable: true` again, the Commander reads it as changeable at its next wake, even while
  the background lane has not taken the report in yet: each wake applies the newest
  changeability report per item among the ledger's newest 1000 entries to the entries it reads,
  so it moves the original (`eventkit.move_block`) instead of adding a copy. Intake records when
  an entry's newest report happened (`changeable_at`) and ignores an older one it reaches later,
  in both directions.
