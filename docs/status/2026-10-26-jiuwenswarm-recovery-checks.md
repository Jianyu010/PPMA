- 2026-10-26 — **What is now true (#807)**: the two acceptance cases that need the deployment are
  executable checks rather than prose. `tests/live/test_live_jiuwenswarm_recovery.py` measures a
  gateway restart (the same context and task id are read again) and a sentinel effect (the
  deployment's own command reports `absent`/`present` after an ask that would write). Each writes a
  closed-set report in `jiuwenswarm_live_report` whose every field is a token — no prompt, no id, no
  endpoint — and the offline tests refuse any other field. Measured on the pinned v0.2.7 deployment:
  the write ask was answered and denied by `tools.bash|file_guard:defaults` with the sentinel still
  `absent`, and after a restart the task was `empty` from its listing, a remote error from `GetTask`,
  and the send in flight ended in a transport error — in-memory tasks leave nothing to reconcile.
