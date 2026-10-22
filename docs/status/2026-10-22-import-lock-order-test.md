- 2026-10-22 — **The import lock-order test is synchronized, not timed (#1191)**:
  `test_a_finish_that_gets_the_lock_first_still_closes_the_session` no longer delays
  `import.started` with an `asyncio.sleep` to let `import.finished` take the ingest lock first;
  the start now waits on an `asyncio.Event` that the finish sets once it holds the lock (set from
  a wrapped `Imports.finished`, which `EpistemicCore._event` calls under the lock), so a loaded
  CI runner can no longer let the start slip in first and lose the `LATE_OPEN` rationale.
