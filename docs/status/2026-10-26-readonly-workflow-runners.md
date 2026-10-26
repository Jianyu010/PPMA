- 2026-10-26 — **Read-only workflow runners restored (#689, #1299, #988)**: the scheduled
  AI issue queue and Dashboard, plus manual Stage-A E2E inventory, use the main-only
  `ppma-gate` hook instead of billing-blocked hosted jobs. Scripts fetch trusted
  code by SHA over the GitHub API without Git checkout; permissions stay read-only.
  The queue does not launch a coding agent, E2E stays manual, and CI/review/Nightly
  execution policies are unchanged. Owner must deploy the updated hook on
  hp-laptop after merge; that also unblocks E2E coordinator (#1396).
