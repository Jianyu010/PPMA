# Internal profiling (#1530)

- Status: implemented; default OFF
- Owner: Runtime (host wiring in `bootstrap`), Core and Missions (call sites)
- Design input: `2026-10-27_PPMA_Issue1530_内部Profiler_设计交接文档.md` (issue handoff, 2026-10-27)

PPMA can record, locally and for its owner only, how long each execution stage took and how many
tokens each real model call reported. The record is a bounded JSONL file that answers "where did
this trigger spend its time and its tokens?" without changing anything PPMA decides.

## 1. What it is, and what it is not

It is a **side channel for one owner's own machine**. A switch in Settings → General turns it on;
while it is on, every accepted execution writes one line per finished stage to
`<data_dir>/logs/profile.jsonl`, plus one atomic line per real model call. Nothing else in the
system reads that file.

It is not:

- **a metric or budget source.** Token totals it prints are descriptive. No calibration, budget
  check, route, permission, clearance, mission lifecycle or Core judgment reads them, and the
  profiler never writes PPMA state (invariant 3 untouched: `core.commit` remains the only writer
  of authoritative state).
- **a payload log.** No prompt, question, context block, answer, reasoning text, tool argument,
  file content or path, workspace URI, URL, key, `Authorization` header, environment value or
  exception message enters a record. Error classes are recorded by name only, and model names and
  the trigger token are hashed (§9).
- **a cross-process or cross-run tracer.** It follows work inside one PPMA process. A mission's
  sandboxed engine process is opaque: its reported usage is one aggregate atom, marked as such
  (§6.3).
- **a benchmark of the model provider.** Timings measure PPMA's own stages. Wall time spent inside
  a provider's HTTP call is visible only through `model.ask` / `engine.attempt`, with the network's
  own variance, and the performance gate (§11) never uses a real provider.
- **always on.** Default OFF, one switch, per installation, persisted beside `engines.json`.

## 2. Where it lives

| Piece | Path | Role |
|---|---|---|
| Port and value types | `common/profiling.py` | `Profiler`, `ProfileScope`, `TraceScope`, `ProfilerControl`, `UsageObservation`, `ProfilingWiring`, `SPAN_NAMES`, and the stateless `NULL_PROFILER` |
| Collector (the `Profiler`) | `bootstrap/profile_collector.py` | Owns live traces, spans and usage atoms; turns them into records |
| Record shapes | `bootstrap/profile_records.py` | Builders, `UsageTally`, fixed codes, hashing, `status_of` |
| Bounded writer | `bootstrap/profile_writer.py` | Queue, daemon thread, flush, rotation, torn-line repair, degrade |
| The switch | `bootstrap/profiling.py` | Settings file, `start`/`shutdown`, states, generations, error codes |
| Control route | `api/profiling.py` | `GET`/`PUT /_local/profiling` behind the owner guards |
| GUI | `api/gui_assets/js/profiling.js` (+ `client.js`, `general.js`, `main.js`, `i18n/zh.js`) | Settings → General → Performance profiling |
| Wiring | `bootstrap/__init__.py`, `bootstrap/wiring.py` | Builds one `ProfilingWiring` per app and hands it to Runtime, Core, HyperAgent and Missions |

`common/profiling.py` imports nothing (`common` imports nothing, invariant 7a). The collector lives
in `bootstrap` because it is the composition root's job to own a host capability that spans
components; components only call the Protocol they were handed.

One wiring value carries both halves, because both are one diagnostic capability with one
provenance: `wiring.profiler` for timing, and `wiring.usage_source` / `usage_mode` / `engine_kind` /
`role` for deciding *who* records a usage atom (§6.2). `NO_PROFILING` is the default every
constructor takes, so a component built in a test or in another composition gets the null profiler
and pays one attribute read.

## 3. Identity and correlation

| Id | Shape | Meaning |
|---|---|---|
| `run_id` | ULID minted per process | Never reused across restarts; a restart is visible in the log |
| `trace_id` | ULID minted per root | One finite execution: one trigger, one dispatch, one mission stage |
| `span_id` | ULID minted per span | One stage inside a trace |
| `trigger_token` | the existing hashed `TRACE_TOKEN` (hex), else a 32-hex digest | Ties a trace to the *same* trigger the server already logs; never a raw user string |
| `trigger_kind` | one name from a closed vocabulary | Which kind of trigger opened the trace; see §3.1 |
| `cause_count` | integer | How many cause ids a coalesced wake carries; a count only, never the ids |
| `parent_span_id` | a span in the same trace | Nesting; `null` only on a root's own first span |

