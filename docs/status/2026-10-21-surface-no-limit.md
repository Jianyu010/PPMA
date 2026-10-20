- 2026-10-21 — **The surface has no size limit, only soft forces (#953)**: a trim names no size
  to reach and compresses as much as it can; the Core's own trim retires only situations past
  their `until`, never stalest-first to fit 90% of the threshold. The trigger moves: the base
  (64k) or what the last trim left plus 25% (`surface/size`), so a surface of lasting entries is
  no longer trimmed on every commit. Jurisdiction, burst, batch and intake framings resist new
  entries at 50% and 100% of the base (update, merge or supersede first; a "new:" reason at the
  last level); adding is never refused. Each proposal's basis records `size` with created/changed.
