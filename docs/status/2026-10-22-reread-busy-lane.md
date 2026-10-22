- 2026-10-22 — **A Read again behind live work keeps going (#1131)**: the re-read drain hands
  claims back when the background lane handles nothing for `REREAD_WAVE_TIMEOUT`, or when a wave
  workers have taken finishes nothing for `REREAD_MAX_WINDOWS` windows in a row; a wave still
  queued behind live app events waits its turn. `Lane.handled` counts items handled without error
  and `Lane.queued` says whether an item still waits for a worker.
