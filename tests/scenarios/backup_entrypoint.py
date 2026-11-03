"""Run a durable-backup case on the offline runtime row (#2044).

The nightly data-safety anchor reuses the product's own backup/restore seam
(``ppma.bootstrap.backups`` — ``tests/storage/adapters/test_backup.py`` and
``tests/bootstrap/test_budget_backup_recovery.py`` are its unit proofs) inside a live
runtime case: the server runs on the configured engine seam (the scripted offline engine,
exactly as ``runtime_entrypoint`` builds it), a ``backup`` step copies the live data
directory (or sabotages a root's current copy in place so a later restore must refuse
it; a named ``root`` is a second destination, because the product sweeps a superseded
same-version copy — the last usable copy lives in another root), and
a successful ``restore`` step retires the generation, puts the checked copy
into a fresh empty directory and runs the next generation there — so the case proves the
owner flow, not just the storage call. A restore the product must refuse (corrupt or newer
copy, non-empty target) is declared with ``expect: refuse`` and keeps the live generation
and the target untouched; restoring ``from_copy: previous`` after a sabotaged current copy
proves the last usable copy still stands. ``money`` steps drive the real monetary budget
ledger inside the data directory's database, and the entrypoint checks at every successful
restore that the obligations it held at backup time survived unchanged.

Only the ``fake`` row is admitted: no provider, no network, ``calls_used`` always 0. Every
attempt writes the four files the invariants require (spec §7.3) — ``ledger.json`` (merged
across every generation, so pre-restore accepted work stays visible), ``feed.json``,
``status.json`` (with the ``money``/``restored`` blocks below), ``log.txt``. A case this
entrypoint cannot execute faithfully (an unsupported step, predicate or setup key) is
refused before anything is built, never half run.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import tempfile
import time
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast

from ppma.bootstrap.backups import BackupError, backup_once, restore_into
from ppma.bootstrap.data_dir import DataDirInUse
from ppma.storage.adapters._backup_copy import MANIFEST
from ppma.storage.adapters.backup import find_copy
from ppma.storage.adapters.monetary_budget import (
    MonetaryBudgetConflict,
    MonetaryBudgetExhausted,
    SqliteMonetaryBudget,
)
from ppma.storage.adapters.sqlite import SCHEMA_VERSION
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.scenarios.fake_entrypoint import _message
from tests.scenarios.invariants import REQUIRED_FILES
from tests.scenarios.live_entrypoint import (
    FEED_FIELDS,
    LEDGER_FIELDS,
    _counted,
    _same,
    blocked,
    feed_matches,
    ledger_matches,
)
from tests.scenarios.runtime_entrypoint import (
    RESERVE_SECONDS,
    SETUP_ENGINES,
    STUB_URL,
    Unsupported,
    _Attempt,
    _EngineBox,
    _Generation,
    _patched_build,
    _pinned_fields,
    _ScriptedEngine,
)
from tests.scenarios.schema import Case
from tests.soak import driver
from tests.soak.apps import HEADERS
from tests.soak.apps import post as app_post

SPACE = "me"
SETUP_KEYS = frozenset({"profile", "engine", "ceilings"})
MONEY_SPACE = "owner-space"
MONEY_DISPATCH = "dispatch-1"
MONEY_OPS = frozenset({"reserve", "mark_unknown", "settle", "release_unsent"})
EXPECTATIONS = frozenset({"ok", "refuse"})
SABOTAGE = frozenset({"database", "manifest"})
STATUS_PREDICATE_KEYS = frozenset({"path", "value"})
DEFAULT_CEILINGS = {"daily": 100, "dispatch": 100}


class _BuildFailed(RuntimeError):
    """The first server generation could not be built: the row is BLOCKED."""


def _root(backups: Path, name: str | None) -> Path:
    """One of the case's backup roots: the default or a named second destination."""
    return backups / name if name is not None else backups / "default"


