- 2026-10-29 — **A local stream that never starts now fails its test instead of hanging CI
  (#2025)**: `test_cancellation_closes_the_local_stream_and_clears_busy_speed` awaited the
  response stream's `started` event with no bound, so any client change that kept the iterator
  from being entered waited until the job's own timeout and reported nothing useful — a hang
  rather than a red test. The wait is bounded at one second and reports "the client never started
  reading the response stream", cancelling the task under test so the failure leaves nothing
  running behind it.