### 3.1 What opened a trace

`trigger_kind` names the cause of an accepted trigger, so a reader never has to infer it from the
shape of the spans: `event`, `user_message`, `timer`, `dispatch_result`, `surface_change`,
`continuation` (the rest of one event's ingestion, owed by an early wake, #405), or
`mission_message`. A trigger nothing maps is written as `unknown` rather than dropped: a new
trigger type then shows up in the log as a name worth adding. The vocabulary lives in
`ppma.common.profiling` (`TRIGGER_KINDS`) because the record layer below has to reject a name it
does not know, while the mapping from a `Trigger` to one of these names stays in `ppma.runtime`
(`common` imports nothing, §4).

`cause_count` is how many cause ids a `surface_change` wake carries — the unreviewed changes its
pass reviews. Zero is a real answer, so it is recorded as `0` and not omitted, and it means the
wake names no cause at all: a wake rebuilt on recovery, which reviews every unreviewed change, but
also a wake derived from a trigger whose change has no ledger id to give (a converse turn, a
mission message). The count therefore says how many causes were *named*, not how many changes one
pass merged. It is a count, never the ids themselves: those are ledger ids of the owner's events.

Both fields are optional and appear only when the caller knows them. A `dispatch.run`, a delivery
root or a mission stage names no accepted trigger, so its `trace_start` carries neither.

A root is opened where the work really starts, and only there. In-process nesting reuses the live
trace: `profiler.trace(...)` inside a live trace joins it instead of opening a second root, so one
harness run is never recorded twice (T07). Work that crosses a task or a worker boundary is
correlated **explicitly**, never inherited by accident:

- **Lane queue → worker.** A lane's worker tasks exist before an item is submitted, so the context
  that submitted the item cannot be read from the worker. `LaneItem` carries a bounded `QueueHandle`
  (trace link, enqueue time, generation) instead; the worker calls `profiler.adopt(handle)`, which
  restores the trace, records the real `runtime.queue_wait` between enqueue and dequeue, and resets
  the context in `finally` so a later unrelated item inherits nothing (T05).
- **`create_task`.** Creating a task copies the current context, which would make a background task
  look like a child of whatever happened to spawn it. `missions/roots.py:detached_root` clears
  `PROFILE_CONTEXT` first, so `missions.control`, `missions.execution` and a dispatch's own root
  (`dispatch.run`/`mission_host.dispatch`) are real roots (T05/T06). A dispatch outlives the item
  that queued it, and its task may run while that item's `runtime.accept` trace is still live: a
  joined trace emits no `trace_start`, so the whole run would record nothing.
- **Dispatch start after a reset.** `service.py` resets `TRACE_TOKEN` before starting the dispatch
  task, so it captures `link = profiler.capture()` *inside* `runtime.trigger` and passes that link
  to `_start_dispatch` explicitly. The dispatch root therefore knows the trigger it came from
  without reading a stale context. A dispatch a restart cut off has no such cause left, so the
  legacy route opens the same root linked to nothing and marks it `recovered`
  (`Runtime._resume_dispatch` → `detached_root(..., recovered=True)`).

Recorded links: a root's `trace_start` carries `linked_trace_id`/`linked_span_id` when it was
started from a captured link. `recovered` marks a root opened from the ledger's own recovery path
(after a restart) rather than from a live request.

## 4. The OFF path

`NULL_PROFILER` is a module-level singleton whose `enabled` is `False`. Every call site checks
nothing itself; the collector checks `self._enabled` first and returns the shared `NULL_SCOPE` or
`_NULL_TRACE`. With profiling off:

- no clock read (`time.perf_counter_ns` is never called for diagnostics),
- no id minted (no ULID),
- no `ContextVar` set or reset,
- no dict built, no JSON serialized, no queue touched,
- no writer thread, no timer, no file descriptor.

`tests/bootstrap/test_profiling.py::test_the_off_path_reads_no_clock_and_mints_no_id` proves the
first four with a counting clock and a counting id source (T01); `tests/api/test_profiling.py`
proves no writer thread and no file appear (T02).

Scopes are always used as `with host.span(...)` / `with host.trace(...)`, and a null scope's
`__exit__` returns `False`, so an exception or a cancellation propagates exactly as before
(invariant: diagnostics never change control flow).

## 5. Coverage: which stages have a span

`SPAN_NAMES` is a closed set of 44 names in `common/profiling.py`; a name that is not in it is
refused and reported once a minute (`unknown_span_name`), so a typo cannot enter the log and a
broken call site cannot flood the ordinary log. `tests/common/test_profiling.py` scans the source
for span names and fails if the code and the vocabulary drift apart in either direction.

| Span | Component | Emitted in | Opens when |
|---|---|---|---|
| `runtime.accept` | runtime | `runtime/lanes.py`, `runtime/service.py` | a lane starts one item / the service handles one trigger |
| `runtime.trigger` | runtime | `runtime/service.py` | one doorbell trigger is handled end to end |
| `runtime.queue_wait` | runtime | `profile_collector.py` (on `adopt`) | an item leaves the lane queue |
| `runtime.attempt` | runtime | `runtime/lanes.py` | one attempt of a lane item |
| `runtime.retry_wait` | runtime | `runtime/lanes.py` | the wait between two attempts |
| `dispatch.run` | runtime | `runtime/service.py` | a dispatch runs outside the mission host |
| `dispatch.review` | runtime | `runtime/dispatches.py` | the Gate reviews a finished dispatch |
| `mission_host.dispatch` | runtime | `runtime/service.py` | a dispatch runs through the mission host |
| `mission_host.delivery` | runtime | `runtime/mission_host.py` | a mission result is delivered |
| `core.handle` | core | `core/facade/__init__.py` | `EpistemicCore.handle` handles one trigger |
| `core.lock_wait` | core | `core/facade/locks.py` | a handle waits for its lock |
| `core.commit` | core | `core/commit.py` | one `Committer.apply` |
| `core.wake` | core | `core/facade/__init__.py` | one wake is handled |
| `core.reply` | core | `core/facade/events.py` | one reply is assembled for an app |
| `core.mission_review` | core | `core/facade/__init__.py` | a mission report is reviewed |
| `model.ask` | hyper_agent | `core/asking.py` | one logical `ask`, across retries |
| `engine.attempt` | hyper_agent | `hyper_agent/adapters/agents/call_policy.py` | one real call attempt, each retry included and each roster mission's engine call included |
| `engine.retry_wait` | hyper_agent | `hyper_agent/adapters/agents/call_policy.py` | the wait before a retry |
| `engine.repair` | hyper_agent | `hyper_agent/adapters/agents/openai_compat.py` | one repair re-ask |
| `ingest.prepare` | ingestor | `core/ingestor/ingestor.py` | preparation of one event |
| `ingest.gate` | ingestor | `core/ingestor/ingestor.py` | the gate decision |
| `ingest.extract` | ingestor | `core/ingestor/ingestor.py` | extraction |
| `ingest.intake` | ingestor | `core/ingestor/ingestor.py` | intake to commit |
| `ingest.jurisdiction` | ingestor | `core/ingestor/ingestor.py` | jurisdiction for one event |
| `ingest.burst_jurisdiction` | ingestor | `core/ingestor/ingestor.py` | the batched jurisdiction path |
| `ingest.batch` | ingestor | `core/ingestor/ingestor.py` | one whole batch |
| `ingest.trim` | ingestor | `core/ingestor/ingestor.py` | surface trimming |
| `ingest.surface_load` | ingestor | `core/ingestor/runner.py` | the surface is loaded for a batch |
| `commander.context` | commander | `core/commander/commander.py` | context assembly |
| `commander.decide` | commander | `core/commander/commander.py` | the decision ask |
| `commander.assemble` | commander | `core/commander/commander.py` | the decision is assembled |
| `commander.exit_check` | commander | `core/commander/commander.py` | the exit check |
| `missions.execution` | missions | `missions/executor.py` | one mission execution (root) |
| `missions.stage` | missions | `missions/worker.py` | one mission stage in the worker |
| `missions.result_submit` | missions | `missions/executor.py` | the staged result is submitted |
| `missions.harness` | missions | `missions/worker.py` | one harness run inside the worker |
| `missions.artifact_check` | missions | `missions/worker.py` | the artifact check after a harness run |
| `missions.proxy.submit` | missions | `missions/proxy.py` | a submission through the proxy |
| `missions.inbox.deliver` | missions | `missions/inbox.py` | one routed input reaches a mission |
| `missions.control` | missions | `missions/proxy.py` | a control command is handled (its own root) |
| `missions.input` | missions | `missions/task_manager.py` | one input is accepted by a task |
| `missions.stop_confirm` | missions | `missions/execution.py` | the confirmed stop of a mission |
| `missions.sandbox` | missions | `missions/sandbox.py` | a sandbox is reopened or removed |
| `missions.checkout` | missions | `missions/checkout.py` | an approved checkout is staged |

Every name in the table is emitted by a production call site, and
`tests/common/test_profiling.py` reads the tree to keep it that way: a declared name nothing emits
would be a promise the code does not keep.

A span ends as an error only when its own body raised. A call site whose failure is converted into a
value (a worker returning a failed `MissionResult` instead of raising) closes its span around the
part that can raise and records the conversion outside it, so a timed-out harness run is an `error`
span, not a fast success. The conversion is the caller's business and is not span work.

## 6. Usage: atoms, totals and what "unknown" means

### 6.1 Atoms

A `model_usage` record is the **only** thing a total may be added up from. It describes one real
call (or one externally reported aggregate) and carries `mode`, `source`, `usage_status`,
`engine_kind`, `role`, `calls`, `input_tokens`, `output_tokens`, `cache_read_tokens`,
`cache_write_tokens`, `cost_usd`, `model_label` (hashed) and `engine_internal_breakdown`.

| `mode` | Meaning | Effect on this process's spend |
|---|---|---|
| `live` | a real call to a real provider | counted |
| `local_live` | a real call to a local engine | counted |
| `replay` | answered from a cassette | **zero**: its recorded tokens are listed, `replay_calls` is incremented, `known_*` does not move |
| `unknown` | the call happened but nobody reported tokens | `unknown_usage_calls` is incremented; nothing is invented |

| `status` | Meaning |
|---|---|
| `reported` | the caller reported values for this call |
| `partial` | some values were reported and some were not |
| `unknown` | the call is real but no values are available |

Rules that the code enforces and the tests pin:

1. **Atoms only.** No total is ever computed as `after_global_tally - before_global_tally`; the
   adapters' running tallies are not read at all. `tests/bootstrap/test_profiling.py` fails if any
   profiling module mentions a global-tally subtraction (§8 of the handoff doc).
2. **A call is counted once.** The same usage appears in `UsageTally`, `AskAnswer`, a harness
   result and a `DispatchResult`; the profiler records it at exactly one layer, chosen by
   `usage_source` (§6.2), and never re-adds a child's usage to a parent's total on the wire.
3. **Inclusive rollup is not addition.** A `span_end`'s `known_input_tokens` is the rollup of the
   atoms under that span, inclusive of its children. A parent's number is therefore the same as its
   child's, not the sum of both (T08: 100 in / 20 out with cache 60 is `120` total at every level,
   cache read 60 is a *subset* of input and is never added).
