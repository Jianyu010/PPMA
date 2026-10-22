- 2026-10-22 — **A transient 5xx no longer turns a PR's checks red (#1208)**: `GitHub.call`
  (`scripts/ci_gate.py`) retries an idempotent read GitHub answers with HTTP 500/502/503/504 —
  every `GET`, and a GraphQL `query`, never a `mutation` — three tries in all with a 1 s then
  2 s backoff. Writes (statuses, labels, comments, merges) and 4xx answers still raise at once,
  and a backoff that would pass the sweep's deadline raises `BudgetSpent` instead of sleeping
  past it.
