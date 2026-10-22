- 2026-10-22 — **A Read again behind live work keeps going (#1131)**: the re-read drain hands
  claims back when the background lane handles nothing for `REREAD_WAVE_TIMEOUT`, or when its own
  wave finishes nothing for `REREAD_MAX_WINDOWS` windows in a row, not after one window spent
  queued behind live app events; `Lane.handled` counts items handled without error.
