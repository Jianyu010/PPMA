- 2026-10-19 — **App events gate and extract before the ingest lock, one jurisdiction per burst
  (#859)**: a plain app event's gate and extract run before the space's ingest lock (spec §6.3a,
  ADR-0026 Amendment 3), and the ready events of a space — every one whose ledger `seq` is below
  the lowest still preparing, at most 8, in order — are judged by one `ingest.burst_jurisdiction`
  ask and one commit, which writes a decision naming every member as its trigger plus each
  member's progress record, so a restart owes nothing. A burst of one asks exactly today's
  `ingest.jurisdiction`; a permanent failure of a burst ask judges each member alone on today's
  path; noise from the gate is committed alone and never joins. The lock is unchanged (urgent
  work first) and user events never join a burst (#858's path is untouched); the background lane
  grows to 4 workers so app events prepare in parallel. Measured offline
  (DeepSeek-V4.1-Flash): 22.4 s vs 41.5 s for three events arriving together.
