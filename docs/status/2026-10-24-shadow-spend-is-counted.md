- 2026-10-24 — **A local shadow run's spend is now counted, and outlives the pair (#773)**:
  `ShadowCounts` reports the prompt and completion tokens the local legs spent
  (`local_input_tokens`, `local_output_tokens`) with `costed`/`uncosted` as the denominator, so a
  total is read as a floor rather than as an average over runs that silently reported nothing; all
  four are read back through `ShadowCoverage` on `GET /_local/routing/diagnostics`. The
  sum is accumulated when a run settles — necessarily after the reply it shadowed was answered, so
  it can never inflate that reply's accounting — and it survives the forgetting of its pair (a
  switch turned off, a full store, a day gone by), because the tokens are a fact about the machine
  and not a copy of the owner's words. A leg that failed is counted as unknown, not as free, and an
  engine reporting a negative count cannot refund the runs that did report. Local inference bills
  no API dollars, so these numbers say what a comparison cost the machine, never what routing
  saved; and nothing weighs the pairs yet, so no learning effect is claimed.
