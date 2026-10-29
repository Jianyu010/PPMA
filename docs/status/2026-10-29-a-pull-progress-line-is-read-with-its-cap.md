- 2026-10-29 — **A pull's progress line is read with its cap, not checked after it (#2023)**:
  `_read_pull` refused a line longer than `MAX_LINE_BYTES` only once `readline()` had returned it,
  so the cap bounded what the reader accepted and not what it allocated: a daemon that never emits
  a newline, or one that emits a huge one, was fully buffered before the refusal. The reader now
  passes `MAX_LINE_BYTES + 1` to `readline`, which is the smallest read that can still prove a line
  is too long, and the check refuses at the same place. A test records the bound the reader asked
  for, so the unbounded read cannot come back quietly.
