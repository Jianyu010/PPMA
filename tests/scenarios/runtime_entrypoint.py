"""Run a declarative outage, delivery or crash-recovery case on the offline runtime row (#2048).

The runtime entrypoint for the weekly rollback-safety cases (``runtime-engine-outage`` and
``runtime-delivery-recovery``). It builds the default path on a fresh data directory with a
*configured* engine seam — ``agent="configured"``, a settings file and an in-memory secret
store, exactly as ``tests/api/test_engine_outage_recovery.py`` does — and plays the steps a
weekly recovery case declares:

- ``event: {app, type, payload, id?, occurred_at?}`` -> ``POST /v0/spaces/me/messages``;
- ``outcome: {status, path?, result?, command?, resend?, id?}`` -> the ``command.outcome``
  for the newest issued command (the scripted ``setup.command`` tool), so delivery
  reconciliation is exercised across restarts: ``resend: same`` reposts the identical
  message (doorbell dedupe), ``resend: new`` posts a fresh message answering the same
  command (newest answer wins, still one effect);
- ``burst: {count, type?, payload?}`` -> ``count`` events posted concurrently, then a
  ``request`` step measures the direct path's queue delay; ``status.burst`` records each
  event's acceptance latency and the request's, so starvation shows as a number;
- ``request: "<text>"`` -> ``POST /_local/requests``;
- ``engine: {set: fake}`` switches the main slot to the scripted offline engine,
  ``{set: second}`` to a second scripted engine at another stub URL (another backend
  ``kind``, so the slot's ``remembered`` map holds both), ``{set: dead_url}`` points it at
  an address nothing answers (every ask fails transiently, like a dropped connection),
  and ``{set: restore}`` puts back the working engine saved by the case's last scripted
  step — each through the real ``PUT /_local/engines/main`` route, the real
  ``EngineManager`` (saved/remembered settings, hot swap, no restart) and the real
  runtime park loop that keeps accepted work pending while its engine is down (#679).
  ``{set: ..., model: ..., api_key: ...}`` overrides the payload, so a case can pin
  distinct models and keys per backend; the engine views land in
  ``status.engines.<model>`` (``remembered``, ``has_api_key``, ``trust_kept_from``) for
  predicates;
- ``restart: true`` (or ``{signal: term}``) stops the server gracefully and starts a new one
  on the same data directory; ``{signal: kill}`` abandons the application lifespan, then uses
  a five-second task/executor drain to contain the test loop — the lifespan itself is never
  finalized, and any cleanup write to the crashed generation's ledger fails the case;
  ``{signal: term, replay: true}`` starts the
  next generation in ``replay`` inference over the cassette the case's ``setup.record``
  first generation wrote into the data directory, so a recovery leg runs on recorded
  answers with zero spend;
- ``wait: settled`` is the soak's barrier (``Night.settle``); ``wait: {seconds: n}`` is a wall
  wait; ``wait: {until: <predicate>, seconds?: n}`` polls one ``status`` or ``ledger``
  predicate until it holds. A ``status`` predicate may carry ``op: <=|>=`` to bound a
  recorded number (queue delay, call counts) instead of pinning it exactly.

Faults are injected at the engine boundary, the checked-in offline seam: for the stub
URLs this module patches ``EngineManager._build`` (restored afterwards, as
``test_engine_outage_recovery.py`` does) to return a scripted agent — never a socket. The
scripted agent answers what the runtime asks (the shared ``tests/runtime/helpers`` defaults),
refuses its first ``setup.engine_faults.transient`` asks with a transient 429-style failure
(exercising HyperAgent's one bounded retry level, ADR-0028 §6), refuses its first
``setup.engine_faults.timeout`` asks with a transient read-timeout failure that names a
``retry_after`` (the same bounded level, through the delay path), returns a
``setup.engine_faults.malformed_on`` answer that fails its task's shape (a permanent
``AnswerShapeError``, never retried), or hangs the first ``setup.engine_faults.hang_on``
ask until its loop dies, pinning the crash window to a named boundary. With
``setup.apps`` (manifests) and ``setup.command`` (a tool the first ``command.decide``
issues, silent afterwards — the counter survives restarts, so a restart must not re-issue),
the case drives the real command/outcome boundary; ``setup.money`` turns on the Stage-A
money ceilings (``PPMA_MONEY_*``) for the attempt, and ``setup.record`` starts the first
generation in ``record`` inference so a later ``replay: true`` restart reruns on the
cassette. Everything above the seam — routing, the call policy, the breaker, the money
admission, the lanes, the park loop, the ingestor, the Committer over real SQLite — is
the product's own.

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
import os
import re
import tempfile
import time
import warnings
from collections.abc import Awaitable, Iterator, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, cast

import httpx

from ppma.bootstrap import build
from ppma.bootstrap.engine_runtime import EngineManager
from ppma.bootstrap.money import ATTEMPT_ENV, DAILY_ENV
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import TransientInferenceError
from ppma_contracts.ids import ULID_PATTERN
from ppma_contracts.manifest import AppManifest, ToolDecl
from tests.api import helpers
from tests.api import system_helpers as v0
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
SETUP_KEYS = frozenset(
    {
        "profile",
        "engine",
        "engine_faults",
        "apps",
        "command",
        "dispatch",
        "money",
        "record",
    }
)
FAULT_KEYS = frozenset({"transient", "transient_on", "hang_on", "timeout", "malformed_on"})
"""``malformed_on`` names a JSON-shape task whose scripted answer breaks its schema."""
MALFORMED_TASKS = frozenset({"ingest.gate", "ingest.extract", "command.decide"})
ENGINE_MOVES = frozenset({"fake", "second", "dead_url", "restore"})
ENGINE_MOVE_KINDS = {"fake": "openai", "second": "jiuwenswarm-a2a"}
"""Distinct API backend kinds, so the slot's ``remembered`` map holds both scripted backends.
``jiuwenswarm-a2a`` saves only attested, with loopback HTTP flagged (the real A2A adapter is
never built: the patched ``_build`` maps the stub URL to the offline engine)."""
ENGINE_MOVE_MODELS = {"fake": "offline-runtime", "second": "offline-runtime-second"}
ENGINE_STEP_KEYS = frozenset({"set", "model", "api_key"})
OUTCOME_STATUSES = frozenset({"executed", "rejected", "modified", "expired", "failed", "dismissed"})
OUTCOME_PATHS = frozenset({"auto", "asked"})
OUTCOME_STEP_KEYS = frozenset(
    {"status", "path", "result", "modified_args", "command", "resend", "id"}
)
OUTCOME_RESENDS = frozenset({"same", "new"})
STATUS_OPS = frozenset({"==", "<=", ">="})
MAX_BURST = 64
SETUP_ENGINES = frozenset({"fake"})
"""The only engine a fresh runtime row can start with: the scripted offline one."""
STATUS_PREDICATE_KEYS = frozenset({"path", "value", "op"})
STUB_URL = "http://127.0.0.1:9/runtime-stub/v1"
"""The working engine's URL; ``_build`` maps it to the scripted agent, so nothing connects."""
SECOND_STUB_URL = "http://127.0.0.1:9/runtime-stub-second/v1"
"""The second scripted backend's URL (another ``kind``), for engine-switching cases."""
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

    def __init__(
        self,
        transient: int,
        hang_on: str | None,
        timeout: int = 0,
        malformed_on: str | None = None,
        transient_on: Mapping[str, int] | None = None,
        command: tuple[str, Mapping[str, Any], str] | None = None,
        dispatch: bool = False,
    ) -> None:
        self._transient_left = transient
        self._transient_on = dict(transient_on or {})
        self._hang_on = hang_on
        self._timeout_left = timeout
        self._hung = False
        script: dict[str, Any] = {}
        if malformed_on is not None:
            # A str breaks any JsonShape object schema: the fake validates like a real
            # adapter, so the Core sees the permanent AnswerShapeError it would see from
            # an engine whose malformed output survived the adapter's own one re-ask.
            script[malformed_on] = "stub engine: malformed response"
        if command is not None:
            script["command.decide"] = _decide_once(*command)
        if dispatch:
            script["command.decide"] = _dispatch_always()
        self._worker = fake_agent(script=script)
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
        left_on = self._transient_on.get(request.task, 0)
        if left_on > 0:
            # A task-scoped 429-style refusal (the money case spends it on mission.run, so
            # only the dispatch's ask burns retries, never the event's own intake).
            self._transient_on[request.task] = left_on - 1
            error = TransientInferenceError(
                f"stub engine: transient 429-style failure on {request.task}"
            )
            error.calls = 1
            raise error
        if self._timeout_left > 0:
            # A read timeout: transient like a 429, but it names a retry_after, so the
            # call policy's backoff walks the delay path (ADR-0028 §6 stays one level).
            self._timeout_left -= 1
            error = TransientInferenceError("stub engine: read timeout")
            error.retry_after = 0.05
            error.calls = 1
            raise error
        if self._hang_on is not None and not self._hung and request.task == self._hang_on:
            # The crash window: this ask never returns until its event loop dies.
            self._hung = True
            self.hang_started = request.task
            await asyncio.Event().wait()
        return await self._worker.ask(request)


