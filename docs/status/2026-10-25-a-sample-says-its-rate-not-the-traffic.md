- 2026-10-25 — **A shadow sample says the rate it was drawn at (#773)**: §18.3 asks the report to
  carry the sampling ratio beside the share, and §20 H09 asks it not to pass a sample of the hard
  asks off as a share of all traffic. Every pair already carried the rate the sampler answered at
  the draw and the window it answered in; nothing published either. `GET
  /_local/routing/diagnostics` now reports, per profile, `draw_rates` — one `(rate, window, count)`
  per rate that row was actually drawn under, highest first, warmup and steady kept apart because
  a warmup rate and a steady rate are two stages of one sampler — and `unrated`, the cases whose
  own record cannot state a rate at all (a zero chance, or above one), counted rather than
  dropped so a sample cannot lose the pairs it cannot explain. The share is *not* scaled by the
  rate: weighting a sample by its draw chance would turn it into an estimate of traffic from a
  sample that only holds the asks the API answered first, which is the extrapolation §18.3's last
  paragraph refuses, and no rate can put back the easy asks nobody sampled. A share of traffic
  quality therefore still needs a local-first audit sample, which this build does not take; the
  report now says what the numbers came from instead of leaving a reader to assume it.
