# Phase 2 — Fake backend, conformance, contract release path

- Date: 2026-10-09
- Spec: `docs/specs/2026-10-08-day0-foundation-design.md` §3 Phase 2
- Depends on: Phase 1b (contract v0 models + routes, gateway and persistence ports)
- Status: **done 2026-10-09** except command-expiry timers (step 6), carried forward.

## Goal

`ppma serve --profile fake` runs a backend that honors north contract v0 end to end on fake
adapters and in-memory storage, so app repos can develop against it; the conformance suite v0
runs against it in CI; the contract has a release path. The fake backend has **real
architecture with toy reasoning**: every message takes the production path
(API → Runtime → Epistemic Core → commit), only the reasoning is a deterministic rule set.
Nothing built here is throwaway.

## Design decisions

1. **Ingress goes through commit.** API validates → `runtime.Doorbell.ingest()` →
   `epistemic.commit.Committer.record(message)` (ledger append, dedupe on id) → non-duplicates
   become `Trigger.Event` on the `background` lane. The Runtime never holds a write port.
2. **Core handles, Runtime executes.** A lane worker calls
   `epistemic.Core.handle(trigger, profile) -> ActivationDecision`. The Core runs
   `Deliberation.run(trigger, profile)`, commits accepted deltas and records issued commands
   (with provenance and calibrated confidence) through `Committer`, then returns the decision.
   The Runtime executes the lifecycle: delivery, command expiry, queueing jobs.
3. **Delivery is a ledger read.** `/stream` follows the ledger from the client's cursor
   (`Last-Event-ID` = ledger seq) and yields PPMA-originated messages whose `target` is the
   app, or that have no target. No separate outbox.
4. **State layout** (StateStore keys, per space): `memory/<view>/statements/<id>`,
   `jobs/<job_id>`, `decisions/<decision_id>`, `policy/<app>/<tool>` (mirror of the app's
   table, from `policy.changed`), `calibration/labels/<command_id>`. App manifests are global:
   they live in the reserved space `_ppma` under `apps/<app>/manifest`.
5. **Fake Deliberation rules** (`profile=fake`), deterministic:
   - `user.correction` → UPDATE_STATE: add a statement to `about_me` (origin `user`,
     confidence 1.0) → `ppma.memory_updated` event.
   - `user.request` → ISSUE_COMMAND `ui.notify` to the source app acknowledging the request;
     if the text starts with `explore:` → START_JOB on the fake harness → when the result is
     accepted → ISSUE_COMMAND `ui.deliver_brief`.
   - `command.outcome` → UPDATE_STATE: store the calibration label. `policy.changed` →
     UPDATE_STATE: policy mirror. Any other event → NOOP (recorded only).
   - converse → stream the fake generator's deltas, then `converse.done{decision_id}`; the
     user turn and reply are recorded as ledger events (ADR-0009), type `converse.turn`.
6. **Calibration.** `epistemic.calibration.Calibrator` is applied to every outgoing command.
   v0 ships `FixedCalibrator` (fake profile) and passes calibrated sources through; raw
   (`calibrated=False`) confidence is never emitted (invariant 10).
7. **Auth (v0, dev only).** Bearer token required on every route; the fake profile accepts any
   non-empty token; missing/empty → 401 `ErrorResponse`.
8. **Dependencies.** `fastapi` and `uvicorn` become runtime dependencies of `ppma` (ADR-0002).
   SSE is written with Starlette's `StreamingResponse` (no extra library). Async tests use
   AnyIO's pytest plugin (already installed with Starlette). Lockfile changes are made by the
   architect (the build box cannot run `uv lock`).

## Steps

Parallel where marked ∥. Each step is one PR.

| # | Step | Depends on | PR |
|---|---|---|---|
| 1 ∥ | Fake gateway adapters: `adapters/models/fake.py`, `adapters/harnesses/fake.py` | 1b gateway ports | #10 |
| 2 ∥ | In-memory storage adapters `adapters/storage/memory.py` + reusable port test kit `tests/persistence/kit.py` | 1b persistence ports | #14 |
| 3 ∥ | Conformance suite v0 (black-box, httpx): manifest, messages, stream resume, commands rejected, dedupe, auth, reads | 1b contract | #19 |
| 4 ∥ | Contract release path: TS SDK generation, `release-contracts.yml` (tag `contracts-vX.Y.Z`), oasdiff breaking gate vs last tag (skips when no tag), Dependabot | 1b contract | #17 |
| 5 | Epistemic Core: `Trigger`, `Profile`, `ActivationDecision`, `Committer`, `Calibrator`, `Deliberation` (fake rules), `Core.handle`, view readers | 1, 2 | #7, #15, #18, #24 |
| 6 | Runtime: `Doorbell`, lanes, delivery filter, command expiry; Agent Module sandbox/worker | 5 | #11, #24 (expiry timers not done) |
| 7 | API app (route mounting by `operation_id`, SSE, auth, error mapping), `bootstrap` profiles, `ppma serve --profile fake` | 6 | #25 |
| 8 | CI: start the fake backend and run the conformance suite in `make check` | 3, 7 | #26 |

## Done when

- `uv run ppma serve --profile fake` serves all nine routes; the conformance suite passes
  against it locally and in CI.
- Walkthrough: PUT a manifest → POST `user.request` → the command appears on `/stream` →
  POST its `command.outcome` → `explain` returns the decision's rationale and basis.
- AGENTS.md §2 Status and `docs/architecture.md` describe what exists.