def _admit(case: Case) -> dict[str, int]:
    """Refuse, before any build, what this entrypoint would not run faithfully."""
    if case.fixtures:
        raise Unsupported("fixtures/imports are not part of the backup row")
    if not case.steps:
        raise Unsupported("at least one step")
    if set(case.setup) - SETUP_KEYS:
        raise Unsupported(f"setup keys {sorted(set(case.setup) - SETUP_KEYS)}")
    if case.setup.get("profile", "fresh") != "fresh":
        raise Unsupported("only a fresh profile")
    engine = case.setup.get("engine")
    if engine is not None and (not isinstance(engine, str) or engine not in SETUP_ENGINES):
        raise Unsupported(f"setup engine {engine!r} is not the offline fake engine")
    ceilings = dict(DEFAULT_CEILINGS)
    raw_ceilings = case.setup.get("ceilings")
    if raw_ceilings is not None:
        if not isinstance(raw_ceilings, dict) or set(raw_ceilings) - set(DEFAULT_CEILINGS):
            raise Unsupported("ceilings keys")
        for key, value in raw_ceilings.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise Unsupported("ceilings values must be positive integers")
            ceilings[key] = value
    for step in case.steps:
        kind, value = next(iter(step.items()))
        if kind == "event":
            if not isinstance(value, dict) or set(value) - {
                "app",
                "type",
                "payload",
                "id",
                "occurred_at",
            }:
                raise Unsupported("event keys")
            _pinned_fields(value)  # a malformed pin blocks before any build, not mid-run
        elif kind == "request":
            if not isinstance(value, str) or not value.strip():
                raise Unsupported("request must be a nonempty string")
        elif kind == "restart":
            if value is not True and not (isinstance(value, dict) and set(value) <= {"signal"}):
                raise Unsupported("restart must be true or {signal}")
            if isinstance(value, dict) and value.get("signal") == "kill":
                # The crash path abandons the event loop and its fds; the backup row's
                # restore steps hold locks and databases a dead loop would leak, so the
                # kill restart stays with the runtime entrypoint that implements it.
                raise Unsupported("the backup row admits graceful restarts only")
        elif kind == "engine":
            if not isinstance(value, dict) or set(value) != {"set"}:
                raise Unsupported("engine must be {set: ...}")
            if value["set"] != "fake":
                raise Unsupported("the backup row only ever sets the scripted fake engine")
        elif kind == "backup":
            if value is not True and not isinstance(value, dict):
                raise Unsupported("backup must be true or {root, sabotage}")
            if isinstance(value, dict):
                keys = set(value)
                if keys - {"root", "sabotage"} or not keys:
                    raise Unsupported("backup keys")
                if "sabotage" in value and value["sabotage"] not in SABOTAGE:
                    raise Unsupported("backup sabotage must be database or manifest")
                if "root" in value and not isinstance(value["root"], str):
                    raise Unsupported("backup root must be a name")
        elif kind == "restore":
            if not isinstance(value, dict) or not isinstance(value.get("into"), str):
                raise Unsupported("restore must be {into: name, ...}")
            if set(value) - {"into", "expect", "from", "occupied"}:
                raise Unsupported("restore keys")
            if value.get("expect", "ok") not in EXPECTATIONS:
                raise Unsupported("restore expect must be ok or refuse")
            if "from" in value and not isinstance(value["from"], str):
                raise Unsupported("restore from must be a backup root name")
            if "occupied" in value and value["occupied"] is not True:
                raise Unsupported("restore occupied must be true")
        elif kind == "money":
            if not isinstance(value, dict) or set(value) - {
                "op",
                "attempt",
                "amount",
                "actual",
                "expect",
            }:
                raise Unsupported("money keys")
            if value.get("op") not in MONEY_OPS:
                raise Unsupported("money op")
            if not isinstance(value.get("attempt"), str) or not value["attempt"].strip():
                raise Unsupported("money attempt must be a nonempty string")
            if value["op"] == "reserve" and (
                isinstance(value.get("amount"), bool)
                or not isinstance(value.get("amount"), int)
                or value["amount"] < 1
            ):
                raise Unsupported("money reserve amount must be a positive integer")
            if value["op"] == "settle" and (
                isinstance(value.get("actual"), bool)
                or not isinstance(value.get("actual"), int)
                or value["actual"] < 0
            ):
                raise Unsupported("money settle actual must be a non-negative integer")
            if value.get("expect", "ok") not in EXPECTATIONS:
                raise Unsupported("money expect must be ok or refuse")
        elif kind == "wait":
            if value != "settled" and not (
                isinstance(value, dict)
                and set(value) == {"seconds"}
                and isinstance(value["seconds"], int)
                and not isinstance(value["seconds"], bool)
                and value["seconds"] >= 1
            ):
                raise Unsupported("wait must be settled or {seconds}")
        else:
            raise Unsupported(f"step {kind}")
    for predicate in case.predicates:
        kind, spec = next(iter(predicate.items()))
        if kind == "ledger":
            if not isinstance(spec, dict) or set(spec) - LEDGER_FIELDS:
                raise Unsupported("predicate ledger")
        elif kind == "feed":
            if not isinstance(spec, dict) or set(spec) - FEED_FIELDS:
                raise Unsupported("predicate feed")
        elif kind == "status":
            if not isinstance(spec, dict) or set(spec) != STATUS_PREDICATE_KEYS:
                raise Unsupported("predicate status")
            if not isinstance(spec["path"], str) or not spec["path"]:
                raise Unsupported("status path")
        else:
            raise Unsupported(f"predicate {kind}")
    return ceilings


