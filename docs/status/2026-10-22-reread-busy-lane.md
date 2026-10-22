- 2026-10-22 — **A Read again behind live work keeps going (#1131)**: the re-read drain hands
  claims back when the background lane handles nothing for `REREAD_WAVE_TIMEOUT`, or when a wave
  finishes nothing for `REREAD_MAX_WINDOWS` windows in a row while a worker holds one of its
  re-reads; a wave none of whose re-reads a worker has taken waits its turn behind live app
  events. `Lane.handled` counts items handled without error and `Lane.queued` says whether an
  item still waits for a worker.
