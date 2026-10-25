- 2026-10-25 — **A frozen date in the suite no longer expires the day after (#773)**: the shadow
  pair tests draw every pair at one fixed moment, `NOW = 2026-10-24T09:00Z`, and built their
  stores with `ShadowPairs()`, whose clock is the wall clock and whose time-to-live is a day. So
  from 2026-10-25T09:00Z every pair a test offered was older than the window before anything read
  it, and 27 of that file's 38 tests went red on every run: a tree whose full gate had been green
  minutes earlier, with no product change between the two, and 7194 tests collected either way.
  The file now builds its stores through `_store()`, which reads the same frozen `NOW` unless a
  test passes the `Clock` it moves by hand, so the frozen dates cannot age out while the
  time-to-live is still tested by the tests that move the clock. Nothing under `src/ppma`
  changed: the store's default clock and its day are the product's, and only the fixture was
  reading the wrong one.
