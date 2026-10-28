- 2026-10-28 — **A running mission can be handed a live input when its engine takes one
  (part of #279)**: the harness port declares a live-input mailbox (`LiveInput`, `deliver`,
  `live_input_of`) that a harness opts into, and the checkout wrapper forwards it untouched; the
  Host resolves a Core-authorized event's committed content and hands it to that mailbox while
  the attempt runs, refusing an input whose content is no longer committed instead of inventing
  it, and offers the executor as the injector only when the deployment's harness declares the
  capability. The Core now declares `inject` in a new task's capabilities from what the wired
  harness reports (`mission_live_input`), never by inference, so an engine without the mailbox
  keeps every event pending for its next authorized turn (ADR-0044 §6.2). Engines still need
  their own `deliver`; the Claude Code adapter's streaming input is the next slice.
