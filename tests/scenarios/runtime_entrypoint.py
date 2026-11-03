"""Run a declarative outage, delivery or crash-recovery case on the offline runtime row (#2048).

The runtime entrypoint for the weekly rollback-safety cases (``runtime-engine-outage`` and
``runtime-delivery-recovery``). It builds the default path on a fresh data directory with a
*configured* engine seam — ``agent="configured"``, a settings file and an in-memory secret
store, exactly as ``tests/api/test_engine_outage_recovery.py`` does — and plays the steps a
weekly recovery case declares:

- ``event: {app, type, payload, id?, occurred_at?}`` -> ``POST /v0/spaces/me/messages``;
- ``request: "<text>"`` -> ``POST /_local/requests``;
- ``engine: {set: fake}`` switches the main slot to the scripted offline engine,
  ``{set: dead_url}`` points it at an address nothing answers (every ask fails transiently,
  like a dropped connection), and ``{set: restore}`` puts back the working engine saved by the
  case's last ``fake`` step — each through the real ``PUT /_local/engines/main`` route, the
  real ``EngineManager`` (saved/remembered settings, hot swap, no restart) and the real
  runtime park loop that keeps accepted work pending while its engine is down (#679);
- ``restart: true`` (or ``{signal: term}``) stops the server gracefully and starts a new one
  on the same data directory; ``{signal: kill}`` abandons the event loop with the lifespan
  still open — no shutdown, no cancellation cleanup, in-flight asks die with it — which is
  what the crashed process could not do either;
- ``wait: settled`` is the soak's barrier (``Night.settle``); ``wait: {seconds: n}`` is a wall
  wait; ``wait: {until: <predicate>, seconds?: n}`` polls one ``status`` or ``ledger``
  predicate until it holds.

Faults are injected at the engine boundary, the checked-in offline seam: for the two loopback
stub URLs this module patches ``EngineManager._build`` (restored afterwards, as
``test_engine_outage_recovery.py`` does) to return a scripted agent — never a socket. The
scripted agent answers what the runtime asks (the shared ``tests/runtime/helpers`` defaults),
refuses its first ``setup.engine_faults.transient`` asks with a transient 429-style failure
(exercising HyperAgent's one bounded retry level, ADR-0028 §6), or hangs the first
``setup.engine_faults.hang_on`` ask until its loop dies, pinning the crash window to a named
boundary. Everything above the seam — routing, the call policy, the breaker, the lanes, the
park loop, the ingestor, the Committer over real SQLite — is the product's own.

Only the ``fake`` row is admitted: there is no real network, no provider and no CLI here, so
``calls_used`` is always 0. Every attempt writes the four files the invariants require
(spec §7.3) — ``ledger.json``, ``feed.json``, ``status.json``, ``log.txt`` — from the final
server generation, plus ``flow.json`` when the flow route answered. A case this entrypoint
cannot execute faithfully (an unsupported step, predicate, setup key or engine move) is
refused before anything is built, never half run.
"""

from __future__ import annotations

import asyncio
import contextlib
import gc
import json
import re
import tempfile
import time
import warnings
from collections.abc import Awaitable, Iterator, Mapping
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import httpx

from ppma.bootstrap import build
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import TransientInferenceError
from ppma_contracts.ids import ULID_PATTERN
from tests.api import helpers
from tests.hyper_agent.test_engine_runtime import MemorySecrets
from tests.runtime.helpers import fake_agent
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
from tests.scenarios.schema import Case
from tests.soak import driver
from tests.soak.apps import HEADERS, InboxUser
from tests.soak.apps import post as app_post

SPACE = "me"
RESERVE_SECONDS = 15.0
"""Of ``budget.minutes``: kept back for the evidence reads and the shutdown."""
SETUP_KEYS = frozenset({"profile", "engine", "engine_faults"})
FAULT_KEYS = frozenset({"transient", "hang_on"})
ENGINE_MOVES = frozenset({"fake", "dead_url", "restore"})
SETUP_ENGINES = frozenset({"fake"})
"""The only engine a fresh runtime row can start with: the scripted offline one."""
STATUS_PREDICATE_KEYS = frozenset({"path", "value"})
STUB_URL = "http://127.0.0.1:9/runtime-stub/v1"
"""The working engine's URL; ``_build`` maps it to the scripted agent, so nothing connects."""
DEAD_URL = "http://127.0.0.1:9/runtime-dead/v1"
"""The dead engine's URL; ``_build`` maps it to an agent whose every ask fails transiently."""
POLL_SECONDS = 0.2


