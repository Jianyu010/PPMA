- 2026-10-21 — **Mission Workers are on by default and visible (#918)**: `PPMA_WORKERS` defaults
  to on (`off` runs every mission fresh, as before). `/_local/status` has a read-only `workers`
  block per space, present with zeros when no Worker exists: live counts by status, pending
  inputs, retired and archived today, compactions and resets by reason, routing by rule (each
  routed dispatch is counted in `workers/stats`), the delta track's length and size, how far the
  oldest live watermark trails, and the prompt-cache read/write tokens of `mission.run` calls
  (the tally now counts cache tokens per task). The soak report carries the block and prints a
  `workers` line. ADR-0041's eight steps under #910 are all in.
