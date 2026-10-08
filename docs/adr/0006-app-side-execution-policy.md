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