def _decide_once(tool: str, args: Mapping[str, Any], target: str) -> Any:
    """The first ``command.decide`` issues one ``tool`` command; every later decision is silent.

    Lifted from ``tests/api/test_system_outcome_admission.py::_issue_once``; the counter lives
    in the engine, which survives server restarts, so a restart must not re-issue the command.
    """

    calls = 0

    def answer(request: AskRequest) -> dict[str, Any]:
        nonlocal calls
        calls += 1
        if calls > 1:
            return v0.SILENT_DECIDE
        command = {
            "target": target,
            "type": tool,
            "args": dict(args),
            "about": v0.external_ids(request)[:1],
            "confidence": 0.9,
            "reason": "runtime stub: issue the scripted command once",
            "expires_at": None,
        }
        return v0.decide([command])

    return answer


def _dispatch_always(limit: int = 4) -> Any:
    """Each ``command.decide`` proposes one bounded dispatch, up to ``limit`` proposals
    (``tests/api/test_core_rules.py``).

    The mission harness attaches the dispatch's money terms, so every dispatch attempt is
    admitted against the Stage-A ceilings before it is sent (#157, #2118). The cap models
    a stand-in app that stops re-proposing after repeated refusals: without it the budget
    fallback's re-wake and an always-propose script chase each other until the wall budget,
    and the settle can never drain. The counter is per engine script, so the switched
    backend and the restarted generation still propose their own dispatches — the money
    case's switch and restart legs stay non-vacuous.
    """

    proposals = 0

    def answer(request: AskRequest) -> dict[str, Any]:
        nonlocal proposals
        proposals += 1
        if proposals > limit:
            return v0.SILENT_DECIDE
        return v0.decide(
            dispatch={
                "goal": "runtime stub: look into the event",
                "context": "",
                "tools": [],
                "about": v0.external_ids(request)[:1],
                "deadline": None,
            },
            review="runtime stub: a mission looks into it.",
        )

    return answer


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


