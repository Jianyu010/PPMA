# Issue #54 integration plan

Goal: the health suite's S1 and S2 run through the real memory, surface, action, gate,
calibration and commit path; the demo profile is review-ready. Inference may use clearly
identified hand-written south-port fixtures, as allowed by the existing demo plan. Director
beats never issue PPMA commands.

1. Memory kernel and surface policies (isolated hp-laptop workstream): ADR-0016–0019 types,
   lifecycle verbs, authority, pins, contradictions, lazy attention and timer intents.
2. South-port record/replay adapters (isolated hp-laptop workstream): requests and results,
   provenance, calibrated flags, deterministic cassette lookup and replayed dispatch artifacts.
3. Durable SQLite adapters (isolated hp-laptop workstream): existing storage ports, optimistic
   state commits, restart/replay, asynchronous I/O.
4. Root integration: generic typed intake/action plans inside Deliberation.run; memory reducer
   and surface maintenance; version-checked commit; SurfaceChangedTrigger and action cursor;
   committed timers and scheduler recovery; suite-guide config admission through commit.
5. Demo inference fixtures: state-dependent observations and proposed actions at south ports,
   using the guide and current memory/surface/manifests. No core domain modules or per-beat
   commands. Score proposed commands through decide, preserve provenance and distinguish
   fixture calibration declarations from empirical calibration.
6. Acceptance: real suite manifests and tool outcome loop; history-derived patterns and goals,
   third over-target meal query chain, scheduling/replanning and invitation consent/gate;
   anomaly wake-time hold, ignored ask, recurring bounded analysis, attention decay and
   evidence-based all-clear. Perturb history, participants and times to detect beat scripts.
7. Review: independent semantic audit, full make check and suite scenarios, repeated replay
   stability, docs and issue checklist. Keep #54 open until requirements are met. Consolidate
   implementation in a reviewable PR; do not merge or release tags automatically.

The demo confidence decision in #52 is already settled: calibrated decide recordings/fixtures
and pre-learned app thresholds. Outcome-based calibration learning is post-demo scope.

## Fixture workflow correction

The automated request-hash recording format is retained, but it is not the suite author format.
`docs/fixtures.md` and `examples/demo-fixtures.json` specify human-readable beat/trigger/input
selectors, tested through the existing replay ports. Proposal posted to #54 on 2026-10-11.

## Delegation interruption

Native collaborators hit account usage limits; subsequent HP jobs hit the gateway's spending cap.
Their partial pipeline work is being completed locally. This does not mark the scenario behavior
complete. SQLite review corrections reject naive timestamps and shield connection cleanup from
caller cancellation; focused regression suite passed 28 tests.
