- 2026-10-22 — **A re-folded code report's omitted changes count once (#1213)**: `ppma_code.replay`
  counts an already-settled report's own `also_omitted` in its "left out of `also`" column and
  names urgent changes the cap left out next to the dropped ones, and a re-fold drops the lead
  settled report's stale `also_omitted` before setting its own.