class _SecondEngine:
    """The second scripted backend (another ``kind``); counts its own calls.

    With ``dispatch`` on it scripts the same always-propose-a-dispatch decision as the
    first backend: the money case switches main to this backend and restarts with it, and
    its dispatches must actually be attempted (and refused pre-egress by the kept
    liability) there — otherwise a liability reset on switch/restart would go undetected.
    """

    def __init__(self, dispatch: bool = False) -> None:
        script = {"command.decide": _dispatch_always()} if dispatch else {}
        self._worker = fake_agent(script=script)
        self.calls: dict[str, int] = {}

    @property
    def name(self) -> str:
        return "runtime-stub-second"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.calls[request.task] = self.calls.get(request.task, 0) + 1
        return await self._worker.ask(request)


class _EngineBox:
    """One engine set per attempt, shared by every server generation the case builds."""

    def __init__(self, engine: _ScriptedEngine, dispatch: bool = False) -> None:
        self.scripted = engine
        self.second = _SecondEngine(dispatch)
        self.dead = _DeadEngine()


@contextlib.contextmanager
def _patched_build(box: _EngineBox) -> Iterator[None]:
    """Map the stub URLs to the offline engines; restore the real builder afterwards."""

    original = EngineManager._build

    def patched(self: EngineManager, value: dict[str, Any], secret: str | None) -> Any:
        if value.get("kind") is None:
            return None
        if value.get("base_url") == STUB_URL:
            return box.scripted
        if value.get("base_url") == SECOND_STUB_URL:
            return box.second
        if value.get("base_url") == DEAD_URL:
            return box.dead
        return original(self, value, secret)

    EngineManager._build = patched  # type: ignore[method-assign]
    try:
        yield
    finally:
        EngineManager._build = original  # type: ignore[method-assign]


# ---------------------------------------------------------------- admission


@dataclass
class _Plan:
    """What ``_admit`` checked and extracted: everything ``run_case`` needs to build the row."""

    transient: int = 0
    transient_on: dict[str, int] = field(default_factory=dict)
    hang_on: str | None = None
    timeout: int = 0
    malformed_on: str | None = None
    apps: list[dict[str, Any]] = field(default_factory=list)
    command: tuple[str, dict[str, Any], str] | None = None
    dispatch: bool = False
    money: tuple[str, str] | None = None
    record: bool = False


