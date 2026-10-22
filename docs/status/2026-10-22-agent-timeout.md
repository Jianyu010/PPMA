- 2026-10-22 — **A slow model can be given a longer per-ask limit (#564)**: `--agent-timeout`
  sets the wall bound of every ask that names none (120 s when unset), through the call policy
  rather than each task's budget, so a dispatch envelope keeps its own bound. `AskBudget` now
  leaves `max_seconds` unset by default, and the adapters fall back to 120 s only when no call
  policy applies. `PPMA_LLM_TIMEOUT` stays the transport timeout; `build_llm_client` raises it
  when the configured ask limit is longer, so the transport never cuts an ask first. The soak and
  `nightly.yml` pass `SOAK_LLM_TIMEOUT` as `--agent-timeout`, and the night's summary records the
  limit. Tests show a configured limit replacing an unset bound, a task's own bound surviving, a
  deadline still winning, and the CLI flag reaching `build`.
