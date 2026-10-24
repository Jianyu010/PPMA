- 2026-10-24 — **Skipping the local install still leaves a complete flow (#773 §20 D01)**: the
  API-only promise was tested as a *state* (routing ready with local `not_installed`) and is now
  also driven as a *flow* through the composed chain. From a fresh install with the dial at its
  local-first end, one reply is asked and answered by the API — one call, no weights pulled, no
  synthetic probe, no install job and not even a job file written — so a preference that finds no
  local engine answers from the other end instead of fetching one. The counters deliberately do not
  invent a choice: routing counts asks *between two targets*, so an API-only install reports no
  routed ask, no switch and no failure, and the shadow store names its own reason for drawing no
  pair (`no-local`) rather than leaving "no pairs" unexplained.
