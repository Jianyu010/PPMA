- 2026-10-26 — **A cancelled duplicate night runs no live tests (#1325)**: the nightly's `live`
  job starts on `!cancelled()` instead of `always()`, so it still runs after a failed soak but not
  in a scheduled run the `night` guard cancelled as a duplicate, where it had run every live test
  against the model.
