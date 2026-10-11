# Durable SQLite storage adapters (PPMA#54, ADR-0018 §6 restart recovery)

Status: **implemented on `feat/demo-sqlite`** 2026-10-11, from `6c65dc4`. Scope is the two durable
stores the scheduler/surface restart recovery needs: `EventLedger` and `StateStore`. File/index
stores stay in memory for now (not needed by recovery). Shared connection/locking/JSON helpers live
in `src/ppma/adapters/storage/_sqlite_common.py`; the public adapters in
`src/ppma/adapters/storage/sqlite.py`. `__init__.py`, bootstrap, contracts and the lockfile are
untouched; the root imports `ppma.adapters.storage.sqlite` directly.

## Why

`ARCHITECTURE.md` §3 lists "a durable (non-in-memory) storage adapter" as planned; ADR-0018 §6
requires committed surface state and pending deadlines to survive a restart. The in-memory
adapters lose everything on process exit. This adapter persists the ledger and state to a single
SQLite file with the exact existing ports, so `bootstrap` can wire it with no core change.

## Port contract held exactly (no port change)

- `EventLedgerReader`: `get`, `read(space, after, limit)`, `head`, `follow(space, after)`.
- `EventLedger`: `append` — idempotent on `message.id` **within a space**, atomic gapless `seq`,
  `ValueError` when `message.space != space`.
- `StateReader`: `get`, `list(prefix)`, `version`.
- `StateStore`: `commit` — all-or-nothing; `ConflictError` on `expected_version` mismatch (no
  version bump, no writes); `ValueError` on empty `changes`; `value=None` deletes.

No `ppma.persistence` / contract / bootstrap edits. Only the adapter file, its tests, and this plan.

## Construction signatures (what the root wires)

```python
SqliteEventLedger(path=":memory:", *, connection=None, clock=None, poll_interval=0.05,
                  busy_timeout=5.0)
SqliteStateStore(path=":memory:", *, connection=None, clock=None, busy_timeout=5.0)
```

- `path` (str | os.PathLike): the DB file. Both stores take the **same path** to share one file;
  each adapter owns its own connection so two instances can race the same DB.
- `connection`: optional injected `sqlite3.Connection` for the root/tests. Injected connections are
  **not** closed by `close()` (caller owns); adapters that open from `path` own and close theirs.
- `clock`: injectable UTC `Callable[[], datetime]`; default `datetime.now(UTC)` (matches memory).
- `poll_interval`: `follow` bounded cross-connection poll cadence; own appends also wake followers
  immediately.
- `async def close()` plus `async with` support: explicit lifecycle.

## Design

- **Blocking is off-loop.** Every public async method runs its `sqlite3` work through
  `asyncio.to_thread`. A per-adapter `asyncio.Lock` serializes one adapter's connection; a
  `threading.Lock` serializes the raw connection (SQLite serialized mode + safety). A per-adapter
  `busy_timeout` makes cross-connection lock contention wait deterministically instead of raising.
- **Schema** (created idempotently on connect): `events(space, seq, message_id, message_json,
  recorded_at, PK(space,seq), UNIQUE(space,message_id))`; `state(space, key, value_json, version,
  updated_at, provenance_json, PK(space,key))`; `space_versions(space PK, version)`. WAL when the
  file supports it (`:memory:` reports `memory` and is skipped).
- **Append**: `BEGIN IMMEDIATE` → dedupe by `(space,message_id)` → `MAX(seq)+1` → insert →
  `COMMIT`; duplicate returns the original entry, `duplicate=True`, no growth.
- **Commit**: `BEGIN IMMEDIATE` → check `expected_version` → reject empty → `version+1` → apply
  upserts/deletes → write `space_versions` → `COMMIT`. Conflict/empty roll back untouched.
- **Serialization**: `Message.model_dump_json()` / `model_validate_json`; `CommitProvenance` and
  state values to JSON with UTC ISO-8601 datetimes. Every read returns a deep copy so callers can
  never reach stored objects.
- **follow**: replay `seq > after`, then loop: bounded poll of the shared DB (catches other
  connections) OR an `asyncio.Event` set by this adapter's own append; cancel-safe (no thread
  leaked, loop never blocked).
- **Cancellation/close**: in-flight thread futures are tracked; `close()` waits for them, then
  closes the owned connection; new operations after close raise `StorageClosedError`.

## TDD evidence (RED then GREEN)

RED: `tests/adapters/test_sqlite_storage.py` written first; `SqliteEventLedger` /
`SqliteStateStore` do not exist → import fails.

```
$ uv run --frozen pytest tests/adapters/test_sqlite_storage.py -q
ImportError while importing test module '.../tests/adapters/test_sqlite_storage.py'.
E   ModuleNotFoundError: No module named 'ppma.adapters.storage.sqlite'
1 error in 0.34s
```

GREEN: after implementing `src/ppma/adapters/storage/sqlite.py`:

```
$ uv run --frozen pytest tests/adapters/test_sqlite_storage.py -q
26 passed in 1.11s

$ uv sync --frozen && make check RUN="uv run --frozen"
596 passed in 5.45s                       # unit + contracts (was 570)
31 passed in 20.45s                       # conformance-fake
contracts/generated/ is up to date (38 files).
no breaking changes vs contracts-v0.1.0
# lint, ruff format, mypy --strict, all seven import contracts: pass
```

## Tests

Reuse `tests/persistence/kit` (the port contract suite) with a factory wrapper that closes the
adapters, plus SQLite-specific scenarios:

1. Reopen a file path in a fresh adapter: records, per-space head/cursor, versions, keys/labels and
   provenance survive (the "restart recovery" claim).
2. Two adapter **instances** on the same file race 50 appends → gapless unique `1..50` and one head.
3. Two instances race state commits with `expected_version` → one wins, the loser is `ConflictError`
   with no version bump and no partial writes.
4. Lock contention: a writer in a second connection returns after `busy_timeout` rather than raising,
   or the contended commit is deterministic (single winner).
5. Durable delete (`value=None`) and durable provenance round-trip after reopen.
6. `follow` catches an append from a **different** connection via polling; own append wakes it fast.
7. Cancellation/close safety: cancel `follow`/in-flight `append` then `close()`; DB stays consistent
   and later operations raise `StorageClosedError`; `close()` awaits an outstanding append.

## Verify

```bash
uv sync --frozen
make check RUN="uv run --frozen"
```

No dependency, lockfile, `.gitignore`, contract or bootstrap change. `__init__.py` is untouched;
the root imports `ppma.adapters.storage.sqlite` directly.