class Unsupported(ValueError):
    """A case this entrypoint cannot execute as declared: the attempt is BLOCKED, never run."""


class _BuildFailed(RuntimeError):
    """The first server generation could not be built: the row is BLOCKED, like live_entrypoint."""


class _EvidenceReadError(RuntimeError):
    """A status or ledger route failed or returned a shape that is not evidence."""


def _pinned_fields(value: dict[str, Any]) -> dict[str, Any]:
    """The optional ``id``/``occurred_at`` an ``event`` step pins, validated before any build."""
    pinned: dict[str, Any] = {}
    raw_id = value.get("id")
    if raw_id is not None:
        if not isinstance(raw_id, str) or re.fullmatch(ULID_PATTERN, raw_id) is None:
            raise Unsupported("event id must be a ULID")
        pinned["id"] = raw_id
    raw_at = value.get("occurred_at")
    if raw_at is not None:
        if not isinstance(raw_at, str):
            raise Unsupported("event occurred_at must be an ISO 8601 string")
        try:
            at = datetime.fromisoformat(raw_at)
        except ValueError as exc:
            raise Unsupported("event occurred_at must be an ISO 8601 string") from exc
        if at.tzinfo is None:
            raise Unsupported("event occurred_at must carry a timezone")
        pinned["occurred_at"] = at
    return pinned


# ---------------------------------------------------------------- the scripted engines


class _ScriptedEngine:
    """The offline engine behind the configured seam; its state survives server restarts."""

    def __init__(self, transient: int, hang_on: str | None) -> None:
        self._transient_left = transient
        self._hang_on = hang_on
        self._hung = False
        self._worker = fake_agent()
        self.calls: dict[str, int] = {}
        self.hang_started: str | None = None

    @property
    def name(self) -> str:
        return "runtime-stub"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.calls[request.task] = self.calls.get(request.task, 0) + 1
        if self._transient_left > 0:
            # A 429-style refusal: transient, counted, bounded by the call policy above.
            self._transient_left -= 1
            error = TransientInferenceError("stub engine: transient 429-style failure")
            error.calls = 1
            raise error
        if self._hang_on is not None and not self._hung and request.task == self._hang_on:
            # The crash window: this ask never returns until its event loop dies.
            self._hung = True
            self.hang_started = request.task
            await asyncio.Event().wait()
        return await self._worker.ask(request)


class _DeadEngine:
    """An address nothing answers: every ask fails transiently, like a dropped connection."""

    def __init__(self) -> None:
        self.attempts = 0

    @property
    def name(self) -> str:
        return "runtime-dead"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.attempts += 1
        await asyncio.sleep(0)
        error = TransientInferenceError("dead engine: nothing answers at this address")
        error.calls = 1
        raise error


class _EngineBox:
    """One engine pair per attempt, shared by every server generation the case builds."""

    def __init__(self, engine: _ScriptedEngine) -> None:
        self.scripted = engine
        self.dead = _DeadEngine()


@contextlib.contextmanager
def _patched_build(box: _EngineBox) -> Iterator[None]:
    """Map the two stub URLs to the offline engines; restore the real builder afterwards."""

    original = EngineManager._build

    def patched(self: EngineManager, value: dict[str, Any], secret: str | None) -> Any:
        if value.get("kind") is None:
            return None
        if value.get("base_url") == STUB_URL:
            return box.scripted
        if value.get("base_url") == DEAD_URL:
            return box.dead
        return original(self, value, secret)

    EngineManager._build = patched  # type: ignore[method-assign]
    try:
        yield
    finally:
        EngineManager._build = original  # type: ignore[method-assign]


# ---------------------------------------------------------------- admission


