- 2026-10-24 — **A drawn shadow sample now runs, and stops with the switch (#773 §18, D3)**: the sampler could decide that a request the API was answering might also be asked of the local
  engine, but nothing took that decision, so the draw was dead code. The router now offers the
  pair to `ShadowPairs` after the API has answered, and only for the interactive reply: a
  command decision or a dispatch will need a rubric for "correct" that does not exist yet.
  The store runs the local leg as its own task on the frozen request, so the owner's reply
  never waits for a comparison; a request arriving while one shadow runs is skipped and
  counted rather than queued; one request id never becomes two pairs; and the store is
  bounded (200 pairs, a day, in memory only) and logs ids and task names, never the words.
  A local failure is kept as a failure, not as an empty answer, so a broken model cannot
  teach what silence would. Turning the switch off, detaching the engine, or deleting the
  model cancels the run in flight and drops the pairs, which is what §8.2's "stopping local
  stops its shadow work" requires. A request without a stable id is not shadowed at all,
  because a pair that cannot be deduplicated would weigh twice in any average built from it.
  The comparison itself is still missing: pairs accumulate and nothing scores them, so an
  instalment can still not claim that shadow learning improves its routing.
