- 2026-10-27 — **A merger refusal now shows on the gate (#1670)**: when the merger will not take a
  PR whose head reads a green `merge-gate` (a tier-1 check running again, a stale relevance
  judgement, a finding that arrived after the gate went green), it posts `merge-gate: pending`
  with the reason as `merger: <why>`. It ignores its own pending when it reads the gate back, so
  an answered finding still lets the PR merge, and it posts one status per distinct reason so the
  15-minute sweep does not add one per run.
