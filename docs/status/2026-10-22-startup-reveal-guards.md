- 2026-10-22 — **The startup reveal waits out stray failures and quits (#1161)**: only a main-frame
  load failure that is not a cancellation (-3) reveals the home window early, and a reveal while
  quitting or after a failed start clears itself without showing or focusing anything.
