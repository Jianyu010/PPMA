- 2026-10-22 — **Review slots follow the gateway key's time of day (#1132)**: the key behind
  every OpenCode review on hp-laptop allows 10 parallel requests before 17:00 and 20 from 17:00
  (box local time, UTC+8). `REVIEW_SLOTS_SCHEDULE` (e.g. `00:00=4,17:00=10`) in an install's
  `settings.env` sets its slot count per window, read at every slot acquisition and capped by the
  key's window instead of a fixed 10; `slots/` ships 20 files and each acquisition logs
  `got review slot n of count`. A held slot is kept when the count drops at 00:00, so in-flight
  runs may briefly exceed the morning limit and rely on the 429 retry. PPMA's install runs
  `00:00=4,17:00=10`, novel_to_rpg's and tweakie's `00:00=2,17:00=4` (8 before 17:00, 18 after).
