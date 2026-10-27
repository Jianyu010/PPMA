- 2026-10-27 — **The live Weekly mission ask rides out a gateway 429 (Part of #1284)**: the live
  mission cases handed `AskHarness` the raw engine, bypassing `CallPolicyAgent`, so one csi-relay
  429 failed them in under a second. They now ask through the call policy (5 attempts, 5-30 s
  waits, up to 65 s, +25 % jitter). A 429's `Retry-After` reaches the policy as
  `TransientInferenceError.retry_after` and lifts the wait, capped by `CallPolicy.max_retry_after`
  (30 s). The one-ask check counts answered asks (`len(counter.requests) == 1`); attempts are
  bounded by `max_attempts`. Verdict reporting is unchanged.
