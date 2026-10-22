# Implementation plans

One file per plan: `YYYY-MM-DD-<topic>.md`. A plan turns a spec in `docs/specs/` into ordered,
checkable steps. Mark steps done as they land; link the PRs.

Plans dated before 2026-10-16 describe the legacy Deliberation pipeline, its memory kernel and the
hand-written fixture take, removed with #278 (S1–S3); they are kept as history. The Core that runs
is `2026-10-16-core-v0-implementation.md`.

## Index

| Plan | What |
|---|---|
| [2026-10-09-route-a-health-demo.md](2026-10-09-route-a-health-demo.md) | **North star:** Route A health demo, Scenario 1 + Scenario 2 as the goal (identical copy in `ppma-health-suite`) |
| [2026-10-09-phase2-fake-backend.md](2026-10-09-phase2-fake-backend.md) | Phase 2: the fake backend serving contract v0 |
| [2026-10-16-core-v0-implementation.md](2026-10-16-core-v0-implementation.md) | The Epistemic Core v0: module layout, record shapes, the facade's rules and the deviations from the spec (#281) |
| [2026-10-16-main-swap.md](2026-10-16-main-swap.md) | `route-a/real-model` becomes `main`; the fixture-only backend is stripped in ordered PRs (#278) |
| [2026-10-19-jiuwenswarm-a2a-integration.md](2026-10-19-jiuwenswarm-a2a-integration.md) | Proposed #807: JiuwenSwarm A2A/Harness scope, security prerequisites, rollout stages and acceptance tests; **not** an implemented backend |
| [2026-10-22-xdist-ab-814.md](2026-10-22-xdist-ab-814.md) | #814 P1: the measured 1-vs-2-worker xdist trial, its validity gates and the adoption rule |
