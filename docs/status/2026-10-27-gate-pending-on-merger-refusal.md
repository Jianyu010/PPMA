- 2026-10-27 — **A merger refusal now shows on the gate (#1670)**: when the merger will not take a
  PR whose head reads a green `merge-gate` (a tier-1 check running again, a stale relevance
  judgement, a finding that arrived after the gate went green), it posts `merge-gate: pending`
  with the reason as `merger: <why>`. It ignores its own pending when it reads the gate back, so
  an answered finding still lets the PR merge, and it posts one status per distinct reason so the
  15-minute sweep does not add one per run. The note goes only on a head the gate still calls
  green, of an open PR into `main` at the commit the run planned for (re-read at the write), so it
  can never hide a newer failure or outlive a push; a failed status write loses the note, not the
  run's other merges. The gate's own verdict is what the combined status must show: once a refusal
  clears, the automatic route posts its success again instead of skipping it as already posted, and
  a `ready` head — where only the human route posts the gate — is re-judged through `finish` for
  the same reason.
  The merge job now holds `statuses: write`, and `PPMA_MERGE_TOKEN` needs the same on commit
  statuses.
