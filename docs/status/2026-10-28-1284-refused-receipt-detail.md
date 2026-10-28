- 2026-10-28 — **A refused scenario receipt says which field and bound it broke (#1284)**: an
  entrypoint's receipt that is not the reviewed shape leaves its row `BLOCKED` with the spend
  unaccounted, and the weekly artifact is the only place a developer reads why — but the reason
  was one fixed string, `incomplete or over-budget executable evidence`, so a lane that could not
  reach a checkpoint named no cause and the run had to be re-derived from the child's own log.
  The reason now keeps that prefix and adds the first check that failed: the receipt is not an
  object, its fields are not the reviewed four or five (a count when the field names are simply
  not that many), the step or predicate verdicts are not a boolean list or do not match the
  declared count, `hard_invariants` is not a boolean, `calls_used` is not an integer or is
  outside the case budget, `failure_code` accompanies passing hard invariants or is not one of
  the five allowlisted kinds, or the fake row claimed a call. Every detail is the runner's own
  wording, a count of ours, or one of the case's own declared numbers; the child's text is still
  never republished, and a wrong field set is reported by size rather than by name because the
  names are the child's to choose. An out-of-budget integer is echoed only while it reads as a
  call count, so a child cannot inflate the redacted artifact through it. Nothing about the
  verdict changes: a refused receipt is still `BLOCKED`, never a pass, and every
  `weekly_checkpoint`/`stable_release` field stays `NOT_AUTHORIZED`.
