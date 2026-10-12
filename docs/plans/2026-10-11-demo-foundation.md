# Demo integration foundation (PPMA#54, slice 1)

Status: **implemented on `feat/demo-foundation`** 2026-10-11. Owner-approved design:
`docs/plans/2026-10-09-route-a-health-demo.md` §8 items 1 and 5, plus the PPMA#54 ledger proposal.
This is the first reviewable slice; it is a foundation, not the finished demo.

## Scope (what ships here)

The `demo` profile runs the **real** API → Runtime → Epistemic Core → commit pipeline over the
existing **fake inference adapters**, with a controllable **virtual clock**. It adds four demo-only
HTTP routes under `/_demo` (outside the north contract), a reset that rebuilds the object graph,
and a diagnostic ledger tap that observes real committed records.

Explicitly **in scope**

1. `DemoClock` — timezone-aware UTC now plus async virtual `sleep`, injected into every existing
   timestamp/deadline path for the demo composition (Runtime service + expiry timers + dispatches,
   Epistemic Core, Committer, in-memory ledger/state, fake model/harness adapters).
2. `ppma serve --profile demo`; `fake` is unchanged and mounts **no** `/_demo` routes.
3. `POST /_demo/reset` — fresh clock, runtime, stores, core, views, lanes, expiry and dispatch
   tasks, and a new epoch; old runtime stopped/awaited before/while the new take is isolated.
4. `GET /_demo/ledger` — append-only diagnostic observation of actual committed records.
5. `POST /_demo/clock` / `GET /_demo/clock` — director control of sim time.

Explicitly **not in scope** (honest gaps, not "done")

- No health domain code, beat scripts, canned PPMA commands, or real model calls (invariant 12).
- **Scenario reasoning is not implemented**: Deliberation stays the fake rule set. The demo
  pipeline carries events and records real decisions, but it does not yet form the S1/S2 beliefs,
  counts or commands of the demo plan.
- **Suite guide loading is not implemented**; no `guide/` ingestion, no playbook memory, no
  manifest scan. Listed as pending (§8 core 3).
- No proposed-ADR-0016–0020 implementation (memory items/hubs, intake/action, categories).
- No contract change, no new dependency, no `uv.lock`/`.gitignore` edit, no sibling-suite change.
- The `timer` ledger kind is **omitted** (see policy below); documented rather than faked.

## Design

### DemoClock (`src/ppma/runtime/demo_clock.py`)

- `now() -> datetime` (aware UTC), `sleep(seconds)` (virtual), `set(now)`, `advance_seconds(s)`,
  a per-take UUID epoch in the controller.
- Waiters are `(target, Future)`; a move to `t` wakes every waiter with `target <= t` once.
  `sleep(<=0)` returns immediately and registers nothing. Cancellation removes the waiter in
  `finally`, so a cancelled expiry/dispatch task never leaves a stale sleeper.
- **Time policy (documented in the module and `docs/contract.md`):**
  - Forward moves (`advance_seconds >= 0`, or `set` to a later instant) are always allowed.
  - **Exactly one initial rewind** is allowed, and only before recorded activity, any move or waiter
    exists: the director may set the clock back from the deterministic default to the history
    date before activity. After that, any backward move is rejected; a new take requires
    `POST /_demo/reset`.
  - `set` rejects naive datetimes and normalizes aware offsets to UTC; `advance_seconds` rejects negatives.
- Default start is deterministic: `2026-10-13T06:00:00Z`.

### Commit observation (`src/ppma/epistemic/observations.py` + `Committer.observe`)

- A read-side-only observation vocabulary: `StateObserved` (space/version/at/decision_id + changes
  with `key`, `value | None`, `updated_at`), `LedgerObserved` (an appended `LedgerEntry`).
- `Committer.__init__` gains `observe: Observer | None = None` (default `None`; import-linter
  invariant 3 is untouched — only `epistemic.commit` writes). It fires only on **new** appends
  (a duplicate `record_inbound` is not observed) and on each state commit. The Runtime never holds
  a write port; there is no second commit path.

### DemoTap (`src/ppma/runtime/demo_tap.py`)

- Buffers observations per take and renders ledger entries. **Append-only**: every state commit is
  observed, so intermediate memory updates/retirements are preserved, never reconstructed from
  latest state. Repeated polling allocates nothing, so cursors never duplicate; a single event-loop
  observer serializes allocation, so concurrent commits cannot collide.
