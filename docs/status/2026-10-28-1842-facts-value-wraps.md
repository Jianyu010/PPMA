- 2026-10-28 — **A settings facts value wraps instead of widening the sheet (#1842)**: the shared
  `.facts` value rule breaks anywhere, so the profiler's one-token log path — and the Apps
  detail's app list — folds inside its cell. The only wrapping rule used to be
  `.about .facts dd`, which no other `dl.facts` page matched, and a `1fr` column takes an
  unbreakable value's min-content width as its minimum, so the row ran past the sheet's edge and
  gave the whole settings sheet a horizontal scrollbar: 43px in the desktop shell's 1100×780
  window, 125px at 900px wide.
