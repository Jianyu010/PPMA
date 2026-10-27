- 2026-10-27 — **The live Weekly mission ask rides out a gateway 429 (Part of #1284)**: the live
  mission cases handed `AskHarness` the raw engine, bypassing `CallPolicyAgent`, so one csi-relay
  429 failed them in under a second. They now ask through the call policy (5 attempts, 5-30 s
  waits, 65 s at most, jitter kept inside the caps) behind `PPMA_LIVE_MAX_CALLS`. A 429's
  `Retry-After` reaches the policy as `TransientInferenceError.retry_after`; only a policy that
  sets `max_retry_after` (the mission one, 30 s) honours it, served agents are unchanged. The
  one-ask check counts answered asks (`real_mission_calls`), with `real_mission_attempts` beside
  it. Verdict reporting is unchanged.
