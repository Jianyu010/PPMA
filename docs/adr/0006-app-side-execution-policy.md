# ADR-0006: Execution policy applied by apps; PPMA emits calibrated confidence

- Status: Accepted
- Date: 2026-10-08

## Context
Whether a command auto-executes or asks first depends on the user, the app, and the specific
action (e.g. calendar *add* at low confidence is fine, *delete* needs high confidence;
"correct my handwriting against the textbook" should always ask). These preferences should
self-adjust from observed behavior.

## Decision
- PPMA emits commands with **calibrated** confidence = P(command correct as issued).
  Uncalibrated sources (raw LLM self-report) are calibrated inside PPMA before emission, using
  `command.outcome` events as labels.
- Apps hold a policy table per (space, app, tool): `threshold`, `always_ask`, `pinned`, `origin`.
  Auto-execute iff confidence ≥ threshold, not `always_ask`, and the tool is not
  `requires_confirmation`. Otherwise ask.
- Defaults come from the manifest. PPMA learns and pushes updates with `policy.set_threshold`
  (itself a command, subject to policy). Users edit in-app → `policy.changed` event.
- User-pinned entries are never changed by PPMA. `requires_confirmation` is a hard floor.
- One tool per effect (add vs delete are separate tools) so thresholds key on tool name.

## Consequences
- Thresholds stay meaningful across Route A → B swaps only if calibration holds; calibration
  quality is a tracked metric.
- Every command must produce an outcome, including `path: auto|asked` — this is the data flywheel.

## Amendment 1 (2026-10-22, PPMA#1033)

**Why.** The old suite kept "PPMA never sends mail without asking" in its demo docs and its
`mail.send` manifest, and nothing in PPMA enforced it once the suite was retired (#1028). An app
that forgot `requires_confirmation` on a send tool, or a learned threshold, could auto-send in
the user's name. `external` cannot carry the rule: connectors use it for upstream writes that
reach no one else (a private draft review comment, a claim), which should stay
threshold-routed.

1. **A new effect, `send`:** a message to other people in the user's name (mail, chat, a public
   post). Additive under ADR-0024. An SDK that does not know it reads it as always-ask.
2. **`send` is a hard floor.** `should_auto_execute` returns false for it whatever the
   confidence and the entry: learned (`policy.set_threshold`) or user-pinned. The user approves
   each send. Changing that would need a superseding decision, not a policy row.
3. `external` is unchanged: auto-execute iff confidence ≥ threshold and nothing else forbids it.
   ADR-0045 (#1031) sets per-effect defaults on top of this floor.
