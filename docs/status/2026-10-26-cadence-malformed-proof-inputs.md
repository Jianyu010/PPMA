# 2026-10-26 — Fail-closed malformed cadence proof inputs (#1284)

## Boundary

This change only hardens the disconnected report-only predicates in
`scripts/ci_cadence.py`, which do not call models, GitHub or releases.
Malformed external receipts, Nightly lists, decision objects, candidate pin
manifests and required matrix row containers now yield **BLOCKED**, rather
than raising shape/type exceptions. Unexpected unhashable mandatory-step
states (e.g. JSON arrays) are also BLOCKED, not interpreted as PASS.

A malformed Nightly entry blocks the *whole* proposed receipt set instead of
quietly filtering it out and selecting an older success. No successful older
receipt can override a corrupt latest observation.

The corresponding `tests/ci/test_ci_cadence.py` regressions use strictly
synthetic data and `socket.socket.connect` denial; no external requests,
real model calls or release actions. The existing valid synthetic positive
cases are preserved. A PASS from a disconnected predicate is **not**
evidence of an actual Weekly/biweekly run.

## Verification and authorization

Focused test command:
`python3 -m pytest -q tests/ci/test_ci_cadence.py`

The repository's full `make check`, PR Hygiene, OpenCode Review,
`merge-gate` and Gate Queue must be verified on the exact pushed HEAD.
Do not claim them as passed before completion or merge by hand.

Issue #1283 still lacks owner approval and #1288 still lacks a real
physical matrix and manual approval. This patch does not enable Weekly
automation, create/advance `weekly/*` or `latest-weekly-pass`, freeze a
real Tuesday candidate, or alter #527's release decisions. Keep #1284 OPEN.