4. **Cache tokens are subsets.** `cache_read_tokens`/`cache_write_tokens` are reported separately
   and never summed into `known_input_tokens` or into spend.
5. **Unknown is not zero.** An unreported value is `null` on the atom and increments
   `unknown_usage_calls` with `usage_complete: false`; an explicitly reported `0` is a measurement
   and stays `0` with `usage_complete: true`. A `partial` observation keeps the values it has and
   increments `unknown_usage_calls` too, so a partial total never poses as an exact one (T10).
6. **Retries and repairs are separate calls.** Two real calls are two atoms; `model.ask` and
   `engine.attempt` durations show the retry structure without merging the calls (T09).
7. **Pre-egress refusals spend nothing.** A call refused before it left the process records no
   atom; a model failure, timeout or cancellation after the request went out records what the
   provider reported, or `unknown` (T12). An opaque harness that outlives its budget is the same
   case one level up: it ran for its whole wall clock, so the worker records one `unknown` atom for
   it rather than leaving a complete-looking zero-token trace (#1667 F31).
8. **An atom belongs to the stage that spent it.** The `span_id` on a `model_usage` line names the
   span that was current when it was recorded, so the enclosing `span_end` carries it in its
   inclusive rollup. A root span has no `span_end`, so an atom recorded after its stage closed
   would be attributable to nothing: the mission worker records its aggregate *inside*
   `missions.harness` (#1667 F30).
9. **An atom names the model that answered.** `model_label` is the answering layer's own
   provenance for the attempt — `AskAnswer.provenance.model` for an adapter aggregate,
   `DispatchResult.provenance.model` for a mission run, the provider's own label for the transport
   observer. The record layer hashes it to 16 hex, so the log never carries a model display name,
   and an attempt whose layer reported no model records `null` rather than an empty string: "no
   model named" and "a model with no name" are not the same claim (#1840).
10. **Cost is what the engine reported, never a price this process computed.** `cost_usd` carries
    the engine's own figure, and only when `cost_known` says it reported one; otherwise the field
    is `null`, not `0` and not an estimate from tokens. PPMA holds no price table by design: the
    HyperAgent never prices an attempt and the Core decides money (ADR-0028 §5), and the ledger
    settles only a provider-reported actual. `cost_usd: null` therefore means **not measured** —
    an OpenAI-compatible slot under a configured agent, or an opaque harness that returns tokens
    and no price, says nothing about money rather than saying it was free (#1840).


### 6.2 One source per app

`bootstrap` decides once per process which layer owns usage atoms:

| `usage_source` | Chosen when | Who records the atom |
|---|---|---|
| `provider` | the engine is the OpenAI-compatible adapter reached through `LLMClient`, and inference is not replay | the transport-level `provider_observer` in `bootstrap/profiling.py`, one atom per real POST, *before* any answer-shape validation — so a response that carries usage but a wrong shape is still counted, and a POST that fails after it left the process (timeout, 4xx/5xx, dropped connection, cancellation, or a body that cannot be decoded) records one `unknown` atom with no numbers rather than vanishing |
| `adapter_aggregate` | every other case | `core/asking.py`, one atom per logical ask, so an opaque CLI/harness that reports one cumulative number is not multiplied by retries |
| `external_aggregate` | a mission worker reports one aggregate for a whole sandboxed engine run | `missions/worker.py`, with `engine_internal_breakdown: false`, recorded while `missions.harness` is the current span and one `unknown` atom when the run timed out; suppressed when the source is `provider` so the same run is not counted twice |

`Asks` records nothing when the source is `provider`; the observer records nothing when it is not
configured (no `LLMClient`). That is the whole de-duplication mechanism: one decision, made in the
composition root, checked by a single `is` comparison at each of the three sites.

An aggregate that reports nothing is one `unknown` atom whose numbers are all `null`, never a row of
zeros: both aggregate sites read the status first and pass `None` through, so "the engine did not
say" stays distinguishable from "the engine spent nothing". A `0` on the wire is a measurement
someone made; a zero nobody measured would be the one thing the log must not invent.

### 6.3 What the record cannot see

A sandboxed engine process (Claude Code and friends) is opaque. PPMA can observe the aggregate it
reports and the wall time of the harness call, and nothing finer. The record says so honestly:
`source: "external_aggregate"`, `engine_internal_breakdown: false`, and `unknown` where the engine
reports nothing. It never estimates tokens from character counts, and it never labels an aggregate
as if it were per-call.

## 7. Records and bounds

Six event types, nothing else: `trace_start`, `span_end`, `model_usage`, `trace_summary`,
`profiling_state`, `dropped_summary`. One stage writes one line when it ends; no line is written
per token, per stream delta or per loop iteration.

Each record starts with `schema_version: 1`, `event`, `run_id` and `at` (UTC, `Z`-suffixed), and
adds only its own fixed fields:

- `trace_start`: `trace_id`, `span_id`, `kind`, `generation`, `recovered`, and optionally
  `trigger_token`, `trigger_kind`, `cause_count`, `linked_trace_id`, `linked_span_id`
- `span_end`: `trace_id`, `span_id`, `parent_span_id`, `component`, `name`, `duration_ms`,
  `status` (`ok|cancelled|error`), the inclusive usage fields, and optionally `attempt`, `error`
  (class name only), `truncated`
- `model_usage`: `usage_id` and the atom fields of §6.1
- `trace_summary`: `trace_id`, `duration_ms`, `status`, `spans`, `partial`, `dropped_records`, and
  the trace's own usage fields
- `profiling_state`: `enabled_requested`, `enabled_effective`, `state`, `settings_revision`,
  `generation`, `dropped_records`, optionally `error_code`
- `dropped_summary`: `dropped_records`, `dropped_traces`, `reason`

`duration_ms` comes from `time.perf_counter_ns()`; `at` is taken from the wall clock only for the
log's own timestamp, so a system clock jump cannot distort an interval.

Bounds (all constants, all tested):

| Bound | Value | Behaviour past it |
|---|---|---|
| queue | 4096 records | a new record is refused, counted, and the trace becomes `partial` |
| one record | 2048 bytes after serialization | dropped and counted; the log is reported incomplete. A record that cannot be serialized is a data fault, not a sink fault: it costs that one record and never sets the writer's error state, stops the thread or degrades the switch |
| live traces | 128 | a new root is refused, counted (`dropped_traces`) |
| spans per trace | 512 | the trace is marked `truncated`/`partial`; the span count itself stops |
| log size | 10 MiB active + 4 backups | rotate; the oldest backup is removed |
| flush | ~1 s or 128 records | the writer batches, so the queue is not the cost |
| fault line | 1 per category per 60 s | a broken call site cannot flood the ordinary log |
| shutdown flush | 1 s, one deadline for the whole stop | the closing flag stops new work; pending records are flushed until the deadline; then `stop()` returns `False` and the switch reports `error` rather than waiting longer. A detached writer is never adopted by a later `start()` |

The writer is a daemon thread (`ppma-profile-writer`) with an owner-only (`0600`) file and
directories. On start it terminates a half-written last line, so a crash mid-write leaves one
unparsable line rather than corrupting the next record; `profiling_state` and `dropped_summary`
lines make a gap distinguishable from a quiet period.

## 8. The switch

`GET`/`PUT /_local/profiling`, owner token only, loopback only, same-origin only, JSON only,
`Cache-Control: no-store`.

```json
{"enabled_requested": true, "enabled_effective": true, "state": "on",
 "settings_revision": 3, "dropped_records": 0, "last_error_code": null,
 "log_path": "<data_dir>/logs/profile.jsonl", "active_traces": 1}
```

`PUT {"enabled": true, "expected_revision": 3}` answers with the same body. Semantics:

- `enabled_requested` is what the owner asked; `enabled_effective` is whether records are actually
  being collected. They differ exactly when something failed, which is why both exist: a GUI that
  showed only the saved boolean would lie.
- `state` is `off`, `on`, `degraded` or `error`. `off` means not requested; `degraded` means a
  writer exists but is failing; `error` means the switch was requested and could not take effect
  (unwritable preference, unwritable log, corrupt preference). A failure is never reported as `off`.
- `settings_revision` increments on every successful write. `expected_revision` makes a stale GUI
  write a `409 conflict` instead of a last-writer-wins surprise; an absent `expected_revision` is a
  blind write.
- Every change bumps a **generation**. Work enqueued under an older generation is never adopted into
  a newer one, and a usage atom from an older generation is dropped instead of being attributed to a
  new trace (T14). Disabling closes every open trace with `status: "profiling_stopped"` and
  `partial: true`, so a truncated execution never looks finished.
- One log has exactly one writer. When a `stop` missed its 1 s bound the writer is kept, never
  replaced, because two writers appending and rotating one file would interleave. It is also never
  reused: its thread ends on the flag that `stop` already set, so handing it new records would
  collect a few and then refuse every later one. The next enable waits it out (in the worker
  thread, at most one more stop bound) and opens a fresh writer on the same path; if it will not
  leave at all, the enable is refused with `503`, nothing is saved, and the switch stays
  `degraded`/`stop_timeout`. `on` therefore always means a live writer that is not leaving
  (#1667 F32).

Failure mapping at the route: `403` for a cross-origin request, a `Sec-Fetch-Site: cross-site`
request, an app token or a non-loopback peer; `415` when the body is not JSON; `422` for a bad
parameter or a value of the wrong type; `409` for a stale revision; `503` when the preference
cannot be saved or the writer cannot be initialized (with a fixed detail string — never a path,
never a traceback).

The preference is `<config dir>/profiling.json` beside `engines.json`, written atomically with
`0600`: `{"schema_version": 1, "revision": N, "enabled": bool}`. It is deliberately a separate file
from `engines.json` (an engine-settings update never rewrites it). A corrupt or unreadable file is
reported as `settings_corrupt`/`settings_unreadable` and left untouched, never silently treated as
`false`. `--profile fake` writes a throwaway directory instead of the owner's real config or data
dir, and removes it on shutdown.

Collection starts before the Runtime does. `bootstrap`'s lifespan calls `profiling.start()` before
`wired.runtime.start()`, so nothing the Runtime starts can run before the switch it would record
under exists; if the Runtime fails to start, that partial start is stopped before the profiler is
shut down.

`log_path` appears in the status body and nowhere in the JSONL, so the log never records where it
lives.

## 9. Privacy

Guaranteed by construction, not by filtering:

- Records are built from a fixed field set (§7). There is no "extra fields" path, so no payload can
  reach a record even if a caller passes one.
- `model_label` and any non-digest `trigger_token` are hashed (16 hex / 32 hex); the trigger token is
  the digest the server already logs, reused rather than re-derived.
- Free-form values that could carry user text (`kind`, `component`, `role`, `name`, `error`,
  `reason`) are length-bounded and, for names, restricted by the closed `SPAN_NAMES` vocabulary.
- An exception's message never enters a record; only its class name (`status_of`).
- `log_path`, prompts, answers, file content, absolute paths, URLs and keys are absent from every
  record, response and ordinary log line. The writer's ordinary-log faults are fixed codes.
- `tests/bootstrap/test_profiling.py::test_a_record_carries_only_bounded_fields_and_never_a_payload`
  and `tests/api/test_profiling.py::test_no_response_carries_a_prompt_a_log_line_a_secret_or_a_path`
  assert this against sentinels (T15).

## 10. Failure behaviour

The profiler is a passenger: when it fails, the business path still succeeds.

| Failure | What happens |
|---|---|
| no writer (collection off, or the log could not be opened) | every record is counted as dropped; nothing is collected |
| queue full | the record is refused and counted; the trace becomes `partial` |
| record too large | dropped and counted; the writer reports an incomplete log. One bad record never degrades the sink |
| disk full / permission denied / slow disk | the writer degrades once (fixed code `disk_full`/`permission_denied`/`unwritable`/`write_failed`), keeps draining, counts the loss, never retries per record and never blocks the producer |
| exception inside a traced body | the span records `error` + the class name and the exception propagates unchanged |
| cancellation | the span records `cancelled` and `CancelledError` propagates unchanged |
| unknown span name | nothing is recorded, one fault line per minute |
| the profiler raises while recording a usage atom | the atom is lost and logged; the
  dispatch keeps the outcome and the proposal it would have had, and the line obeys the
  1-per-60 s fault bound above |
| settings unreadable/corrupt | `state: "error"` with `settings_corrupt`/`settings_unreadable`; the file is not rewritten |
| shutdown mid-trace | open traces are closed as `profiling_stopped` + `partial`, then the queue is flushed with a 1 s bound |

## 11. Performance

The gate, its method, the raw data and the numbers are in
[`internal-profiling-benchmark.md`](internal-profiling-benchmark.md). Summary of the method:

- three builds of the same code and the same fake workload: **A** = injected no-op baseline, **B** =
  the real profiler OFF, **C** = the real profiler ON writing rotating files;
- ≥100 warm-up roots, ≥1000 measured roots, ≥5 interleaved rounds, concurrency 1 and 8, a fixed
  20 ms fake model with fixed checkable usage, plus no-model NOOP, single-event ingest, Commander,
  multi-module mission and retry/repair paths;
- gate: **B vs A** p50 ≤ max(0.1 ms, 1 %) and p95 ≤ max(0.5 ms, 2 %); **C vs B** p50 ≤ max(0.5 ms,
  3 %) and p95 ≤ max(1 ms, 5 %), with p99 reported;
- a 60 s sustained run with no drops and no growth in live traces or queue depth.

**Result: the latency gate did not pass on the machine it was measured on, and no low-overhead claim
is made.** Across three runs of the same code and command (load average 5–8.6), 7, 6 and 5 of the
gate's 8 lines passed. Every missed line sat inside a round-to-round spread of 0.5–13.8 ms against an
allowance of 0.23–0.28 ms: the measuring machine's noise was 7–49× the gate, so those runs cannot
settle the bound in either direction, and the gate was not widened. The structural gates (OFF writes
no record, starts no writer thread, schedules no timer or task, adds no task, shutdown ≤ 1 s) and the
60 s sustained gate (0 drops, queue empty at the end, 51616–56507 records written, ~900 records/s)
passed in all three runs.

What the data does support, stated narrowly: on the **model-free** root — no fake model at all, so
the profiler's own work is the only thing that can move — switching the real collector in and leaving
it off costs **−2.8 µs** (concurrency 1, two runs agreeing on the sign), i.e. nothing measurable; and
collection costs **a few hundred microseconds of CPU per traced root** (+386 µs measured at
concurrency 1, +134 µs of wall time on the model-free root). Numbers are machine-specific and are
never restated as a promise; a re-measurement on an idle machine is what would turn this into a pass
or a confirmed miss.


## 12. Limitations and known gaps

1. **`missions.checkout` covers one step, inside the harness stage.** `CheckoutHarness.run` records
   the export of the owner-approved work tree; a resumed attempt that finds `repo/` already there
   records a near-zero span rather than skipping the record, and the approval lookup itself (a dict
   read) is not timed.
2. **Result-submit retries are outside any trace.** `MissionHost.poll → executor.retry_pending_results()`
   re-submits staged results on a timer, outside the trace that produced them. `missions.result_submit`
   covers the first submission; a later retry emits nothing rather than inventing a parent.
3. **`Sandbox.create` is deliberately unspanned.** The creation path used by the legacy
   `runtime/dispatches.py` route is not a Missions stage; only `reopen`/`remove` emit
   `missions.sandbox`.
4. **`MissionProxy.deliver_input` and `TaskManager.handle` are deliberately unspanned.** Spans there
   would name the same work twice (`missions.input` and `missions.inbox.deliver` already cover it).
5. **Opaque engines.** A sandboxed CLI engine's internal steps are invisible; only one aggregate atom
   and the harness wall time are recorded (§6.3). The same atom covers the legacy
   `runtime/dispatches.py` route, which runs through the same worker call; whichever route is
   active, one run reports one aggregate and never a second.
6. **One process.** Lane work, `create_task` work and Missions in-process work are correlated; work in
   another PPMA process (or the bridge) is not.
7. **No live provider in the gate.** The performance numbers are PPMA's own overhead, not provider
   latency.

## 13. Test map (T01–T20)

| Test | Where |
|---|---|
| T01 (OFF: no clock/id/context/log; business unchanged) | `tests/bootstrap/test_profiling.py`, `tests/common/test_profiling.py` |
| T02 (General on/off/refresh/restart) | `tests/api/test_profiling.py`, `tests/api/test_profiling_gui.py` |
| T03 (event → queue → Core → ingest → Commander → commit tree) | `tests/common/test_profiling.py` (coverage scan), `tests/runtime`, `tests/core` |
| T04 (two spaces / concurrent tasks do not mix) | `tests/runtime/test_lanes.py`, `tests/bootstrap/test_profiling.py` |
| T05 (worker queue, `create_task`, `to_thread` correlation) | `tests/bootstrap/test_profiling.py` (adopt/generation), `tests/missions/test_profiling.py` |
| T06 (mission proxy/inbox/control/executor/worker/stage/stop) | `tests/missions/test_profiling.py`, `tests/bootstrap/test_wiring.py` (the roster's mission wrap carries the wiring) |
| T07 (old dispatch vs new `MissionExecutor`; no double count) | `tests/missions/test_profiling.py`, `tests/runtime` |
| T08 (known usage 100/20/60 ⇒ 120, cache is a subset) | `tests/bootstrap/test_profiling.py` |
| T09 (two calls, repair, retry) | `tests/core/test_asking.py`, `tests/bootstrap/test_profiling.py`, `tests/hyper_agent/adapters/agents/test_llm_client.py` |
| T10 (missing vs default 0 vs explicit 0, partial, unknown cost) | `tests/bootstrap/test_profiling.py`, `tests/core/test_asking.py` (an aggregate that reports nothing records no zero) |
| T11 (replay + live, opaque aggregate, no double count) | `tests/bootstrap/test_profiling.py`, `tests/core/test_asking.py` |
| T12 (pre-egress refusal, model failure, timeout, cancel) | `tests/core/test_asking.py`, `tests/bootstrap/test_profiling.py`, `tests/hyper_agent/adapters/agents/test_llm_client.py` (a POST that failed after egress is one `unknown` atom), `tests/missions/test_profiling.py` (a failed harness closes its span as an error; a timed-out one records one `unknown` atom under that span) |
| T13 (overlapping children, late mission end) | `tests/missions/test_profiling.py` |
| T14 (ON→OFF→ON mid-request; generation isolation) | `tests/bootstrap/test_profiling.py` |
| T15 (sentinels never reach the log/status/errors) | `tests/bootstrap/test_profiling.py`, `tests/api/test_profiling.py` |
| T16 (queue full, 512 span, 128 trace, slow/full disk) | `tests/bootstrap/test_profiling.py` |
| T17 (repeated build/stop, rotation, bad settings, torn line) | `tests/bootstrap/test_profiling.py` |
| T18 (no token / app token / foreign Host/Origin / bad bool) | `tests/api/test_profiling.py` |
| T19 (zh/en, 390/1440 px, keyboard, old backend 404/405) | `tests/api/test_profiling_gui.py` |
| T20 (performance A/B/C, sustained load, shutdown) | `scripts/profile_benchmark.py`, `docs/specs/internal-profiling-benchmark.md` |

## 14. References

- Issue #1530; design handoff `2026-10-27_PPMA_Issue1530_内部Profiler_设计交接文档.md`.
- ADR-0048 (this feature's decision record).
- `ARCHITECTURE.md` §2.2 (Common), §3 (Common), §11 (invariants).
- `docs/specs/internal-profiling-benchmark.md` (gate, method, raw data).
- `docs/status/2026-10-27-internal-profiling.md` (status entry).
