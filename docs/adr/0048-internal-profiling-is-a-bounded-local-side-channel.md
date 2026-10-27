# ADR-0048: Internal profiling is a bounded local side channel, off by default

- Status: Proposed
- Date: 2026-10-27
- Issue: #1530
- Design input: `2026-10-27_PPMA_Issue1530_内部Profiler_设计交接文档.md`
- Spec: `docs/specs/internal-profiling.md`; gate: `docs/specs/internal-profiling-benchmark.md`

## Context

PPMA's execution is a tree of stages across four components: a doorbell trigger enters a Runtime
lane, the Epistemic Core handles it (gate → extract → jurisdiction → intake → commit, then a
Commander wake that asks a model and commits a decision), and a dispatch or a mission may run a
harness in a sandbox. When a run is slow or expensive there is no local way to answer "which
stage took the time, and which real model call spent those tokens?". The ordinary log says what
was decided, never how long it took; `UsageTally` keeps running totals for budgets, which are
*process* totals and cannot be attributed to one trigger.

Three temptations were rejected on the way to this decision:

1. **Diff the global tallies.** `after - before` around a call is cheap and wrong: concurrent work
   moves the same counters, retries re-enter, and a replay writes nothing, so the difference
   attributes another run's tokens to this one.
2. **Log the prompt and the answer** so a slow stage can be understood later. That turns a
   diagnostic into a durable copy of the owner's memory and their model traffic, in a file nobody
   audits, with no retention policy and no consent.
3. **Read a saved boolean in the GUI.** A switch that shows what the owner clicked, rather than
   what the process is doing, hides exactly the failure worth seeing: "requested but not effective"
   (an unwritable data dir, a full disk).

There is also an existing correlation mechanism to build on: `common/trace.py` already carries an
`ActiveProfile` context and the hashed `TRACE_TOKEN`, and `runtime/lanes.py` already models a lane
queue. Profiling should reuse both rather than invent a second notion of identity.

## Decision

**One injected, thin diagnostic capability, default OFF, whose absence is free.**

1. `common/profiling.py` defines the whole boundary: `Profiler` (`trace`, `span`, `capture`,
   `attach`, `enqueue`, `adopt`, `observe_usage`, `enabled`), `ProfileScope`, `TraceScope`,
   `ProfilerControl`, `UsageObservation`, a closed `SPAN_NAMES` vocabulary, and `NULL_PROFILER`
   whose use costs one attribute read. `common` imports nothing (invariant 7a); components depend
   on this Protocol and never on the collector.
2. `bootstrap` owns the implementation and hands one `ProfilingWiring` to Runtime, Core,
   HyperAgent and Missions. `bootstrap` alone decides where usage atoms come from
   (`provider` at the transport, `adapter_aggregate` at the logical ask, `external_aggregate`
   for an opaque sandboxed engine) so one real call is counted exactly once.
3. Collection writes a bounded JSONL log (`<data_dir>/logs/profile.jsonl`): six event types, one
   line per finished stage, owner-only permissions, a bounded queue and record size, bounded live
   traces and spans, rotation at 10 MiB with four backups, a batched daemon writer, a half-written
   line repaired on start, and a degraded state that counts what it lost instead of blocking.
4. **Usage totals come only from atoms.** A `model_usage` record is the only addend. A parent's
   number is an inclusive rollup of the atoms beneath it, never an addition of its children's
   numbers; cache tokens stay a reported subset of input; a replay lists its recorded tokens with
   zero spend; an unreported value is `unknown` with `usage_complete: false`, never a `0`; a
   partial observation keeps its values and says it is partial. No global-tally delta is read
   anywhere (a test fails if a profiling module even mentions one).
5. Identity is `run_id` per process, a ULID per trace and per span, and durations from
   `time.perf_counter_ns()`. Crossing a task or worker boundary is **explicit**: a lane item
   carries a bounded `QueueHandle` (link, enqueue time, generation) that its worker `adopt`s, and
   `create_task` work clears the context first (`missions/roots.py:detached_root`) so it opens a
   real root instead of inheriting a parent. Nothing is inherited by accident.