def _admit(case: Case) -> tuple[int, str | None]:
    """Refuse, before any build, what this entrypoint would not run faithfully.

    Returns ``(transient_failures, hang_on_task)`` from the declared ``engine_faults``.
    """
    if case.fixtures:
        raise Unsupported("fixtures/imports are not part of the runtime row")
    if not case.steps:
        raise Unsupported("at least one step")
    if set(case.setup) - SETUP_KEYS:
        raise Unsupported(f"setup keys {sorted(set(case.setup) - SETUP_KEYS)}")
    if case.setup.get("profile", "fresh") != "fresh":
        raise Unsupported("only a fresh profile")
    engine = case.setup.get("engine")
    if engine is not None and (not isinstance(engine, str) or engine not in SETUP_ENGINES):
        raise Unsupported(f"setup engine {engine!r} is not the offline fake engine")
    transient = 0
    hang_on: str | None = None
    faults = case.setup.get("engine_faults")
    if faults is not None:
        if not isinstance(faults, dict) or set(faults) - FAULT_KEYS:
            raise Unsupported("engine_faults keys")
        raw_transient = faults.get("transient", 0)
        if type(raw_transient) is not int or isinstance(raw_transient, bool) or raw_transient < 0:
            raise Unsupported("engine_faults.transient must be a non-negative integer")
        transient = raw_transient
        raw_hang = faults.get("hang_on")
        if raw_hang is not None and (not isinstance(raw_hang, str) or not raw_hang.strip()):
            raise Unsupported("engine_faults.hang_on must be a task name")
        hang_on = raw_hang.strip() if isinstance(raw_hang, str) else None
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
        elif kind == "engine":
            if not isinstance(value, dict) or set(value) != {"set"}:
                raise Unsupported("engine must be {set: ...}")
            if value["set"] not in ENGINE_MOVES:
                raise Unsupported(f"engine set {value['set']!r} is not an offline-row move")
        elif kind == "wait":
            _wait_until(value)  # raises Unsupported on a shape the runner could not execute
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
    return transient, hang_on


def _wait_until(value: Any) -> dict[str, Any] | None:
    """The ``until`` predicate of a ``wait`` step, or ``None`` for the other wait forms."""
    if value == "settled":
        return None
    if isinstance(value, dict) and set(value) == {"seconds"}:
        if type(value["seconds"]) is not int or value["seconds"] < 1:
            raise Unsupported("wait seconds must be a positive integer")
        return None
    if not isinstance(value, dict) or "until" not in value:
        raise Unsupported("wait must be settled, {seconds} or {until: ...}")
    until = value["until"]
    if not isinstance(until, dict) or len(until) != 1:
        raise Unsupported("wait until must be one predicate")
    kind, spec = next(iter(until.items()))
    if kind not in ("status", "ledger"):
        raise Unsupported(f"wait until predicate {kind}")
    if kind == "status" and (not isinstance(spec, dict) or set(spec) != STATUS_PREDICATE_KEYS):
        raise Unsupported("wait until status")
    if kind == "ledger" and (not isinstance(spec, dict) or set(spec) - LEDGER_FIELDS):
        raise Unsupported("wait until ledger")
    if "seconds" in value and (type(value["seconds"]) is not int or value["seconds"] < 1):
        raise Unsupported("wait seconds must be a positive integer")
    return until


# ---------------------------------------------------------------- one server generation


class _Generation:
    """One server on the case's data directory: the app, its lifespan and the soak barrier."""

    def __init__(self, data_dir: Path, settings: Path, seconds: float) -> None:
        self.app = build(
            "default",
            data_dir=data_dir,
            agent="configured",
            engine_settings_path=settings,
            engine_secrets=MemorySecrets(),
            agent_clear=("health", "financial", "personal"),
        )
        self._lifespan = self.app.router.lifespan_context(self.app)
        self.night = driver.Night(
            self.app,
            stall_seconds=max(5.0, seconds / 2),
            phase_timeout=seconds,
            drain_timeout=max(30.0, seconds),
            apps={},
            user=InboxUser(),
            manifests=[],
        )

    async def __aenter__(self) -> _Generation:
        await self._lifespan.__aenter__()
        return self

    async def graceful_stop(self) -> None:
        await self._lifespan.__aexit__(None, None, None)


# ---------------------------------------------------------------- the attempt


