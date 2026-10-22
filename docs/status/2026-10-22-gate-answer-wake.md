- 2026-10-22 — **An answer posted in the conversation wakes the gate at once (#943)**: every open
  OpenCode finding, thread or not, can now be answered with a PR conversation comment starting
  `F2: <fix or reason>`, and that comment's `issue_comment` event re-evaluates `merge-gate`
  directly (ADR-0021 Amendment 9); an inline reply or a resolved thread is still accepted but
  waits for the 15-minute sweep. The gate's pending status now names that route inside its
  140-character limit, so the instruction an author reads first no longer sends them to the slow
  path (observed on #921).
