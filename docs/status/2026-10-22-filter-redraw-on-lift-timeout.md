- 2026-10-22 — **A timed-out filter lift lets go of the section at once (#1225)**: `lift()` in
  `filters.js` now redraws right after its bound clears `busy`, before the forced re-read, so a
  hanging re-read no longer keeps the buttons disabled with "Stopping…" or hides the timeout
  message for up to the read bound.