def _admit(case: Case) -> _Plan:
    """Refuse, before any build, what this entrypoint would not run faithfully."""
    plan = _Plan()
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
    faults = case.setup.get("engine_faults")
    if faults is not None:
        if not isinstance(faults, dict) or set(faults) - FAULT_KEYS:
            raise Unsupported("engine_faults keys")
        raw_transient = faults.get("transient", 0)
        if type(raw_transient) is not int or isinstance(raw_transient, bool) or raw_transient < 0:
            raise Unsupported("engine_faults.transient must be a non-negative integer")
        plan.transient = raw_transient
        raw_timeout = faults.get("timeout", 0)
        if type(raw_timeout) is not int or isinstance(raw_timeout, bool) or raw_timeout < 0:
            raise Unsupported("engine_faults.timeout must be a non-negative integer")
        plan.timeout = raw_timeout
        raw_hang = faults.get("hang_on")
        if raw_hang is not None and (not isinstance(raw_hang, str) or not raw_hang.strip()):
            raise Unsupported("engine_faults.hang_on must be a task name")
        plan.hang_on = raw_hang.strip() if isinstance(raw_hang, str) else None
        raw_malformed = faults.get("malformed_on")
        if raw_malformed is not None and (
            not isinstance(raw_malformed, str) or raw_malformed not in MALFORMED_TASKS
        ):
            raise Unsupported(
                f"engine_faults.malformed_on must be one of {sorted(MALFORMED_TASKS)}"
            )
        plan.malformed_on = raw_malformed
        raw_on = faults.get("transient_on", {})
        if not isinstance(raw_on, dict):
            raise Unsupported("engine_faults.transient_on must be a task-to-count mapping")
        plan.transient_on = {}
        for task, count in raw_on.items():
            if not isinstance(task, str) or not task.strip():
                raise Unsupported("engine_faults.transient_on tasks must be names")
            if type(count) is not int or isinstance(count, bool) or count < 0:
                raise Unsupported("engine_faults.transient_on counts must be non-negative integers")
            plan.transient_on[task.strip()] = count
    plan.apps = _admit_apps(case.setup.get("apps"))
    plan.command = _admit_command(case.setup.get("command"), plan.apps)
    raw_dispatch = case.setup.get("dispatch", False)
    if not isinstance(raw_dispatch, bool):
        raise Unsupported("dispatch must be true")
    plan.dispatch = raw_dispatch
    if plan.dispatch and plan.command is not None:
        raise Unsupported("dispatch and command scripts exclude each other")
    plan.money = _admit_money(case.setup.get("money"))
    raw_record = case.setup.get("record", False)
    if not isinstance(raw_record, bool):
        raise Unsupported("record must be true")
    plan.record = raw_record
    if plan.malformed_on == "command.decide" and (plan.command is not None or plan.dispatch):
        raise Unsupported("malformed_on command.decide excludes command/dispatch scripts")
    saw_outcome = False
    saw_replay_restart = False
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
        elif kind == "outcome":
            _admit_outcome(value, plan)
            saw_outcome = True
        elif kind == "burst":
            _admit_burst(value)
        elif kind == "restart":
            if value is not True and not (
                isinstance(value, dict) and set(value) <= {"signal", "replay"}
            ):
                raise Unsupported("restart must be true or {signal, replay}")
            if isinstance(value, dict) and value.get("replay") is True:
                saw_replay_restart = True
        elif kind == "engine":
            if not isinstance(value, dict) or set(value) - ENGINE_STEP_KEYS or "set" not in value:
                raise Unsupported("engine must be {set, model?, api_key?}")
            if value["set"] not in ENGINE_MOVES:
                raise Unsupported(f"engine set {value['set']!r} is not an offline-row move")
            if value["set"] == "restore" and set(value) - {"set"}:
                raise Unsupported("restore takes no model or api_key")
        elif kind == "wait":
            _wait_until(value)  # raises Unsupported on a shape the runner could not execute
        else:
            raise Unsupported(f"step {kind}")
    if saw_outcome and plan.command is None:
        raise Unsupported("an outcome step needs setup.command so a command is issued")
    if saw_replay_restart and not plan.record:
        raise Unsupported("a replay restart needs setup.record so a cassette exists")
    for predicate in case.predicates:
        kind, spec = next(iter(predicate.items()))
        if kind == "ledger":
            if not isinstance(spec, dict) or set(spec) - LEDGER_FIELDS:
                raise Unsupported("predicate ledger")
        elif kind == "feed":
            if not isinstance(spec, dict) or set(spec) - FEED_FIELDS:
                raise Unsupported("predicate feed")
        elif kind == "status":
            _admit_status_predicate(spec)
        else:
            raise Unsupported(f"predicate {kind}")
    return plan


def _admit_apps(raw: Any) -> list[dict[str, Any]]:
    """``setup.apps`` as validated stand-in declarations: id plus tool names and effects."""
    if raw is None:
        return []
    if not isinstance(raw, list) or not raw:
        raise Unsupported("apps must be a nonempty list")
    apps: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in raw:
        if not isinstance(item, dict) or set(item) - {"id", "tools"} or not item.get("id"):
            raise Unsupported("apps entries must be {id, tools}")
        app_id = str(item["id"])
        if app_id in seen:
            raise Unsupported(f"duplicate app {app_id!r}")
        seen.add(app_id)
        tools = item.get("tools", [])
        if not isinstance(tools, list) or not tools:
            raise Unsupported(f"app {app_id!r} declares no tools")
        declared = []
        for tool in tools:
            if not isinstance(tool, dict) or set(tool) - {"name", "effect"} or not tool.get("name"):
                raise Unsupported(f"app {app_id!r} tools must be {{name, effect?}}")
            declared.append({"name": str(tool["name"]), "effect": str(tool.get("effect", "none"))})
        apps.append({"id": app_id, "tools": declared})
    return apps


