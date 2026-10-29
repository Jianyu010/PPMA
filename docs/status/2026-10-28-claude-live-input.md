- 2026-10-28 — **A mission on Claude Code takes an input while it runs (part of #279)**: a
  mission ask that carries a live-input mailbox now starts the CLI with `--input-format
  stream-json` and keeps the session's input open, writing each input the Core authorizes as the
  next user message of the same session; the ask ends on the `result` that names the newest
  message written, so an answer to an earlier turn never cuts off an input that has not run yet.
  The mailbox ends with the session — its answer or the child's exit — and not with the child
  being reaped, so a delivery it refuses is one the Core keeps pending instead of one accepted for
  a turn that never comes; a turn answered inside the ask's bound is kept even when the child
  lingers past it; and a session that fails is retried with the input the failed one had already
  taken, while a re-ask of a completed session replays nothing, that input having already run.
  `mission_harness` and both bootstrap roster constructions declare the mailbox, and the roster
  forwards a delivery to the harness of the dispatch that is running. Codex and opencode have no
  streaming input: their dispatch refuses the message and the Core keeps it pending for the
  mission's next turn (ADR-0044 §6.2).
