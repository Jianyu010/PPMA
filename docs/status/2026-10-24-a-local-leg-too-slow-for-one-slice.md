- 2026-10-24 — **A local leg too slow for one slice no longer gets one (#773 §20 B12)**: §10.3
  step 2 filters candidates before the dial picks a first target, and the deadline was the filter
  this build did not read. `latency.py` now records how long each foreground local send actually
  took, and the router drops the local candidate when the nearest-rank p95 of those sends exceeds
  one attempt's slice — so the API answers at once instead of the owner waiting out a slice and
  then switching. The window is bounded, a minimum sample count keeps one slow answer (or a fresh
  install) from filtering anything, the comparison is strict, and the refusal is counted as a new
  switch reason, `too-slow`, beside `too-large`. Memory pressure is still not observed: this build
  reads no RAM or swap figure, so nothing claims to notice it. Part of #773.