def _admit_command(raw: Any, apps: list[dict[str, Any]]) -> tuple[str, dict[str, Any], str] | None:
    """``setup.command``: the tool the first ``command.decide`` issues, and its owning app."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) - {"tool", "args"} or not raw.get("tool"):
        raise Unsupported("command must be {tool, args?}")
    tool = str(raw["tool"])
    args = raw.get("args", {})
    if not isinstance(args, dict):
        raise Unsupported("command.args must be an object")
    owner = next((a["id"] for a in apps if any(t["name"] == tool for t in a["tools"])), None)
    if owner is None:
        raise Unsupported(f"command tool {tool!r} is not declared by any setup app")
    return tool, dict(args), owner


def _admit_money(raw: Any) -> tuple[str, str] | None:
    """``setup.money``: both Stage-A ceilings, in US dollars (validated by ``money_policy``)."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or set(raw) != {"daily", "attempt"}:
        raise Unsupported("money must be {daily, attempt}")
    daily, attempt = raw["daily"], raw["attempt"]
    if not isinstance(daily, str) or not daily.strip():
        raise Unsupported("money.daily must be a dollar string")
    if not isinstance(attempt, str) or not attempt.strip():
        raise Unsupported("money.attempt must be a dollar string")
    return daily.strip(), attempt.strip()


def _admit_outcome(value: Any, plan: _Plan) -> None:
    if not isinstance(value, dict) or set(value) - OUTCOME_STEP_KEYS or not value.get("status"):
        raise Unsupported("outcome must be {status, path?, result?, command?, resend?, id?}")
    if not isinstance(value["status"], str) or value["status"] not in OUTCOME_STATUSES:
        raise Unsupported(f"outcome status {value['status']!r} is not a command outcome")
    if "path" in value and (
        not isinstance(value["path"], str) or value["path"] not in OUTCOME_PATHS
    ):
        raise Unsupported("outcome path must be auto or asked")
    if value["status"] == "dismissed" and value.get("path", "auto") != "asked":
        raise Unsupported("a dismissed outcome needs path: asked")
    for key in ("result", "modified_args"):
        if key in value and not isinstance(value[key], dict):
            raise Unsupported(f"outcome {key} must be an object")
    if "resend" in value and (
        not isinstance(value["resend"], str) or value["resend"] not in OUTCOME_RESENDS
    ):
        raise Unsupported("outcome resend must be same or new")
    if "id" in value:
        _pinned_fields({"id": value["id"]})  # a malformed pin blocks before any build
    if "command" in value and (plan.command is None or str(value["command"]) != plan.command[0]):
        raise Unsupported("outcome command must name the setup.command tool")


def _admit_burst(value: Any) -> None:
    if not isinstance(value, dict) or set(value) - {"count", "type", "payload", "request"}:
        raise Unsupported("burst must be {count, type?, payload?, request?}")
    count = value.get("count")
    if type(count) is not int or isinstance(count, bool) or not 2 <= count <= MAX_BURST:
        raise Unsupported(f"burst count must be an integer between 2 and {MAX_BURST}")
    if "type" in value and not isinstance(value["type"], str):
        raise Unsupported("burst type must be a string")
    if "payload" in value and not isinstance(value["payload"], dict):
        raise Unsupported("burst payload must be an object")
    if "request" in value and (not isinstance(value["request"], str) or not value["request"]):
        raise Unsupported("burst request must be a nonempty string")


def _admit_status_predicate(spec: Any) -> None:
    if not isinstance(spec, dict) or set(spec) - STATUS_PREDICATE_KEYS or "path" not in spec:
        raise Unsupported("predicate status must be {path, value, op?}")
    if not isinstance(spec["path"], str) or not spec["path"]:
        raise Unsupported("status path")
    raw_op = spec.get("op", "==")
    if not isinstance(raw_op, str) or raw_op not in STATUS_OPS:
        raise Unsupported("status op must be ==, <= or >=")
    if spec.get("op", "==") != "==" and (
        type(spec.get("value")) not in (int, float) or isinstance(spec.get("value"), bool)
    ):
        raise Unsupported("a bounded status predicate needs a numeric value")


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
    if kind == "status":
        _admit_status_predicate(spec)
    if kind == "ledger" and (not isinstance(spec, dict) or set(spec) - LEDGER_FIELDS):
        raise Unsupported("wait until ledger")
    if "seconds" in value and (type(value["seconds"]) is not int or value["seconds"] < 1):
        raise Unsupported("wait seconds must be a positive integer")
    return until


def _status_check(found: Any, spec: Mapping[str, Any]) -> bool:
    """One status predicate: equality by default, or a numeric bound with ``op``."""
    op = spec.get("op", "==")
    if op == "==":
        return _same(found, spec["value"])
    if not isinstance(found, int | float) or isinstance(found, bool):
        return False
    value = spec["value"]
    assert isinstance(value, int | float)
    return found <= value if op == "<=" else found >= value


# ---------------------------------------------------------------- one server generation


