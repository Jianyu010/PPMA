- 2026-10-24 — **The middle of the dial stops guessing and waits for a profile (#773 §10.3, §13,
  R13)**: the routing order treated "below 50" as "local first", so a dial of 20 sent the turn to
  the local engine before anything knew whether that engine was good enough — the midpoint rule
  §10.3 never states, taken from a clause about an equal-cost tie (`J_local == J_api`) and applied
  to the dial instead. §10.3 step 3 fixes only the two ends (`0` local first, `100` API first) and
  makes both of them one-failure switches; step 4 lets `1`–`99` prefer local *only* when a matching
  profile has evidence and the whole foreground-path cost is known, and otherwise says to start with
  the API and accumulate shadow. Neither half exists here (no profile store, §20 E04; no price
  version, §20 B14), so the order is now: `0` starts local, everything above it starts with the API.
  The middle is still a preference and not a veto — one availability failure still switches to the
  local engine, exactly as at `100` — and the default dial is untouched, so installs that never moved
  it behave as before. Free-text comparison and the profile arithmetic that would one day justify the
  middle are still open; this only stops the order from claiming evidence it does not have.
  Part of #773.
