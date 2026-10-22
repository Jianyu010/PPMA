- 2026-10-22 — **A code report says how many folded changes it left out (#1160)**: a report's
  `also` list keeps the newest 20 folded changes and now carries `also_omitted` (declared in the
  manifest) counting the older ones, and `ppma_code.replay` counts the omitted ones in its totals.