async def _money_snapshot(store: Path, attempts: list[str], *, at: datetime) -> dict[str, Any]:
    """The budget balances and reservation statuses inside one data directory's database."""
    async with SqliteMonetaryBudget(store) as ledger:
        daily = await ledger.daily(MONEY_SPACE, at=at)
        dispatch = await ledger.dispatch(MONEY_DISPATCH)

        def balances(row: Any) -> dict[str, int] | None:
            if row is None:
                return None
            return {
                "unknown": row.unknown,
                "pending": row.pending,
                "settled": row.settled,
                "available": row.available,
            }

        statuses: dict[str, Any] = {}
        for attempt in attempts:
            reservation = await ledger.get(attempt)
            statuses[attempt] = reservation.status if reservation is not None else None
        return {
            "daily": balances(daily),
            "dispatch": balances(dispatch),
            "attempts": statuses,
        }


async def _domain_snapshot(app: Any) -> dict[str, Any]:
    """The authoritative domain records a restore must bring back: decisions and the
    surface entries (history inlined, so identical bytes read identically). Timers and
    calibration are deliberately excluded — a restart legitimately re-arms or misses
    them, and they are not the restore claim."""
    return {
        "decisions": await v0.records(app, "decisions/"),
        "entries": await v0.records(app, "surface/entries/"),
    }


