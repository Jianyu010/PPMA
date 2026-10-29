- 2026-10-29 — **A background local pass cannot outlast the window the owner configured (#2033)**:
  `local_wait` built its background figure from the caller's `budget.max_seconds` first and only
  then applied the `min` against it, so the cap it meant to enforce compared a number with
  itself: a 600 s budget against a 300 s window returned 600 s and held the runtime — and the
  owner's card, which reports that wait — for twice the time configured. The owner's figure is now
  the base, 300 s when unset, and the caller's budget can only shorten it. Interactive waits are
  unchanged, they were already bounded by their own setting.
