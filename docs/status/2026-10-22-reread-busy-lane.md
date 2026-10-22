- 2026-10-22 — **A Read again behind live work keeps going (#1131)**: the re-read drain stops and
  hands claims back only when the background lane finishes nothing for `REREAD_WAVE_TIMEOUT`, not
  when its own wave waits behind live app events that keep finishing; `Lane.finished` counts
  settled items.