class _Attempt:
    """One case run: the steps across however many server generations they need."""

    def __init__(
        self,
        case: Case,
        directory: Path,
        data_dir: Path,
        settings: Path,
        box: _EngineBox,
        seconds: float,
    ) -> None:
        self.case = case
        self.directory = directory
        self.data_dir = data_dir
        self.settings = settings
        self.box = box
        self.deadline = time.monotonic() + seconds
        self.steps = [False] * len(case.steps)
        self.log: list[str] = []
        self.error_lines: list[str] = []
        self.problems: list[str] = []
        self.stalls: list[dict[str, Any]] = []
        self.unsettled = 0
        self.generation: _Generation | None = None
        self.loops: list[asyncio.AbstractEventLoop] = []
        self.ledger_seen: list[dict[str, Any]] = []
        """Every ledger entry any generation committed, merged in the order first seen: the
        diagnostic tap is per-process memory, so a restarted server alone would hide what the
        crashed generation accepted and committed before it died."""
        self._snapshot_counts: dict[tuple[int, str], int] = {}
        """Per-generation occurrence counts: repeated snapshots dedupe, duplicate commits do not."""
        self.saved_engine: dict[str, Any] | None = None
        """The working main slot saved by ``{set: fake}``, for ``{set: restore}``."""

    def _left(self) -> float:
        return max(1.0, self.deadline - time.monotonic())

    def _collect(self, generation: _Generation) -> None:
        seen = generation.night.seen
        self.problems.extend(seen.problems)
        self.stalls.extend(seen.stalls)
        self.unsettled += seen.unsettled

    @staticmethod
    def _ledger_key(entry: Mapping[str, Any]) -> str:
        """The stable content used to compare snapshots, excluding per-process cursor/time."""
        body = {key: value for key, value in entry.items() if key not in ("cursor", "at")}
        return json.dumps(body, sort_keys=True, default=str)

    def _merge_ledger(self, entries: list[dict[str, Any]]) -> None:
        """Add only rows beyond the last snapshot of this generation, preserving real duplicates."""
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

    def _app(self) -> Any:
        if self.generation is None:
            raise RuntimeError("no server generation")
        return self.generation.app

    def _setup_token(self) -> str:
        return self.settings.with_name("setup-token").read_text(encoding="utf-8").strip()

    async def _engine_move(self, move: str) -> bool:
        app = self._app()
        token = self._setup_token()
        if move == "restore":
            if self.saved_engine is None:
                raise RuntimeError("restore before any engine was saved")
            payload = {
                "kind": self.saved_engine.get("kind"),
                "base_url": self.saved_engine.get("base_url"),
                "model": self.saved_engine.get("model"),
            }
        else:
            if self.saved_engine is None:
                response = await helpers.request(
                    app,
                    "GET",
                    "/_local/engines",
                    headers={"host": "127.0.0.1", "X-PPMA-Setup-Token": token},
                )
                if response.status != 200:
                    raise RuntimeError(f"GET /_local/engines answered {response.status}")
                views = json.loads(response.body)
                self.saved_engine = next(v for v in views if v.get("slot") == "main")
            url = STUB_URL if move == "fake" else DEAD_URL
            payload = {"kind": "openai", "base_url": url, "model": "offline-runtime"}
        response = await helpers.request(
            app,
            "PUT",
            "/_local/engines/main",
            headers={"host": "127.0.0.1", "X-PPMA-Setup-Token": token, **helpers.JSON_HEADERS},
            body=json.dumps(payload).encode(),
        )
        if response.status == 200 and move == "fake":
            # Restore the working engine, not the unconfigured slot that preceded its first setup.
            self.saved_engine = dict(payload)
        return response.status == 200

    @staticmethod
    def _read_object(response: Any) -> dict[str, Any]:
        if response.status != 200:
            raise _EvidenceReadError(f"evidence route answered {response.status}")
        try:
            body = json.loads(response.body)
        except (TypeError, ValueError) as exc:
            raise _EvidenceReadError("evidence route returned malformed JSON") from exc
        if not isinstance(body, dict):
            raise _EvidenceReadError("evidence route returned a non-object")
        return cast(dict[str, Any], body)

    async def _status(self) -> dict[str, Any]:
        response = await helpers.request(
            self._app(), "GET", f"/_local/status?space={SPACE}", headers=helpers.AUTH
        )
        body = self._read_object(response)
        body["engine_faults"] = {
            "scripted_calls": dict(self.box.scripted.calls),
            "dead_calls": self.box.dead.attempts,
            "hang_started": self.box.scripted.hang_started,
        }
        return body

    async def _ledger(self) -> list[dict[str, Any]]:
        response = await helpers.request(
            self._app(),
            "GET",
            f"/_local/ledger?space={SPACE}&after=0&limit=10000",
            headers=helpers.AUTH,
        )
        entries = self._read_object(response).get("entries")
        if not isinstance(entries, list):
            raise _EvidenceReadError("ledger evidence has no entries list")
        return entries

    @staticmethod
    def _dotted(document: Any, dotted: str) -> Any:
        """Walk a dotted path; ``/_local/status`` names some keys with dots of their own
        (``inference.tasks`` is keyed by task, e.g. ``ingest.gate``), so each step prefers the
        longest join that names a real key."""
        parts = dotted.split(".")
        value = document
        index = 0
        while index < len(parts):
            if not isinstance(value, dict):
                return None
            for end in range(len(parts), index, -1):
                key = ".".join(parts[index:end])
                if key in value:
                    value = value[key]
                    index = end
                    break
            else:
                return None
        return value

    async def _until(self, until: dict[str, Any], window: float) -> bool:
        """Poll one predicate until it holds or the window closes (spec §5.3 ``wait_timeout``)."""
        deadline = time.monotonic() + min(window, self._left())
        kind, spec = next(iter(until.items()))
        while time.monotonic() < deadline:
            try:
                if kind == "status":
                    if _same(self._dotted(await self._status(), spec["path"]), spec["value"]):
                        return True
                elif _counted(
                    spec,
                    sum(
                        1
                        for row in await self._ledger()
                        if isinstance(row, dict) and ledger_matches(row, spec)
                    ),
                ):
                    return True
            except _EvidenceReadError:
                pass  # A restarting route is not yet evidence; never count it as an empty ledger.
            await asyncio.sleep(POLL_SECONDS)
        return False

    async def _step(self, index: int) -> None:
        step = self.case.steps[index]
        kind, value = next(iter(step.items()))
        phase = f"step {index + 1} ({kind})"
        if kind == "event":
            message = _message(step)
            if message is None:
                self.steps[index] = False
                return
            pins = _pinned_fields(value)
            if pins:
                message = message.model_copy(update=pins)
            response = await app_post(self._app(), message)
            self.steps[index] = response.status == 202
        elif kind == "request":
            response = await helpers.request(
                self._app(),
                "POST",
                "/_local/requests",
                headers=HEADERS,
                body=json.dumps({"text": str(value)}).encode(),
            )
            self.steps[index] = response.status == 202
        elif kind == "engine":
            self.steps[index] = await self._engine_move(str(value["set"]))
        elif kind == "wait":
            if value == "settled":
                await self.generation.night.settle(phase)  # type: ignore[union-attr]
                self.steps[index] = True
            elif isinstance(value, dict) and "until" in value:
                window = value.get("seconds", self._left())
                until = _wait_until(value)
                assert until is not None  # the "until" in value shape returns the predicate
                self.steps[index] = await self._until(until, float(window))
            else:
                await asyncio.sleep(min(float(value["seconds"]), self._left()))
                self.steps[index] = True

    # -- restarts: each generation runs on its own event loop, like a real process

    def _bounded[T](self, awaitable: Awaitable[T]) -> T:
        """Run one restart/finalization awaitable inside the attempt's remaining wall budget."""
        return self.loops[-1].run_until_complete(asyncio.wait_for(awaitable, timeout=self._left()))

    def _start_generation(self) -> None:
        loop = asyncio.new_event_loop()
        self.loops.append(loop)
        asyncio.set_event_loop(loop)
        generation = _Generation(self.data_dir, self.settings, self._left())
        self._bounded(generation.__aenter__())
        self.generation = generation

    def _retire_generation(self, kill: bool) -> None:
        """Close the current generation's loop; for ``kill`` abandon it like a dead process."""
        generation = self.generation
        if generation is None:
            raise RuntimeError("no server generation")
        loop = self.loops[-1]
        # The tap dies with the process: keep what this generation committed before it goes.
        try:
            self._merge_ledger(self._bounded(self._ledger()))
        except Exception as exc:
            self.problems.append(
                f"could not snapshot the generation's ledger: {type(exc).__name__}"
            )
        if kill:
            # The crash: no graceful stop, no task cancellation, the lifespan never exits.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                loop.close()
        else:
            self._bounded(generation.graceful_stop())
            # Shutdown may drain and commit accepted work: merge what the old tap saw after it too.
            try:
                self._merge_ledger(self._bounded(self._ledger()))
            except Exception as exc:
                self.problems.append(
                    f"could not snapshot the drained generation's ledger: {type(exc).__name__}"
                )
            loop.close()
        self._collect(generation)
        self.generation = None
        if kill:
            # A dead process releases every fd it held: dropping the last reference (the
            # lifespan keeps the data-dir lock open) and collecting closes them, so the next
            # generation can take the same lock and database.
            del generation
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                gc.collect()

    def _restart(self, index: int, kill: bool) -> None:
        self._retire_generation(kill)
        self._start_generation()
        self.steps[index] = self._bounded(self._server_answers())

    async def _server_answers(self) -> bool:
        try:
            status = await self._status()
        except Exception:
            return False
        return status.get("space") == SPACE

    async def _implicit_settle(self) -> None:
        if self.generation is not None:
            await self.generation.night.settle("final settle")

    def play(self) -> None:
        try:
            self._start_generation()
        except Exception as exc:
            raise _BuildFailed(type(exc).__name__) from exc
        for index, step in enumerate(self.case.steps):
            kind, value = next(iter(step.items()))
            try:
                if kind == "restart":
                    kill = isinstance(value, dict) and value.get("signal") == "kill"
                    self._restart(index, kill)
                else:
                    self.loops[-1].run_until_complete(
                        asyncio.wait_for(self._step(index), timeout=self._left())
                    )
            except Exception as exc:
                self.steps[index] = False
                self.log.append(f"step {index + 1} failed: {type(exc).__name__}")
                return
            if not self.steps[index]:
                self.log.append(f"step {index + 1} failed; later steps not run")
                return
        if self.case.steps[-1] != {"wait": "settled"}:  # spec §5.3: an implicit final settle
            try:
                self._bounded(self._implicit_settle())
            except Exception as exc:
                self.problems.append(f"final settle failed: {type(exc).__name__}")

    def finish(self) -> dict[str, Any]:
        """Read the evidence off the final generation and stop it gracefully."""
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
        ledger = await self._ledger()
        feed: list[dict[str, Any]] = []
        response = await helpers.request(app, "GET", "/_local/feed", headers=helpers.AUTH)
        if response.status != 200:
            raise _EvidenceReadError(f"feed evidence route answered {response.status}")
        try:
            body = json.loads(response.body)
        except (TypeError, ValueError) as exc:
            raise _EvidenceReadError("feed evidence route returned malformed JSON") from exc
        if not isinstance(body, list):
            raise _EvidenceReadError("feed evidence has no list")
        feed = body
        status = await self._status()
        flow: dict[str, Any] | None = None
        with contextlib.suppress(ValueError, httpx.RequestError):
            policy = await helpers.request(
                app, "GET", f"/v0/spaces/{SPACE}/flow", headers=helpers.AUTH
            )
            if policy.status == 200 and isinstance(json.loads(policy.body), dict):
                flow = json.loads(policy.body)
        return {"ledger": ledger, "feed": feed, "status": status, "flow": flow}

    def _write_evidence(self, evidence: Mapping[str, Any]) -> None:
        self.directory.mkdir(parents=True, exist_ok=True)
        files: dict[str, Any] = {
            "ledger.json": evidence.get("ledger", []),
            "feed.json": evidence.get("feed", []),
            "status.json": evidence.get("status", {}),
        }
        if evidence.get("flow") is not None:
            files["flow.json"] = evidence["flow"]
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