class _BackupAttempt:
    """One case run across however many generations and data directories it needs."""

    def __init__(
        self,
        case: Case,
        directory: Path,
        root: Path,
        settings: Path,
        box: _EngineBox,
        seconds: float,
        ceilings: dict[str, int],
    ) -> None:
        self.case = case
        self.directory = directory
        self.root = root
        self.data_dir = root / "data"
        self.backups = root / "backups"
        self.targets = root / "targets"
        self.settings = settings
        self.box = box
        self.ceilings = ceilings
        self.deadline = time.monotonic() + seconds
        self._at = datetime.now(UTC)
        """One clock for the whole attempt: every budget daily-ledger call uses it, so a
        run crossing UTC midnight cannot move reservations into the next daily bucket."""
        self.steps = [False] * len(case.steps)
        self.log: list[str] = []
        self.error_lines: list[str] = []
        self.problems: list[str] = []
        self.stalls: list[dict[str, Any]] = []
        self.unsettled = 0
        self.generation: _Generation | None = None
        self.loops: list[asyncio.AbstractEventLoop] = []
        self.ledger_seen: list[dict[str, Any]] = []
        self._snapshot_counts: dict[tuple[int, str], int] = {}
        self.money_attempts: list[str] = []
        self.money_now: dict[str, Any] | None = None
        # Per backup root: what the copy must bring back. A restore from one root is
        # checked against that root's backup-time snapshot, never another root's.
        self.money_at_backup: dict[str, tuple[list[str], dict[str, Any]]] = {}
        self.domain_at_backup: dict[str, dict[str, Any]] = {}
        self.restored_matches = True
        """Every successful restore must reproduce the obligations the backup held."""
        self.domain_matches = True
        """Every successful restore must hold the decisions and entries the backup held."""

    def _left(self) -> float:
        return max(1.0, self.deadline - time.monotonic())

    def _app(self) -> Any:
        if self.generation is None:
            raise RuntimeError("no server generation")
        return self.generation.app

    # -- the same ledger merge the runtime entrypoint keeps across generations

    @staticmethod
    def _ledger_key(entry: Mapping[str, Any]) -> str:
        body = {key: value for key, value in entry.items() if key not in ("cursor", "at")}
        return json.dumps(body, sort_keys=True, default=str)

    def _merge_ledger(self, entries: list[dict[str, Any]]) -> None:
        generation = len(self.loops) - 1
        occurrences: dict[str, int] = {}
        for entry in entries:
            key = self._ledger_key(entry)
            occurrences[key] = occurrences.get(key, 0) + 1
            snapshot = (generation, key)
            if occurrences[key] > self._snapshot_counts.get(snapshot, 0):
                self.ledger_seen.append(entry)
        for key, count in occurrences.items():
            snapshot = (generation, key)
            self._snapshot_counts[snapshot] = max(count, self._snapshot_counts.get(snapshot, 0))

    async def _ledger_request(self) -> list[dict[str, Any]]:
        response = await helpers.request(
            self._app(),
            "GET",
            f"/_local/ledger?space={SPACE}&after=0&limit=10000",
            headers=helpers.AUTH,
        )
        entries = _Attempt._read_object(response).get("entries")
        if not isinstance(entries, list):
            raise RuntimeError("ledger evidence has no entries list")
        return cast(list[dict[str, Any]], entries)

    # -- engine and server lifecycle (the runtime entrypoint's own seams)

    async def _engine_move(self) -> bool:
        app = self._app()
        token = self.settings.with_name("setup-token").read_text(encoding="utf-8").strip()
        response = await helpers.request(
            app,
            "PUT",
            "/_local/engines/main",
            headers={"host": "127.0.0.1", "X-PPMA-Setup-Token": token, **helpers.JSON_HEADERS},
            body=json.dumps(
                {"kind": "openai", "base_url": STUB_URL, "model": "offline-backup"}
            ).encode(),
        )
        return response.status == 200

    def _start_generation(self) -> None:
        loop = asyncio.new_event_loop()
        self.loops.append(loop)
        asyncio.set_event_loop(loop)
        generation = _Generation(self.data_dir, self.settings, self._left())
        loop.run_until_complete(asyncio.wait_for(generation.__aenter__(), timeout=self._left()))
        self.generation = generation

    def _retire_generation(self) -> None:
        generation = self.generation
        if generation is None:
            raise RuntimeError("no server generation")
        loop = self.loops[-1]
        try:
            self._merge_ledger(self._bounded(self._ledger_request()))
        except Exception as exc:
            self.problems.append(
                f"could not snapshot the generation's ledger: {type(exc).__name__}"
            )
        self._bounded(generation.graceful_stop())
        try:
            self._merge_ledger(self._bounded(self._ledger_request()))
        except Exception as exc:
            self.problems.append(
                f"could not snapshot the drained generation's ledger: {type(exc).__name__}"
            )
        loop.close()
        self._collect(generation)
        self.generation = None

    def _collect(self, generation: _Generation) -> None:
        seen = generation.night.seen
        self.problems.extend(seen.problems)
        self.stalls.extend(seen.stalls)
        self.unsettled += seen.unsettled

    def _bounded(self, awaitable: Any) -> Any:
        return self.loops[-1].run_until_complete(asyncio.wait_for(awaitable, timeout=self._left()))

    def _restart(self, index: int) -> None:
        self._retire_generation()
        self._start_generation()
        self.steps[index] = self._bounded(self._server_answers())

    async def _server_answers(self) -> bool:
        try:
            status = await self._status()
        except Exception:
            return False
        return status.get("space") == SPACE

    async def _status(self) -> dict[str, Any]:
        response = await helpers.request(
            self._app(), "GET", f"/_local/status?space={SPACE}", headers=helpers.AUTH
        )
        body = _Attempt._read_object(response)
        body["engine_faults"] = {
            "scripted_calls": dict(self.box.scripted.calls),
            "dead_calls": self.box.dead.attempts,
            "hang_started": self.box.scripted.hang_started,
        }
        return body

    # -- steps

    async def _post_event(self, step: dict[str, Any]) -> bool:
        message = _message(step)
        if message is None:
            return False
        pins = _pinned_fields(step["event"])
        if pins:
            message = message.model_copy(update=pins)
        response = await app_post(self._app(), message)
        return response.status == 202

    async def _post_request(self, value: str) -> bool:
        response = await helpers.request(
            self._app(),
            "POST",
            "/_local/requests",
            headers=HEADERS,
            body=json.dumps({"text": value}).encode(),
        )
        return response.status == 202

    async def _do_backup(self, value: Any) -> bool:
        root_name = value.get("root") if isinstance(value, dict) else None
        root = _root(self.backups, root_name)
        if isinstance(value, dict) and "sabotage" in value:
            # Sabotage the root's current copy in place so a later restore must refuse it.
            copy = find_copy(root)
            if value["sabotage"] == "database":
                database = copy / "ppma.sqlite"
                raw = bytearray(database.read_bytes())
                raw[len(raw) // 2] ^= 0xFF
                database.write_bytes(bytes(raw))
            else:
                manifest_path = copy / MANIFEST
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                manifest["schema"] = SCHEMA_VERSION + 1
                manifest_path.write_text(json.dumps(manifest), encoding="utf-8")
            return True
        report = await asyncio.to_thread(backup_once, root, self.data_dir)
        if report.outcome != "ok":
            self.log.append(f"backup failed: {report.error}")
            return False
        await self._refresh_money(backup=True, root=root_name or "default")
        self.domain_at_backup[root_name or "default"] = await _domain_snapshot(self._app())
        return True

    def _do_restore(self, index: int, value: dict[str, Any]) -> None:
        expect_refuse = value.get("expect") == "refuse"
        target = self.targets / value["into"]
        if value.get("occupied") is True:
            target.mkdir(parents=True, exist_ok=True)
            (target / "sentinel.txt").write_text("not the owner's data\n", encoding="utf-8")
        source = _root(self.backups, value.get("from"))
        root_name = value.get("from") or "default"
        try:
            restore_into(source, target)
        except (BackupError, DataDirInUse) as exc:
            # Only the product's own documented refusals count; a programming error in
            # the restore path must fail the step, not read as the refusal the case wanted.
            if not expect_refuse:
                self.log.append(f"restore refused unexpectedly: {type(exc).__name__}")
                self.steps[index] = False
                return
            if value.get("occupied") is True:
                sentinel = target / "sentinel.txt"
                if not sentinel.is_file() or sentinel.read_text(encoding="utf-8") != (
                    "not the owner's data\n"
                ):
                    self.problems.append("a refused restore damaged the occupied target")
                # DataDir's empty layout (a zero-byte ppma.sqlite) is created by the
                # refusal path itself; only a non-empty database would be real damage.
                database = target / "ppma.sqlite"
                if database.is_file() and database.stat().st_size > 0:
                    self.problems.append("a refused restore wrote a database over the target")
            self.steps[index] = True
            return
        if expect_refuse:
            self.log.append("restore succeeded where the case declared a refusal")
            self.steps[index] = False
            return
        # A successful restore: retire the generation, run the next one on the restored copy.
        self._retire_generation()
        self.data_dir = target
        self._start_generation()
        self.steps[index] = self._bounded(self._server_answers())
        if self.steps[index]:
            self._check_restored(root_name)

    def _check_restored(self, root_name: str) -> None:
        """The restored copy must hold exactly what the named root's backup held."""
        attempts_snapshot = self.money_at_backup.get(root_name)
        if attempts_snapshot is not None:
            attempts, snapshot = attempts_snapshot
            seen = self._bounded(
                _money_snapshot(self.data_dir / "ppma.sqlite", list(attempts), at=self._at)
            )
            if seen != snapshot:
                self.restored_matches = False
                self.problems.append(
                    "the restored copy's budget obligations differ from the backup's"
                )
        self.money_now = self._bounded(
            _money_snapshot(self.data_dir / "ppma.sqlite", self.money_attempts, at=self._at)
        )
        domain_snapshot = self.domain_at_backup.get(root_name)
        if domain_snapshot is not None:
            seen_domain = self._bounded(_domain_snapshot(self._app()))
            if seen_domain != domain_snapshot:
                self.domain_matches = False
                self.problems.append("the restored copy's domain state differs from the backup's")

    async def _refresh_money(self, *, backup: bool = False, root: str = "default") -> None:
        if not self.money_attempts or not (self.data_dir / "ppma.sqlite").is_file():
            return
        self.money_now = await _money_snapshot(
            self.data_dir / "ppma.sqlite", self.money_attempts, at=self._at
        )
        if backup:
            self.money_at_backup[root] = (list(self.money_attempts), self.money_now)

    async def _do_money(self, value: dict[str, Any]) -> bool:
        expect_refuse = value.get("expect") == "refuse"
        attempt = value["attempt"].strip()
        if attempt not in self.money_attempts:
            self.money_attempts.append(attempt)
        try:
            async with SqliteMonetaryBudget(self.data_dir / "ppma.sqlite") as ledger:
                if value["op"] == "reserve":
                    await ledger.reserve(
                        MONEY_SPACE,
                        MONEY_DISPATCH,
                        attempt,
                        at=self._at,
                        daily_ceiling=self.ceilings["daily"],
                        dispatch_ceiling=self.ceilings["dispatch"],
                        amount=value["amount"],
                    )
                elif value["op"] == "mark_unknown":
                    await ledger.mark_unknown(attempt)
                elif value["op"] == "settle":
                    await ledger.settle(attempt, actual=value["actual"])
                else:
                    await ledger.release_unsent(attempt)
        except (MonetaryBudgetExhausted, MonetaryBudgetConflict):
            return expect_refuse
        return not expect_refuse

    async def _step(self, index: int) -> None:
        step = self.case.steps[index]
        kind, value = next(iter(step.items()))
        if kind == "event":
            self.steps[index] = await self._post_event(step)
        elif kind == "request":
            self.steps[index] = await self._post_request(str(value))
        elif kind == "engine":
            self.steps[index] = await self._engine_move()
        elif kind == "backup":
            self.steps[index] = await self._do_backup(value)
        elif kind == "money":
            self.steps[index] = await self._do_money(value)
            await self._refresh_money()
        elif kind == "wait":
            if value == "settled":
                await self.generation.night.settle("settle")  # type: ignore[union-attr]
                self.steps[index] = True
            else:
                await asyncio.sleep(min(float(value["seconds"]), self._left()))
                self.steps[index] = True

    def play(self) -> None:
        try:
            self._start_generation()
        except Exception as exc:
            raise _BuildFailed(type(exc).__name__) from exc
        for index, step in enumerate(self.case.steps):
            kind, value = next(iter(step.items()))
            try:
                if kind == "restart":
                    self._restart(index)
                elif kind == "restore":
                    self._do_restore(index, cast(dict[str, Any], value))
                else:
                    self.loops[-1].run_until_complete(
                        asyncio.wait_for(self._step(index), timeout=self._left())
                    )
            except Exception as exc:
                self.steps[index] = False
                self.log.append(f"step {index + 1} failed: {type(exc).__name__}: {exc}")
                return
            if not self.steps[index]:
                self.log.append(f"step {index + 1} failed; later steps not run")
                return
        if self.case.steps[-1] != {"wait": "settled"}:
            with contextlib.suppress(Exception):
                self._bounded(self._implicit_settle())

    async def _implicit_settle(self) -> None:
        if self.generation is not None:
            await self.generation.night.settle("final settle")

    def finish(self) -> dict[str, Any]:
        generation = self.generation
        if generation is None:
            return {"blocked": "no server generation survived the case"}
        loop = self.loops[-1]
        failure: dict[str, Any] | None = None
        try:
            self._bounded(self._implicit_settle())
            evidence = self._bounded(self._read_evidence())
            self._merge_ledger(evidence.get("ledger", []))
            evidence["ledger"] = list(self.ledger_seen)
        except TimeoutError:
            evidence = {"ledger": list(self.ledger_seen), "feed": [], "status": {}, "flow": None}
            failure = {"blocked": "final settle or evidence read timed out", "calls_used": 0}
        except Exception as exc:
            evidence = {"ledger": list(self.ledger_seen), "feed": [], "status": {}, "flow": None}
            failure = {
                "blocked": f"final settle or evidence read failed: {type(exc).__name__}",
                "calls_used": 0,
            }
        finally:
            with contextlib.suppress(Exception):
                self._bounded(generation.graceful_stop())
            loop.close()
            self._collect(generation)
            self.generation = None
        self._write_evidence(evidence)
        if failure is not None:
            return failure
        missing = [name for name in REQUIRED_FILES if not (self.directory / name).is_file()]
        if missing:
            return {"blocked": f"evidence missing: {', '.join(missing)}"}
        return {}

    async def _read_evidence(self) -> dict[str, Any]:
        app = self._app()
        ledger = await self._ledger_request()
        response = await helpers.request(app, "GET", "/_local/feed", headers=helpers.AUTH)
        if response.status != 200:
            raise RuntimeError(f"feed evidence route answered {response.status}")
        body = json.loads(response.body)
        if not isinstance(body, list):
            raise RuntimeError("feed evidence has no list")
        status = await self._status()
        status["money"] = self.money_now
        status["restored"] = {
            "balances_match": self.restored_matches,
            "domain_match": self.domain_matches,
        }
        return {"ledger": ledger, "feed": body, "status": status, "flow": None}

    def _write_evidence(self, evidence: Mapping[str, Any]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        files: dict[str, Any] = {
            "ledger.json": evidence.get("ledger", []),
            "feed.json": evidence.get("feed", []),
            "status.json": evidence.get("status", {}),
        }
        for name, value in files.items():
            (self.directory / name).write_text(json.dumps(value, indent=1), encoding="utf-8")
        lines = [
            *self.log,
            *(f"error: {line}" for line in self.error_lines),
            *(f"problem: {line}" for line in self.problems),
            *(f"stall: {json.dumps(stall, sort_keys=True)}" for stall in self.stalls),
            f"unsettled: {self.unsettled}",
        ]
        (self.directory / "log.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _predicates(attempt: _BackupAttempt, case: Case) -> list[bool]:
    ledger = json.loads((attempt.directory / "ledger.json").read_text(encoding="utf-8"))
    feed = json.loads((attempt.directory / "feed.json").read_text(encoding="utf-8"))
    status = json.loads((attempt.directory / "status.json").read_text(encoding="utf-8"))
    results = []
    for predicate in case.predicates:
        kind, spec = next(iter(predicate.items()))
        if kind == "ledger":
            results.append(
                _counted(
                    spec,
                    sum(1 for row in ledger if isinstance(row, dict) and ledger_matches(row, spec)),
                )
            )
        elif kind == "feed":
            results.append(
                _counted(
                    spec,
                    sum(1 for row in feed if isinstance(row, dict) and feed_matches(row, spec)),
                )
            )
        else:
            results.append(_same(_Attempt._dotted(status, spec["path"]), spec["value"]))
    return results


def run_case(case: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """The runner's entrypoint (``case_worker``): one attempt of ``case`` on the offline row."""
    checked = Case.model_validate(case)
    if context.get("backend") != "fake" or context.get("agent") != "fake":
        return blocked("the backup entrypoint runs the fake row alone", calls=0)
    if context.get("max_calls") != 0:
        return blocked("the offline row spends no calls", calls=0)
    artifact_dir = context.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        raise ValueError("the runner gives every attempt an artifact directory")
    try:
        ceilings = _admit(checked)
    except Unsupported as exc:
        return blocked(f"unsupported case: {exc}", calls=0)
    box = _EngineBox(_ScriptedEngine(0, None))
    seconds = max(30.0, checked.budget.minutes * 60 - RESERVE_SECONDS)
    with (
        tempfile.TemporaryDirectory(prefix="ppma-backup-case-") as tmp,
        tempfile.TemporaryDirectory(prefix="ppma-backup-cfg-") as cfg,
        _patched_build(box),
        driver.capture_errors() as errors,
    ):
        attempt = _BackupAttempt(
            checked,
            Path(artifact_dir),
            Path(tmp),
            Path(cfg) / "engines.json",
            box,
            seconds,
            ceilings,
        )
        attempt.error_lines = errors.lines
        try:
            attempt.play()
        except _BuildFailed as exc:
            return blocked(f"the row could not be built: {exc}", calls=0)
        declined = attempt.finish()
        if "blocked" in declined:
            return declined
        receipt = {
            "steps": attempt.steps,
            "predicates": _predicates(attempt, checked),
            "hard_invariants": all(attempt.steps) and not attempt.problems,
            "calls_used": 0,
        }
        if not receipt["hard_invariants"]:
            code = "step_failed" if not all(attempt.steps) else "driver_problem"
            receipt["failure_code"] = code
        return receipt
