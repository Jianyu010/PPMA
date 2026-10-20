- 2026-10-20 — **The layered delta track (#912)**: with `PPMA_WORKERS=on` and a live Worker,
  `Committer.apply` adds one `workers/track/<version>` record per commit that changes the
  external surface, in the same transaction: the change-stating text, the trigger, the entry ids
  and their sources (rule 13 resolves labels per ask). Reinforcement writes nothing; the same
  commit prunes what every live Worker's watermark is past. Off by default; no Worker exists yet.
