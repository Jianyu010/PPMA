- 2026-10-28 — **A mission on Claude Code takes an input while it runs (part of #279)**: a
  mission ask that carries a live-input mailbox now starts the CLI with `--input-format
  stream-json` and keeps the session's input open, writing each input the Core authorizes as the
  next user message of the same session; the ask ends on the `result` that names the newest
  message written, so an answer to an earlier turn never cuts off an input that has not run yet.
  `mission_harness` and both bootstrap roster constructions declare the mailbox, and the roster
  forwards a delivery to the harness of the dispatch that is running. Codex and opencode have no
  streaming input: their dispatch refuses the message and the Core keeps it pending for the
  mission's next turn (ADR-0044 §6.2).
