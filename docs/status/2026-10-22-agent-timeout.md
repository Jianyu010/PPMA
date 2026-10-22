- 2026-10-22 — **A slow model can be given a longer per-ask limit (#564)**: `--agent-timeout`
  sets the wall bound of every ask that names none (120 s when unset), through the call policy
  rather than each task's budget, so a dispatch envelope keeps its own bound. `AskBudget` now
  leaves `max_seconds` unset by default, and the adapters fall back to 120 s only when no call
  policy applies. `PPMA_LLM_TIMEOUT` stays the transport timeout; `build_llm_client` raises it
  when the configured ask limit is longer, so the transport never cuts an ask first. The soak and
  both nightly jobs pass `SOAK_LLM_TIMEOUT`: the soak as `--agent-timeout` (whose stall guard now
  follows the limit instead of staying at 600 s), the live tests as `PPMA_AGENT_TIMEOUT`, and each
  summary records the limit. The soak's phase and drain guards follow the limit too, and both
  nightly job caps are derived from it — every guarded unit the job runs, not one (soak: both
  phases' phase and drain; live: every test's outer waits) plus setup — so a slow night fails its
  own guard with a report instead of being cancelled by GitHub first. Tests show a configured
  limit replacing an unset bound, a task's
  own bound surviving, a deadline still winning, the CLI flag reaching `build`, the derived bounds
  and job caps at 120 s and 600 s, and infinite or non-positive values refused.