6. The switch is real and lives on the server: `GET`/`PUT /_local/profiling` behind the owner
   token, loopback and same-origin guards, `no-store`, with `enabled_requested` and
   `enabled_effective`, `state` = `off|on|degraded|error`, a monotonically increasing
   `settings_revision` (stale writes are `409`), and a generation that isolates work enqueued
   before a toggle. The preference is its own small file beside `engines.json`; `--profile fake`
   writes a throwaway directory. Settings → General → Performance profiling reads and writes only
   that route.
7. **No payload, no business state.** Records carry a fixed field set (no extra-field path), a
   closed span vocabulary, length-bounded tokens, exception class names only, hashed model labels
   and the already-hashed trigger token. The profiler never writes PPMA state, never changes a
   Core judgment, calibration, budget, route, permission, clearance or mission lifecycle, and
   never adds a model call.
8. Failure is the passenger's: a refused record, a full queue, an oversized record, a failing disk
   or a corrupt preference makes the trace `partial`, the state `degraded`/`error`, and the loss
   countable — the business call still succeeds and propagates its own exceptions unchanged.
9. Overhead is measured, not asserted: `scripts/profile_benchmark.py` compares an injected no-op
   baseline (A), the real profiler OFF (B) and the real profiler ON writing files (C) on the same
   fake workload, with a gate on p50/p95 and p99 reported. A failing gate is reported with its
   deltas; the gate is not widened.

## Consequences

- **Easier.** A slow or expensive trigger can be attributed to a stage and to a real call on the
  owner's own machine, with no external service, no vendor SDK and no new dependency. The
  vocabulary is closed, so coverage is checkable: `tests/common/test_profiling.py` scans the source
  and fails if a span name is added, removed or misspelled on either side.
- **Easier to review.** The boundary is a Protocol in `common`, so no component imports the
  collector, `lint-imports` is untouched, and every component can be tested with
  `NO_PROFILING` (the default argument) or a recording double.
- **Harder.** Every new stage must be added to `SPAN_NAMES` deliberately, and a stage whose work
  crosses a task boundary must pass a link explicitly. This is the cost of not having accidental
  inheritance, and it is the point.
- **Enforced by** `tests/common/test_profiling.py` (closed vocabulary, no imports in the port
  module, no global-tally words, null profiler stateless), `tests/bootstrap/test_profiling.py`
  (OFF fast path, atom-only totals, replay/unknown, generations, bounds, rotation, torn line,
  degraded writer, switch states), `tests/api/test_profiling.py` (routes, guards, `no-store`,
  opaque failures), `tests/api/test_profiling_gui.py` (no fake preview, busy guard, 404/405) and
  `tests/missions/test_profiling.py` (mission roots, explicit links).
- **Measured, and not yet passing.** The gate was run three times on a machine carrying a load
  average of 5–8.6: 7, 6 and 5 of its 8 latency lines passed, every miss inside a round-to-round
  spread 7–49× the allowance, so those runs cannot settle the bound and it was **not** widened. The
  structural gates and the 60 s sustained gate passed every time. What the data does support is
  narrower: the OFF path is free within measurement resolution on the model-free root, and
  collection costs a few hundred microseconds of CPU per traced root. A quiet-machine run is
  outstanding; until it passes, nothing here is evidence of "low overhead".
- **Not decided here.** No external export, no OpenTelemetry, no sampling policy, no UI charts, no
  retention beyond rotation. A future change to any of those is a new ADR, not a quiet addition.
- **Known limits** are recorded in the spec §12: the checkout stage covers one step inside the
  harness stage, result-submit retries run outside a trace, `Sandbox.create` and two Missions
  methods are deliberately unspanned, an opaque engine contributes one aggregate atom, and the
  scope is one process.