- Kinds: `event`, `outcome`, `decision`, `command`, `memory`, `dispatch`. `timer` is intentionally
  omitted and documented. Fields match the PPMA#54 proposal:
  - common `cursor`, `at` (demo time), `kind`.
  - `event{message_id,type,source_app,occurred_at,payload}`.
  - `outcome{message_id,command_id,command_type|null,source_app,status,path,result?}` — unknown
    command type is `null`; `auto`/`asked` is never invented.
  - `decision{decision_id,trigger{kind,ref},activation,rationale,basis[],command_ids[]}`.
  - `command{command_id,decision_id,target,type,args,confidence,expires_at}` — the emitted
    calibrated value from the recorded command.
  - `memory{view,statement_id,op:added|updated|retired,text,confidence,origin,decision_id?}`.
  - `dispatch{dispatch_id,decision_id,title,status,summary?}`.
- The tap is **diagnostic, not authoritative**; authoritative state stays in the stores.

### DemoController + profiles (`src/ppma/runtime/demo.py`, `bootstrap.py`, `cli.py`)

- `Generation` = UUID string epoch + clock + runtime + core + views + tap + generation scoped stores.
- `DemoController` holds the current generation behind an `asyncio.Lock`. `reset()` builds a new
  generation (fresh clock/stores/core/runtime/views/tap), starts it, swaps `current`, then
  `await`s the old runtime's `stop()`. Generations are fully disjoint, so in-flight old work writes
  only to the discarded take. Each take has its own cursor pool and a fresh UUID string epoch. Finite HTTP requests hold
  a generation lease that excludes reset. Old SSE streams end and clear Last-Event-ID.
- `bootstrap.build("demo")` builds the controller with a generation factory that wires adapters;
  `create_app(..., demo=controller)` resolves `runtime`/`core`/`views` from `demo.current` and
  mounts the demo router only when `demo is not None`. The lifespan starts/stops the controller
  (never a captured runtime), so resets never leave a stale closure.

## Test-first steps

1. `tests/runtime/test_demo_clock.py` (unit): boundary (sleep resumes exactly when target passes),
   multiple waiters, cancellation removes a waiter, single initial rewind then rejection, negative
   advance, naive/UTC handling.
2. `tests/runtime/test_commit_observation.py` (unit): the hook sees new inbound only (no duplicate),
   every state commit, and no observation for a rejected batch.
3. `tests/runtime/test_demo_tap.py` (unit): each kind rendered from fabricated observations; memory
   added→updated→retired; command_ids linkage; cursor monotonicity.
4. `tests/api/test_demo.py` (end to end, lifespan): `fake` → `/_demo/*` 404; demo clock GET/POST
   validation; register manifest → ingest → decision/memory/command/explain data on the ledger;
   paging/no-duplicates/space isolation; string reset epoch + head resets to zero; reset while a command expiry and
   a dispatch are in flight cancels them; repeated reset under concurrent ingress cannot cross
   takes; manifest → ingest → `advance_seconds` → command expiry without waiting for wall-time deadlines.

## Verification evidence

Baseline (before any change), `uv sync --frozen` then `make check RUN="uv run --frozen"`:

```
520 passed in 3.50s        # unit + contracts
31 passed in 20.85s        # conformance-fake
contracts/generated/ is up to date (38 files).
no breaking changes vs contracts-v0.1.0
```

Independent Mac review added failing regression tests for string epochs, rewind after ingress,
mutable diagnostic snapshots, duplicate command observations and retirement attribution. Each
was reproduced against the worker implementation and passed after its fix. Virtual dispatch
timeout was reproduced with a stalled harness and verified using only demo-clock advancement.
The final implementation also serializes finite requests with reset and closes old SSE followers
with an empty SSE id, so reconnects start at the new authoritative ledger cursor.

Local verification: `NO_PROXY=127.0.0.1,localhost make check` (loopback bypasses the Mac system
proxy). The complete gate includes fake-backend conformance and contract checks.

## Verification

```bash
uv sync --frozen
make check RUN="uv run --frozen"      # lint, types, arch, 520+ tests, conformance, contracts
uv run --frozen ppma serve --profile demo    # manual: GET/POST /_demo/clock, /_demo/ledger
```

## Pending (explicitly not claimed complete)

- Suite guide loading and playbook memory; scenario beliefs/commands (S1/S2); scheduler beyond
  command-expiry timers; real inference adapters; `ui.notify.severity`; contract release (the
  `/_demo` routes are outside v0, so none is needed).

Final Mac gate (2026-10-11): `make check` with loopback `NO_PROXY` and the temporary
`oasdiff` binary on `PATH`: 570 unit/contract tests, 31 conformance tests; lint, formatting,
strict types, all seven import contracts, generated-contract drift and breaking comparison
against `contracts-v0.1.0` passed. No contract files, dependencies or lockfile changed.