class _Generation:
    """One server on the case's data directory: the app, its lifespan and the soak barrier."""

    def __init__(
        self,
        data_dir: Path,
        settings: Path,
        seconds: float,
        *,
        inference: str = "live",
        cassette: Path | None = None,
    ) -> None:
        self.app = build(
            "default",
            data_dir=data_dir,
            agent="configured",
            engine_settings_path=settings,
            engine_secrets=MemorySecrets(),
            agent_clear=("health", "financial", "personal"),
            inference=inference,
            cassette=cassette,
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


def _newest_cassette(data_dir: Path) -> Path:
    """The cassette the case's record generation wrote, for a ``replay: true`` restart."""
    cassettes = sorted((data_dir / "cassettes").glob("*.json"))
    if not cassettes:
        raise RuntimeError(f"no cassette recorded in {data_dir}")
    return cassettes[-1]


KILL_DRAIN_SECONDS = 5.0


def _drain_killed_loop(
    loop: asyncio.AbstractEventLoop, seconds: float, problems: list[str] | None = None
) -> bool:
    """Cancel tasks and finish executor work without running the app lifespan."""
    deadline = time.monotonic() + seconds
    while pending := asyncio.all_tasks(loop):
        for task in pending:
            task.cancel()
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return False
        done, _ = loop.run_until_complete(asyncio.wait(pending, timeout=remaining))
        for task in done:
            if not task.cancelled():
                error = task.exception()
                if error is not None and problems is not None:
                    problems.append(f"kill cleanup task failed: {type(error).__name__}: {error}")
    try:
        loop.run_until_complete(
            asyncio.wait_for(
                loop.shutdown_default_executor(),
                timeout=max(0.001, deadline - time.monotonic()),
            )
        )
    except (TimeoutError, RuntimeError):
        return False
    return True


def _ignore_killed_loop_error(_loop: asyncio.AbstractEventLoop, _context: dict[str, Any]) -> None:
    """Keep the intentionally abandoned lifespan's destruction diagnostics contained."""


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
        plan: _Plan,
    ) -> None:
        self.case = case
        self.directory = directory
        self.data_dir = data_dir
        self.settings = settings
        self.box = box
        self.plan = plan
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
        """The working main slot saved by the last scripted ``{set: ...}``,
        for ``{set: restore}``."""
        self._replay_next = False
        """The next generation replays the recorded cassette (a ``{replay: true}`` restart)."""
        self._apps_registered = False
        self._last_outcome: Any | None = None
        """The last outcome message posted, for ``resend: same`` (doorbell dedupe by message id)."""
        self.burst_measure: dict[str, Any] | None = None
        """Queue-delay and wall-time evidence for the concurrency case, merged into the status."""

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

    async def _engine_views(self) -> list[dict[str, Any]]:
        response = await helpers.request(
            self._app(),
            "GET",
            "/_local/engines",
            headers={"host": "127.0.0.1", "X-PPMA-Setup-Token": self._setup_token()},
        )
        if response.status != 200:
            raise _EvidenceReadError(f"GET /_local/engines answered {response.status}")
        try:
            views = json.loads(response.body)
        except (TypeError, ValueError) as exc:
            raise _EvidenceReadError("GET /_local/engines returned malformed JSON") from exc
        if not isinstance(views, list):
            raise _EvidenceReadError("GET /_local/engines returned a non-list")
        return cast(list[dict[str, Any]], views)

    async def _engine_move(
        self, move: str, model: str | None = None, api_key: str | None = None
    ) -> bool:
        if move == "restore":
            if self.saved_engine is None:
                raise RuntimeError("restore before any engine was saved")
            # Everything the save path persisted rides along: an omitted key would drop the
            # owner's key and the A2A/HTTP flags the remembered backend saves with (#2315 F1).
            payload = {
                key: self.saved_engine[key]
                for key in (
                    "kind",
                    "base_url",
                    "model",
                    "api_key",
                    "a2a_attested",
                    "allow_insecure_http",
                )
                if self.saved_engine.get(key) is not None
            }
        else:
            if self.saved_engine is None:
                views = await self._engine_views()
                self.saved_engine = next(v for v in views if v.get("slot") == "main")
            url = STUB_URL if move == "fake" else SECOND_STUB_URL if move == "second" else DEAD_URL
            payload = {
                "kind": ENGINE_MOVE_KINDS.get(move, "openai"),
                "base_url": url,
                "model": model or ENGINE_MOVE_MODELS.get(move, "offline-runtime"),
            }
            if move == "second":
                payload["a2a_attested"] = True
                payload["allow_insecure_http"] = True
            if api_key:
                payload["api_key"] = api_key
        response = await helpers.request(
            self._app(),
            "PUT",
            "/_local/engines/main",
            headers={
                "host": "127.0.0.1",
                "X-PPMA-Setup-Token": self._setup_token(),
                **helpers.JSON_HEADERS,
            },
            body=json.dumps(payload).encode(),
        )
        if response.status == 200 and move in ENGINE_MOVE_KINDS:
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
            "second_calls": dict(self.box.second.calls),
            "dead_calls": self.box.dead.attempts,
            "hang_started": self.box.scripted.hang_started,
            # Paid egress across every scripted backend: the money case pins this to the two
            # unmeasured attempts, proving all later dispatch attempts were refused before
            # any engine saw them — on the other backend and after a restart alike.
            "mission_calls_total": self.box.scripted.calls.get("mission.run", 0)
            + self.box.second.calls.get("mission.run", 0),
        }
        if self.burst_measure is not None:
            body["burst"] = dict(self.burst_measure)
        views = await self._engine_views()
        body["engines"] = {
            str(view.get("model") or view.get("slot")): {
                "kind": view.get("kind"),
                "base_url": view.get("base_url"),
                "model": view.get("model"),
                "status": view.get("status"),
                "has_api_key": view.get("has_api_key"),
                "trust": view.get("trust"),
                "trust_kept_from": view.get("trust_kept_from"),
                "remembered": {
                    str(kind): {
                        "base_url": saved.get("base_url"),
                        "model": saved.get("model"),
                        "has_api_key": saved.get("has_api_key"),
                    }
                    for kind, saved in (view.get("remembered") or {}).items()
                },
            }
            for view in views
        }
        return body

    def _tap_ledger(self) -> list[dict[str, Any]]:
        """Read the diagnostic tap synchronously, without resuming application request work."""
        _, entries = self._app().state.local.tap.snapshot(SPACE, after=0, limit=10000)
        return [dict(entry) for entry in entries]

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
                    if _status_check(self._dotted(await self._status(), spec["path"]), spec):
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

    async def _register_apps(self) -> None:
        """Register the case's stand-in manifests once; the default profile persists them."""
        if not self.plan.apps or self._apps_registered:
            return
        for declared in self.plan.apps:
            manifest = AppManifest(
                app=declared["id"],
                version="1.0.0",
                display_name=declared["id"],
                tools=tuple(
                    ToolDecl(
                        name=tool["name"],
                        description=f"Tool {tool['name']}",
                        input_schema={"type": "object"},
                        effect=tool["effect"],
                        reversible=True,
                    )
                    for tool in declared["tools"]
                ),
            )
            response = await helpers.request(
                self._app(),
                "PUT",
                f"/v0/apps/{manifest.app}/manifest",
                headers={**helpers.AUTH, **helpers.JSON_HEADERS},
                body=manifest.model_dump_json().encode(),
            )
            if response.status != 200:
                raise RuntimeError(f"PUT manifest for {manifest.app} answered {response.status}")
        self._apps_registered = True

    async def _outcome(self, value: Mapping[str, Any]) -> bool:
        """Post (or repost) the outcome of the newest command of the scripted tool."""
        tool = str(value.get("command") or (self.plan.command[0] if self.plan.command else ""))
        current = await self._ledger()
        rows = [row for row in current if row.get("kind") == "command" and row.get("type") == tool]
        if not rows:
            # A restarted server's tap is per-process memory: fall back to the merged history
            # every generation committed (the retire snapshots keep pre-restart commands).
            rows = [
                row
                for row in self.ledger_seen
                if row.get("kind") == "command" and row.get("type") == tool
            ]
        if not rows:
            raise RuntimeError(f"no issued command of type {tool!r} to answer")
        command = rows[-1]
        resend = value.get("resend")
        if resend == "same" and self._last_outcome is not None:
            message = self._last_outcome
        else:
            payload: dict[str, Any] = {
                "status": value["status"],
                "path": value.get("path", "auto"),
            }
            if value.get("result") is not None:
                payload["result"] = dict(value["result"])
            if value.get("modified_args") is not None:
                payload["modified_args"] = dict(value["modified_args"])
            message = helpers.event(
                SPACE,
                "command.outcome",
                app=str(command.get("target")),
                payload=payload,
                causation_id=str(command["command_id"]),
            )
            if value.get("id") is not None:
                pinned = _pinned_fields({"id": value["id"]})
                message = message.model_copy(update=pinned)
            self._last_outcome = message
        response = await app_post(self._app(), message)
        return response.status == 202

    async def _burst(self, value: Mapping[str, Any]) -> bool:
        """Post ``count`` events concurrently, then record every acceptance latency."""
        count = int(value["count"])
        type_ = str(value.get("type", "fake.note"))
        payload = value.get("payload")

        async def post_one(index: int) -> tuple[int, float]:
            body = {"text": f"burst {index}"} if payload is None else dict(payload, sequence=index)
            message = helpers.event(SPACE, type_, app="notes", payload=body)
            started = time.monotonic()
            response = await app_post(self._app(), message)
            return response.status, time.monotonic() - started

        async def post_request() -> tuple[int, float]:
            # The direct request rides with the burst, not after it: it is posted while
            # the burst's events are still in flight, so its acceptance latency measures
            # the interactive path under load (#2315 F10).
            started = time.monotonic()
            response = await helpers.request(
                self._app(),
                "POST",
                "/_local/requests",
                headers=HEADERS,
                body=json.dumps({"text": str(value["request"])}).encode(),
            )
            return response.status, time.monotonic() - started

        tasks: list[Any] = [post_one(i) for i in range(count)]
        direct = value.get("request")
        if direct is not None:
            tasks.append(post_request())
        results = await asyncio.gather(*tasks)
        request_result: tuple[int, float] | None = None
        if direct is not None:
            request_result = results.pop()
        latencies = [round(elapsed * 1000, 1) for _, elapsed in results]
        self.burst_measure = {
            "events": count,
            "accepted": sum(1 for status, _ in results if status == 202),
            "max_accept_ms": max(latencies),
            "total_ms": round(sum(latencies), 1),
        }
        accepted = all(status == 202 for status, _ in results)
        if request_result is not None:
            status, elapsed = request_result
            self.burst_measure["request_accepted"] = status == 202
            self.burst_measure["request_accept_ms"] = round(elapsed * 1000, 1)
            accepted = accepted and status == 202
        return accepted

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
        elif kind == "outcome":
            self.steps[index] = await self._outcome(value)
        elif kind == "burst":
            self.steps[index] = await self._burst(value)
        elif kind == "request":
            started = time.monotonic()
            response = await helpers.request(
                self._app(),
                "POST",
                "/_local/requests",
                headers=HEADERS,
                body=json.dumps({"text": str(value)}).encode(),
            )
            if (
                self.burst_measure is not None
                and response.status == 202
                and "request_accept_ms" not in self.burst_measure
            ):
                self.burst_measure["request_accept_ms"] = round(
                    (time.monotonic() - started) * 1000, 1
                )
            self.steps[index] = response.status == 202
        elif kind == "engine":
            self.steps[index] = await self._engine_move(
                str(value["set"]),
                model=str(value["model"]) if value.get("model") else None,
                api_key=str(value["api_key"]) if value.get("api_key") else None,
            )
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
        inference = "live"
        cassette = None
        if self.plan.record and len(self.loops) == 1:
            inference = "record"  # the first generation records what a replay restart reruns
        if self._replay_next:
            inference, cassette = "replay", _newest_cassette(self.data_dir)
            self._replay_next = False
        generation = _Generation(
            self.data_dir, self.settings, self._left(), inference=inference, cassette=cassette
        )
        self._bounded(generation.__aenter__())
        self.generation = generation
        if not self._apps_registered:
            self._bounded(self._register_apps())

    def _retire_generation(self, kill: bool) -> None:
        """Close the current generation's loop; for ``kill`` abandon it like a dead process."""
        generation = self.generation
        if generation is None:
            raise RuntimeError("no server generation")
        loop = self.loops[-1]
        # The tap dies with the process: keep what this generation committed before it goes.
        before: list[dict[str, Any]] | None = None
        try:
            before = self._tap_ledger() if kill else self._bounded(self._ledger())
            self._merge_ledger(before)
        except Exception as exc:
            self.problems.append(
                f"could not snapshot the generation's ledger: {type(exc).__name__}"
            )
        if kill:
            # Only loop hygiene is bounded: any durable write it causes fails the crash case.
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                drained = _drain_killed_loop(loop, KILL_DRAIN_SECONDS, self.problems)
            if before is not None and drained:
                try:
                    after = self._tap_ledger()
                    self._merge_ledger(after)
                    if sorted(map(self._ledger_key, before)) != sorted(
                        map(self._ledger_key, after)
                    ):
                        self.problems.append("kill cleanup changed the crashed generation's ledger")
                except Exception as exc:
                    self.problems.append(
                        f"could not snapshot the killed generation's ledger: {type(exc).__name__}"
                    )
            with warnings.catch_warnings():
                warnings.simplefilter("ignore")
                loop.close()
            loop.set_exception_handler(_ignore_killed_loop_error)
            if not drained:
                self.problems.append("kill cleanup did not drain within five seconds")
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
                    if isinstance(value, dict) and value.get("replay") is True:
                        self._replay_next = True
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
            results.append(_status_check(_Attempt._dotted(status, spec["path"]), spec))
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
        plan = _admit(checked)
    except Unsupported as exc:
        return blocked(f"unsupported case: {exc}", calls=0)
    box = _EngineBox(
        _ScriptedEngine(
            plan.transient,
            plan.hang_on,
            timeout=plan.timeout,
            malformed_on=plan.malformed_on,
            transient_on=plan.transient_on,
            command=plan.command,
            dispatch=plan.dispatch,
        ),
        dispatch=plan.dispatch,
    )
    seconds = max(30.0, checked.budget.minutes * 60 - RESERVE_SECONDS)
    saved_env: dict[str, str | None] = {}
    if plan.money is not None:
        # The Stage-A ceilings are read from the environment at every build, so each
        # generation of the attempt admits against the same policy (#157).
        for name, value in zip((DAILY_ENV, ATTEMPT_ENV), plan.money, strict=True):
            saved_env[name] = os.environ.get(name)
            os.environ[name] = value
    try:
        with (
            tempfile.TemporaryDirectory(prefix="ppma-runtime-case-") as data,
            tempfile.TemporaryDirectory(prefix="ppma-runtime-cfg-") as cfg,
            _patched_build(box),
            driver.capture_errors() as errors,
        ):
            attempt = _Attempt(
                checked,
                Path(artifact_dir),
                Path(data),
                Path(cfg) / "engines.json",
                box,
                seconds,
                plan,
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
    finally:
        for name, previous in saved_env.items():
            os.environ.pop(name, None)
            if previous is not None:
                os.environ[name] = previous
