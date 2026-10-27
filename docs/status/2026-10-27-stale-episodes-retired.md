- 2026-10-27 — **Deterministic trim retires stale activity (#1279)**: an unheld situation episode
  with no live link, open work or future `until` leaves the surface after 30 days without new
  evidence, counted apart from overdue situations. A link to an entry that already left no longer
  pins it, and overdue situations retire first so the reference set is current; app-owned records
  still follow rule 10.
