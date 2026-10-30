- 2026-10-30 — **A harness trust refusal names the task it refused (#2123)**: `ClearedHarness`
  raised its `NotClearedError` with `task=None`, where the agent boundary (`ClearedAgent`) names
  the refused ask. A dispatch is always `mission.run` at the harness boundary, so that constant is
  recorded — and named in the message like the agent's — which restores the refusals to a consumer
  that groups them by task (#530) and to the home screen that tells the owner what was set aside.
  The message still names no dispatch identity and no label the engine was not cleared for, which
  the privacy test beside it keeps.
