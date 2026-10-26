- 2026-10-26 — **Read-only workflow runners restored (#689, #1299, #988)**: the scheduled
  AI issue queue and Dashboard, plus manual Stage-A E2E inventory, use the existing non-privileged
  `ppma-ci-cn-hygiene` pool instead of billing-blocked hosted jobs. Scripts fetch trusted main
  by SHA over the GitHub API, without Git checkout; permissions stay read-only. The queue does not
  launch a coding agent, E2E stays manual, and privileged `ppma-gate`/Nightly behavior is unchanged.
  E2E coordinator remains blocked on physical runner hook deployment (#1396).