# ---------------------------------------------------------------- predicates and receipt


def _predicates(attempt: _Attempt, case: Case) -> list[bool]:
    """Each declared predicate against the evidence the final generation wrote."""
    ledger_path = attempt.directory / "ledger.json"
    status_path = attempt.directory / "status.json"
    feed_path = attempt.directory / "feed.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.is_file() else []
    status = json.loads(status_path.read_text(encoding="utf-8")) if status_path.is_file() else {}
    feed = json.loads(feed_path.read_text(encoding="utf-8")) if feed_path.is_file() else []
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
        elif kind == "status":
            results.append(_same(_Attempt._dotted(status, spec["path"]), spec["value"]))
        else:
            results.append(False)
    return results


def run_case(case: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """The runner's entrypoint (``case_worker``): one attempt of ``case`` on the offline row."""
    checked = Case.model_validate(case)
    if context.get("backend") != "fake" or context.get("agent") != "fake":
        return blocked("the runtime entrypoint runs the fake row alone", calls=0)
    if context.get("max_calls") != 0:
        return blocked("the offline row spends no calls", calls=0)
    artifact_dir = context.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        raise ValueError("the runner gives every attempt an artifact directory")
    try:
        transient, hang_on = _admit(checked)
    except Unsupported as exc:
        return blocked(f"unsupported case: {exc}", calls=0)
    box = _EngineBox(_ScriptedEngine(transient, hang_on))
    seconds = max(30.0, checked.budget.minutes * 60 - RESERVE_SECONDS)
    with (
        tempfile.TemporaryDirectory(prefix="ppma-runtime-case-") as data,
        tempfile.TemporaryDirectory(prefix="ppma-runtime-cfg-") as cfg,
        _patched_build(box),
        driver.capture_errors() as errors,
    ):
        attempt = _Attempt(
            checked, Path(artifact_dir), Path(data), Path(cfg) / "engines.json", box, seconds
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
