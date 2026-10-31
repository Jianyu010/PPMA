- 2026-10-31 — **The prompt-cache card's arithmetic is pinned offline (#1959)**: the dashboard's
  artifact parser test recomputes the issue's card from its raw counters — 16 asks, 67,280 input
  tokens and 20,096 provider-reported cache reads give 47,184 misses and a 0.2987 hit ratio (shown
  as 29.9%) — so the figure cannot drift with a report's own labels.
