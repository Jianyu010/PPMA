- 2026-10-27 — **#1001 a revoked grant can no longer escape the reconcile paths**: the previous
  slice turned a revoked grant on `gcal.add_block`/`gcal.move_block` into `Refused`, but the reads
  those handlers fall back to and the two recovery readers still raised a bare `AuthorizationError`
  (OpenCode review F3 on #1740). Now a lost insert response whose verification read is refused
  fails with "the created block could not be verified", a lost move response whose read-back is
  refused fails with "the move could not be verified", and `reconcile`/`reconcile_move` under a
  revoked grant return a `FAILED` outcome naming the interruption instead of aborting recovery with
  an exception. A refused read never becomes a second write: the move path still sends exactly one
  `PATCH`. Four offline tests use a grant that stops being accepted part-way through a command
  (`FlakyTokens`) and a fully revoked one at startup. Still no live Calendar and still no decline
  or stale-snapshot no-write path; those remain open on #1001.
