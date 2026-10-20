- 2026-10-21 — **The Worker lifecycle retires and archives (#917)**: with `PPMA_WORKERS=on`,
  the commit that closes a Worker's work (a goal or commitment entry retired or reached, an
  `app.holder` report closing the commitment its `work` URI names) retires it: a `worker`
  skeleton node keeps its key, status, handoff note, verdicts, partition and missions, and the
  live record with its transcript is deleted, so it holds no delta back. A retirement that
  falls due while a mission runs is owed to its review, which retires it and hands its pending
  inputs back to the Commander as a wake. A Worker with no input for 7 days
  (`PPMA_WORKERS_IDLE_DAYS`, a committed `worker_idle` timer reconciled after a restart) is
  archived with its whole record on the node, and revives by its exact key — compacted in the
  same partition, reset into another. At most 512 live Workers per space
  (`PPMA_WORKERS_CAP`); over the cap the longest idle is archived, ties by fewest missions,
  never a running or pending one. A Worker still `running` a dispatch whose record is final
  (its review commit cut off by a restart) is settled once on start, its next mission resumed.
  `workers/stats` counts retirements and archives by UTC date.
