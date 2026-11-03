- 2026-11-03 — **A timed-out dispatch hands the Core what the attempt observed (#2240)**: option 2
  of the three the owner named. When the worker's own wall-clock or deadline ends a dispatch, the
  `TIMED_OUT` proposal now carries the attempt's retained observations — engine, last phase and
  the tool call, result and failure counts — as one `PPMA observed: …` line in `evidence`, the
  structured field the reviewed result and the `ppma.mission_reported` payload already carry,
  instead of only a content-free `log` line. A harness that reports its own timeout in-band gets
  the same evidence beside whatever it returned, and both paths stage no artifact and offer no
  proposed change from a run that never finished, while a harness's own report, evidence and log
  stay as diagnosis the way `budget_exceeded` keeps them. The raised path has no report at all,
  and the Core still refuses every non-`COMPLETED` outcome, so unfinished or unverified work
  never reads as a completed result. An engine that reported no observation adds nothing rather
  than a borrowed zero. The engine's streamed artifacts and a partial report written before
  cancellation are option 3, which this change does not implement.
