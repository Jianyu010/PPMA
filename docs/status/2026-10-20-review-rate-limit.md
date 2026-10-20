- 2026-10-20 — **Concurrent OpenCode reviews queue instead of failing (#927)**: each `opencode run`
  takes one of `REVIEW_SLOTS` (6) host-wide slots on hp-laptop (flock on
  `~/opencode-review/slots/<n>`), so reviews stay under the gateway key's 10 parallel requests.
  A 429 waits (until a near "Limit resets at", else backs off) and retries without spending an
  attempt, for at most `REVIEW_RATE_LIMIT_WAIT` (900 s). A review that still cannot run posts
  nothing and succeeds with a "not run yet" warning, so `merge-gate` reads "no OpenCode review of
  this commit yet", and the 15-minute sweep re-runs that review run 10 minutes after it ended (up
  to attempt 3; the Gate queue's auto job now has `actions: write`).
