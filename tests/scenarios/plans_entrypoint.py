"""Run a declarative plan, proactivity or time-boundary case on the offline row (#2043).

The plans/time entrypoint for the ``core-plans-and-time`` and ``core-proactivity`` scenarios.
It builds the default path on a fresh data directory with a scripted fake agent — the shared
``tests/api/system_helpers`` decide answers, exactly as ``tests/api/test_system_proactivity.py``
and the plan rules in ``tests/api/test_core_rules.py`` script them — and plays the steps a
case declares:

- ``event: {app, type, payload}`` -> ``POST /v0/spaces/me/messages`` from the stand-in notes
  app (whose manifest declares ``notes.page_saved`` and the ``notes.add_block`` tool);
- ``request: "<text>"`` -> ``POST /_local/requests``; a mapping ``{text, plans}`` also scripts
  the decision that answers it: ``plans`` are plan ops (``install``/``amend``/``stop``) whose
  step ``at``/``ends`` may be relative (``"+<seconds>"`` to the case clock), and the decision
  acknowledges the request with one ``ui.notify`` so a user request is never left unanswered;
- ``pin: {proactivity: <0..1>}`` / ``pin: {zone: <IANA>}`` /
  ``pin: {interruptions: {quiet_hours, cap}}`` -> the real owner routes
  (``PUT /_local/proactivity``, ``PUT /_local/timezone``, ``PUT /_local/interruptions``);
- ``clock: {advance: <seconds>}`` / ``clock: {set: <ISO 8601>}`` moves the case's controlled
  clock; the build's scheduler sleeps on it through a clocked sleeper, so a timer due in fake
  hours fires as soon as the clock passes its due instant — no wall wait, no premature fire.
  A case declaring ``setup.live_timer: true`` instead runs on the wall clock with a short real
  due time: the bounded live-scheduling anchor, the one place a real timer is exercised;
- ``poll: true`` -> ``POST /_local/interruptions/poll`` (the desktop's release timer, poked by
  hand so quiet-hour and daily-cap boundaries are deterministic);
- ``restart: true`` stops the server and starts a new one on the same data directory: timers
  that fell due while down are recovered as ``missed`` and wake the Commander once
  (``tests/api/test_restart.py`` semantics);
- ``assert: {<predicate>}`` checks one ``status``/``ledger`` predicate mid-case (e.g. nothing
  fired before the due time), not only after the last step;
- ``wait: settled`` is the soak's barrier; ``wait: {seconds: n}`` a wall wait;
  ``wait: {until: <predicate>, seconds?: n}`` polls one predicate until it holds.

Everything above the scripted engine is the product's own: the doorbell, the ingestor, the
Committer over real SQLite, the scheduler, the Commander's plan/commit logic, the owner
routes and the interruption policy. Only the ``fake`` row is admitted: no network, no
provider, so ``calls_used`` is always 0. Every attempt writes the four evidence files the
invariants require (spec §7.3) — ``ledger.json`` (merged across server generations, since the
diagnostic tap is per-process), ``feed.json``, ``status.json`` and ``log.txt``; the status
document is enriched with what only this row can see (scripted-engine task counts, the
proactivity counts, per-plan and per-timer states, the last poll's result), each under a
scalar, dotted-walkable key. A case this entrypoint cannot execute faithfully (an unsupported
step, predicate or setup key) is refused before anything is built, never half run.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import tempfile
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents.fake import FakeAgent, block_value
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ToolDecl
from tests.api import helpers
from tests.api import system_helpers as v0
from tests.scenarios.fake_entrypoint import _message
from tests.scenarios.invariants import REQUIRED_FILES
from tests.scenarios.live_entrypoint import _counted, _same, blocked
from tests.scenarios.schema import Case
from tests.soak import driver
from tests.soak.apps import HEADERS, InboxUser, StandInApp
from tests.soak.apps import post as app_post

SPACE = "me"
LEDGER_FIELDS = frozenset(
    {
        "kind",
        "app",
        "type",
        "tool",
        "activation",
        "where",
        "count",
        # Outcome entries carry the command's type under ``command_type`` (the tap resolves it
        # through the command's own id), which the plans row matches on.
        "command_type",
    }
)
RESERVE_SECONDS = 15.0
"""Of ``budget.minutes``: kept back for the evidence reads and the shutdown."""
SETUP_KEYS = frozenset({"profile", "live_timer"})
EVENT_TYPES = frozenset({"notes.page_saved"})
"""The stand-in's declared emissions; anything else is refused before the build."""
STATUS_PREDICATE_KEYS = frozenset({"path", "value"})
PLAN_OP_KEYS = frozenset({"op", "plan_id", "about", "ends", "steps"})
PLAN_STEP_KEYS = frozenset({"step_id", "kind", "at", "every", "command", "question"})
COMMAND_KEYS = frozenset({"target", "type", "args"})
REQUEST_KEYS = frozenset({"text", "plans"})
SHORT_SLEEP = 5.0
"""Delays up to this many seconds pass through as real time; longer waits watch the clock."""
CLOCK_POLL = 0.2
"""The real-time cap on one clocked-sleep wait, so an un-advanced clock cannot hang a step."""
POLL_SECONDS = 0.2
PLAN_ID_SAFE = re.compile(r"[^A-Za-z0-9_]")
PLAN_OPS = frozenset({"install", "amend", "stop"})
RELATIVE_AT = re.compile(r"^\+([1-9][0-9]*)$")


class Unsupported(ValueError):
    """A case this entrypoint cannot execute as declared: the attempt is BLOCKED, never run."""


class _BuildFailed(RuntimeError):
    """The first server generation could not be built: the row is BLOCKED, like live_entrypoint."""


class _EvidenceReadError(RuntimeError):
    """A status or ledger route failed or returned a shape that is not evidence."""


class _ControlledClock:
    """The case's clock: ``advance``/``set`` move it; sleepers wait on its bump event.

    A *live* clock (the live-timer anchor case) tracks the wall clock instead, so relative
    plan times resolve against the moment the decision answers — never against an instant
    frozen before the server was built (OpenCode F1 on #2306). Moving a live clock is a
    programming error, not a case move.
    """

    def __init__(self, start: datetime, *, live: bool = False) -> None:
        self._now = start
        self._live = live
        self._bump: asyncio.Event | None = None

    def __call__(self) -> datetime:
        if self._live:
            return datetime.now(UTC)
        return self._now

    def wait(self) -> asyncio.Event:
        if self._bump is None:
            self._bump = asyncio.Event()
        return self._bump

    def advance(self, seconds: int) -> None:
        if self._live:
            raise RuntimeError("a live clock cannot be advanced")
        self._now += timedelta(seconds=seconds)
        if self._bump is not None:
            self._bump.set()

    def set(self, at: datetime) -> None:
        if self._live:
            raise RuntimeError("a live clock cannot be set")
        if at.tzinfo is None or at.utcoffset() is None:
            raise ValueError("the controlled clock only holds timezone-aware instants")
        self._now = at
        if self._bump is not None:
            self._bump.set()


class _ClockedSleep:
    """A domain sleeper over the controlled clock: short delays pass through as wall time,
    long delays wait for the clock to reach ``now + delay`` (bounded real-time wakeups)."""

    def __init__(self, clock: _ControlledClock) -> None:
        self._clock = clock

    async def __call__(self, seconds: float) -> None:
        if seconds <= SHORT_SLEEP:
            await asyncio.sleep(seconds)
            return
        target = self._clock() + timedelta(seconds=seconds)
        while self._clock() < target:
            event = self._clock.wait()
            try:
                await asyncio.wait_for(event.wait(), timeout=CLOCK_POLL)
            except TimeoutError:
                continue
            finally:
                event.clear()


class _PlansAgent(FakeAgent):
    """The scripted offline engine; per-task call counts are the no-model-call evidence."""

    def __init__(self, clock: _ControlledClock, scripts: list[dict[str, Any]]) -> None:
        # The decide count starts at zero: a case asserting "no model call" must read 0, not
        # a missing key.
        self.tasks: dict[str, int] = {"command.decide": 0}
        self._scripts = scripts
        super().__init__(
            {
                "ingest.extract": v0.extract_title,
                "ingest.intake": v0.intake_title,
                "command.decide": self._decide,
            },
            clock=clock,
        )

    async def ask(self, request: Any) -> Any:
        self.tasks[request.task] = self.tasks.get(request.task, 0) + 1
        return await super().ask(request)

    def _decide(self, request: Any) -> dict[str, Any]:
        woke = block_value(request, "WOKE_BY")
        haystacks: list[str] = []
        if isinstance(woke, dict):
            haystacks.append(str(woke.get("text", "")))
        event = block_value(request, "EVENT")
        if isinstance(event, dict):
            payload = event.get("payload")
            if isinstance(payload, dict):
                haystacks.append(str(payload.get("text", "")))
        for script in self._scripts:
            if any(script["match"] in hay for hay in haystacks):
                answer: dict[str, Any] = script["answer"](request)
                return answer
        return v0.SILENT_DECIDE


def _ledger_matches(entry: Mapping[str, Any], spec: Mapping[str, Any]) -> bool:
    """Spec §8.2 ``ledger``, extended with the outcome's ``command_type``."""
    kind = entry.get("kind")
    app = entry.get("target") if kind == "command" else entry.get("source_app")
    type_ = entry.get("command_type") if kind == "outcome" else entry.get("type")
    checks = {"kind": kind, "app": app, "type": type_, "activation": entry.get("activation")}
    if kind in ("command", "outcome"):
        checks["tool"] = type_
        checks["command_type"] = type_
    for name, expected in spec.items():
        if name == "count":
            continue
        if name == "where":
            if not isinstance(expected, dict) or not all(
                _same(_path(dict(entry), key), value) for key, value in expected.items()
            ):
                return False
        elif name not in checks or not _same(checks[name], expected):
            return False
    return True


def _path(entry: dict[str, Any], dotted: str) -> Any:
    for part in dotted.split("."):
        if not isinstance(entry, dict) or part not in entry:
            return None
        entry = entry[part]
    return entry


def _manifest() -> AppManifest:
    """The stand-in notes app: emits ``notes.page_saved``, answers ``notes.add_block``."""
    return AppManifest(
        app="notes",
        version="1.0.0",
        display_name="Stand-in notes",
        emits=(
            EventTypeDecl(
                type="notes.page_saved",
                description="A synthetic saved page.",
                payload_schema={"type": "object"},
            ),
        ),
        tools=(
            ToolDecl(
                name="notes.add_block",
                description="A synthetic test operation.",
                input_schema={"type": "object"},
                effect="create",
                reversible=True,
            ),
        ),
    )


def _resolve_time(value: Any, clock: _ControlledClock, *, field: str) -> Any:
    """``"+<seconds>"`` relative to the case clock; an absolute ISO string passes through."""
    if not isinstance(value, str):
        return value
    relative = RELATIVE_AT.fullmatch(value)
    if relative is None:
        return value
    return (clock() + timedelta(seconds=int(relative.group(1)))).isoformat()


def _resolve_plan(plan: Mapping[str, Any], clock: _ControlledClock) -> dict[str, Any]:
    resolved = dict(plan)
    resolved["ends"] = _resolve_time(plan.get("ends"), clock, field="ends")
    steps = []
    for step in plan.get("steps", ()):
        if not isinstance(step, Mapping) or set(step) - PLAN_STEP_KEYS:
            raise Unsupported("plan step keys")
        copied = dict(step)
        if "at" in copied:
            copied["at"] = _resolve_time(copied["at"], clock, field="at")
        if "command" in copied:
            command = copied["command"]
            if not isinstance(command, Mapping) or set(command) - COMMAND_KEYS:
                raise Unsupported("plan step command keys")
        steps.append(copied)
    resolved["steps"] = steps
    return resolved


def _request_scripts(case: Case, clock: _ControlledClock) -> list[dict[str, Any]]:
    """One scripted decision per ``request`` step that declares plans.

    Relative times (``"+<seconds>"``) resolve when the decision answers, against the case
    clock at that moment — never at load: the cases move the clock between requests.
    """
    scripts = []
    for step in case.steps:
        kind, value = next(iter(step.items()))
        if kind != "request" or isinstance(value, str):
            continue
        if not isinstance(value, Mapping) or set(value) - REQUEST_KEYS:
            raise Unsupported("request keys")
        # A mapping request without text (or a non-string one) is refused here, before any
        # build, never a KeyError mid-run (OpenCode F8 on #2306).
        text = value.get("text")
        if not isinstance(text, str) or not text.strip():
            raise Unsupported("request text")
        plans = value.get("plans", [])
        if not isinstance(plans, list):
            raise Unsupported("request plans")
        for plan in plans:
            if not isinstance(plan, Mapping) or set(plan) - PLAN_OP_KEYS:
                raise Unsupported("plan op keys")
            if plan.get("op") not in PLAN_OPS:
                raise Unsupported("plan op")
            for plan_step in plan.get("steps", ()):
                if not isinstance(plan_step, Mapping) or set(plan_step) - PLAN_STEP_KEYS:
                    raise Unsupported("plan step keys")
                if "command" in plan_step:
                    command = plan_step["command"]
                    if not isinstance(command, Mapping) or set(command) - COMMAND_KEYS:
                        raise Unsupported("plan step command keys")

        def answer(request: Any, *, raw: list[Mapping[str, Any]] = plans) -> dict[str, Any]:
            resolved = [_resolve_plan(plan, clock) for plan in raw]
            about = v0.external_ids(request)[:1]
            return v0.decide(
                [v0.notify(about, title="PPMA", body="On it.")],
                plans=resolved,
                review="The request changes what PPMA has planned.",
            )

        scripts.append({"match": text, "answer": answer})
    return scripts


# ---------------------------------------------------------------- admission


def _admit(case: Case) -> bool:
    """Refuse, before any build, what this entrypoint would not run faithfully.

    Returns whether the case runs on the wall clock (``setup.live_timer``).
    """
    if case.fixtures:
        raise Unsupported("fixtures/imports are not part of the plans row")
    if set(case.setup) - SETUP_KEYS:
        raise Unsupported(f"setup keys {sorted(set(case.setup) - SETUP_KEYS)}")
    if case.setup.get("profile", "fresh") != "fresh":
        raise Unsupported("only a fresh profile")
    live_timer: bool = case.setup.get("live_timer", False)
    if not isinstance(live_timer, bool):
        raise Unsupported("live_timer must be true or false")
    for step in case.steps:
        kind, value = next(iter(step.items()))
        if kind == "event":
            if not isinstance(value, dict) or set(value) - {"app", "type", "payload"}:
                raise Unsupported("event keys")
            if value.get("app") != "notes" or value.get("type") not in EVENT_TYPES:
                raise Unsupported("the plans row's stand-in emits notes.page_saved only")
        elif kind == "request":
            if not isinstance(value, (str, Mapping)):
                raise Unsupported("request must be text or {text, plans}")
        elif kind == "pin":
            if not isinstance(value, dict) or len(value) != 1:
                raise Unsupported("pin needs exactly one key")
        elif kind == "clock":
            if live_timer:
                raise Unsupported("a live-timer case runs on the wall clock, no clock steps")
        elif kind == "poll":
            if value is not True:
                raise Unsupported("poll must be true")
        elif kind == "assert":
            _assert_predicate(value)
        elif kind == "restart":
            if isinstance(value, dict) and "replay" in value:
                raise Unsupported("restart replay is the outage row's move, not this row's")
            if isinstance(value, dict) and value.get("signal") not in (None, "term"):
                raise Unsupported("restart is graceful on this row; there is no kill move")
            advance = value.get("advance") if isinstance(value, dict) else None
            if advance is not None:
                if live_timer:
                    raise Unsupported("a live-timer case has no controlled clock to advance")
                if type(advance) is not int or isinstance(advance, bool) or advance < 1:
                    raise Unsupported("restart advance must be a positive integer")
        elif kind == "wait":
            _wait_until(value)
        else:
            raise Unsupported(f"step {kind}")
    for predicate in case.predicates:
        kind, spec = next(iter(predicate.items()))
        if kind == "ledger":
            if not isinstance(spec, dict) or set(spec) - LEDGER_FIELDS:
                raise Unsupported("predicate ledger")
        elif kind == "status":
            _status_predicate(spec)
        else:
            raise Unsupported(f"predicate {kind}")
    return live_timer


def _status_predicate(spec: Any) -> None:
    if not isinstance(spec, dict) or set(spec) != STATUS_PREDICATE_KEYS:
        raise Unsupported("predicate status needs path and value")


def _assert_predicate(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict) or len(value) != 1:
        raise Unsupported("assert must wrap exactly one predicate")
    kind, spec = next(iter(value.items()))
    if kind == "status":
        _status_predicate(spec)
    elif kind != "ledger" or not isinstance(spec, dict) or set(spec) - LEDGER_FIELDS:
        raise Unsupported("assert needs one status or ledger predicate")
    return value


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
    if kind == "status":
        _status_predicate(spec)
    elif kind != "ledger" or not isinstance(spec, dict) or set(spec) - LEDGER_FIELDS:
        raise Unsupported("wait until needs one status or ledger predicate")
    if "seconds" in value and (type(value["seconds"]) is not int or value["seconds"] < 1):
        raise Unsupported("wait seconds must be a positive integer")
    return until


# ---------------------------------------------------------------- one server generation


class _Generation:
    """One server on the case's data directory: the app, its lifespan and the soak barrier."""

    def __init__(self, data_dir: Path, seconds: float, agent: _PlansAgent, clock: Any) -> None:
        self._collected = False
        """Whether the attempt already folded this generation's observation into its own."""
        kwargs: dict[str, Any] = (
            {} if clock is None else {"clock": clock, "sleep": _ClockedSleep(clock)}
        )
        self.app = build(
            "default",
            data_dir=data_dir,
            agent_instance=agent,
            **kwargs,
        )
        self._lifespan = self.app.router.lifespan_context(self.app)
        self.night = driver.Night(
            self.app,
            stall_seconds=max(5.0, seconds / 2),
            phase_timeout=seconds,
            drain_timeout=max(30.0, seconds),
            apps={"notes": StandInApp("notes")},
            user=InboxUser(),
            manifests=[_manifest()],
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
        agent: _PlansAgent,
        clock: _ControlledClock | None,
        seconds: float,
    ) -> None:
        self.case = case
        self.directory = directory
        self.data_dir = data_dir
        self.agent = agent
        self.clock = clock
        self.deadline = time.monotonic() + seconds
        self.steps = [False] * len(case.steps)
        self.log: list[str] = []
        self.error_lines: list[str] = []
        self.problems: list[str] = []
        self.stalls: list[dict[str, Any]] = []
        self.unsettled = 0
        self.generation: _Generation | None = None
        self.ledger_seen: list[dict[str, Any]] = []
        self._snapshot_counts: dict[tuple[int, str], int] = {}
        self._generation_index = 0
        self.poll_state: dict[str, int] = {"ready": 0, "held": 0, "waiting": 0}

    def _left(self) -> float:
        return max(1.0, self.deadline - time.monotonic())

    def _app(self) -> Any:
        if self.generation is None:
            raise RuntimeError("no server generation")
        return self.generation.app

    def _collect(self, generation: _Generation) -> None:
        # The play loop, a restart and the finish all reach for the same generation's
        # observation; fold it in once (OpenCode F4 on #2306).
        if generation._collected:
            return
        generation._collected = True
        seen = generation.night.seen
        self.problems.extend(seen.problems)
        self.stalls.extend(seen.stalls)
        self.unsettled += seen.unsettled

    @staticmethod
    def _ledger_key(entry: Mapping[str, Any]) -> str:
        body = {key: value for key, value in entry.items() if key not in ("cursor", "at")}
        return json.dumps(body, sort_keys=True, default=str)

    def _merge_ledger(self, entries: list[dict[str, Any]]) -> None:
        """Add only rows beyond the last snapshot of this generation, preserving real duplicates."""
        generation = self._generation_index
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

    async def _base_status(self) -> dict[str, Any]:
        response = await helpers.request(
            self._app(), "GET", f"/_local/status?space={SPACE}", headers=helpers.AUTH
        )
        return self._read_object(response)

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

    async def _records(self, prefix: str) -> dict[str, Any]:
        return await v0.records(self._app(), prefix, space=SPACE)

    async def _status_doc(self) -> dict[str, Any]:
        """The live status document: the route's, enriched with this row's scalar evidence."""
        doc = await self._base_status()
        doc["engine_tasks"] = {
            name.replace(".", "_"): count for name, count in sorted(self.agent.tasks.items())
        }
        response = await helpers.request(
            self._app(), "GET", "/_local/proactivity", headers=helpers.AUTH
        )
        if response.status == 200:
            try:
                proactivity = json.loads(response.body)
            except (TypeError, ValueError):
                proactivity = {}
            if isinstance(proactivity, dict):
                doc["proactivity_level"] = proactivity.get("level")
                doc["proactivity_counts"] = proactivity.get("counts")
        plans = await self._records("surface/plans/")
        for key, record in plans.items():
            plan_id = str(record.get("plan_id") or key.rsplit("/", 1)[-1])
            doc[f"plan_{PLAN_ID_SAFE.sub('_', plan_id)}_status"] = record.get("status")
        timers = await self._records("scheduler/timers/")
        # Only the plan's own timers count here: command expiries and ``until`` checks are
        # the Runtime's housekeeping, not evidence about the plan firing.
        by_status = {
            status: 0 for status in ("pending", "completed", "discarded", "missed", "failed")
        }
        plan_dues: list[str] = []
        for record in timers.values():
            payload = record.get("payload")
            if not isinstance(payload, dict) or payload.get("kind") not in (
                "plan_step",
                "plan_end",
            ):
                continue
            status = str(record.get("status", "pending"))
            by_status[status] = by_status.get(status, 0) + 1
            if payload.get("kind") == "plan_step":
                due = record.get("due_at")
                if isinstance(due, str):
                    plan_dues.append(due)
        doc["timers"] = by_status
        doc["timer_due_first"] = min(plan_dues) if plan_dues else None
        doc["poll_ready"] = self.poll_state["ready"]
        doc["poll_held"] = self.poll_state["held"]
        doc["poll_waiting"] = self.poll_state["waiting"]
        return doc

    @staticmethod
    def _dotted(document: Any, dotted: str) -> Any:
        """Walk a dotted path, preferring the longest join that names a real key."""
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

    def _ledger_count(self, spec: Mapping[str, Any], ledger: list[dict[str, Any]]) -> bool:
        return _counted(
            spec,
            sum(1 for row in ledger if isinstance(row, dict) and _ledger_matches(row, spec)),
        )

    async def _predicate_holds(self, predicate: dict[str, Any]) -> bool:
        kind, spec = next(iter(predicate.items()))
        if kind == "status":
            return _same(self._dotted(await self._status_doc(), spec["path"]), spec["value"])
        # Mid-case ledger checks must see what earlier generations committed too: fold the
        # current tap into the merged ledger first (dedupe-safe; OpenCode F5 on #2306).
        self._merge_ledger(await self._ledger())
        return self._ledger_count(spec, self.ledger_seen)

    async def _until(self, until: dict[str, Any], window: float) -> bool:
        """Poll one predicate until it holds or the window closes (spec §5.3 ``wait_timeout``)."""
        deadline = time.monotonic() + min(window, self._left())
        while time.monotonic() < deadline:
            try:
                if await self._predicate_holds(until):
                    return True
            except (_EvidenceReadError, RuntimeError):
                pass  # a restarting route is not yet evidence; never count it as empty
            await asyncio.sleep(POLL_SECONDS)
        return False

    async def _assert(self, predicate: dict[str, Any]) -> bool:
        """One mid-case check with a short settle window: deterministic, not a vote."""
        await self.generation.night.settle("assert")  # type: ignore[union-attr]
        return await self._until(predicate, min(5.0, self._left()))

    async def _pin(self, value: Mapping[str, Any]) -> bool:
        app = self._app()
        if "proactivity" in value:
            response = await helpers.request(
                app,
                "PUT",
                "/_local/proactivity",
                headers=HEADERS,
                body=json.dumps({"value": value["proactivity"]}).encode(),
            )
        elif "zone" in value:
            response = await helpers.request(
                app,
                "PUT",
                "/_local/timezone",
                headers=HEADERS,
                body=json.dumps({"zone": value["zone"]}).encode(),
            )
        else:
            setting: dict[str, Any] = {}
            interruptions = value["interruptions"]
            if "quiet_hours" in interruptions:
                setting["pinned_quiet_hours"] = interruptions["quiet_hours"]
            if "cap" in interruptions:
                setting["pinned_cap"] = interruptions["cap"]
            response = await helpers.request(
                app,
                "PUT",
                "/_local/interruptions",
                headers=HEADERS,
                body=json.dumps(setting).encode(),
            )
        return response.status == 200

    async def _poll(self) -> bool:
        response = await helpers.request(
            self._app(), "POST", "/_local/interruptions/poll", headers=HEADERS, body=b""
        )
        if response.status != 200:
            return False
        try:
            items = json.loads(response.body)
        except (TypeError, ValueError):
            return False
        if not isinstance(items, list):
            return False
        # The owner's own request replies ride every poll as always-ready and are never
        # budgeted (#919); they are not announcements, so they do not count here.
        announcements = [item for item in items if item.get("kind") != "answer"]
        self.poll_state = {
            "ready": sum(1 for item in announcements if item.get("interruption") == "ready"),
            "held": sum(1 for item in announcements if item.get("interruption") == "held"),
            "waiting": len(announcements),
        }
        return True

    async def _step(self, index: int) -> None:
        step = self.case.steps[index]
        kind, value = next(iter(step.items()))
        phase = f"step {index + 1} ({kind})"
        if kind == "event":
            message = _message(step)
            if message is None:
                self.steps[index] = False
                return
            response = await app_post(self._app(), message)
            self.steps[index] = response.status == 202
            if self.steps[index]:
                # The next step may move the clock: what this message started must land first.
                await self.generation.night.settle(phase)  # type: ignore[union-attr]
        elif kind == "request":
            text = value if isinstance(value, str) else value["text"]
            response = await helpers.request(
                self._app(),
                "POST",
                "/_local/requests",
                headers=HEADERS,
                body=json.dumps({"text": text}).encode(),
            )
            self.steps[index] = response.status == 202
            if self.steps[index]:
                # Same: a cancellation or move must commit before a later clock step.
                await self.generation.night.settle(phase)  # type: ignore[union-attr]
        elif kind == "pin":
            self.steps[index] = await self._pin(value)
        elif kind == "clock":
            assert self.clock is not None
            if "advance" in value:
                self.clock.advance(int(value["advance"]))
            else:
                at = datetime.fromisoformat(str(value["set"]))
                self.clock.set(at)
            await asyncio.sleep(0)  # let a woken sleeper observe the new instant
            self.steps[index] = True
        elif kind == "poll":
            self.steps[index] = await self._poll()
        elif kind == "assert":
            self.steps[index] = await self._assert(_assert_predicate(value))
        elif kind == "wait":
            if value == "settled":
                await self.generation.night.settle(phase)  # type: ignore[union-attr]
                self.steps[index] = True
            elif isinstance(value, dict) and "until" in value:
                window = value.get("seconds", self._left())
                until = _wait_until(value)
                assert until is not None
                self.steps[index] = await self._until(until, float(window))
            else:
                await asyncio.sleep(min(float(value["seconds"]), self._left()))
                self.steps[index] = True

    async def _restart(self, index: int) -> None:
        """A graceful stop and a new server on the same data directory (``test_restart``).

        With ``restart: {advance: N}`` the controlled clock jumps N seconds *while the server
        is down*, so timers that fell due in the down window are recovered as ``missed`` —
        the window a real outage leaves behind.
        """
        advance = self.case.steps[index]["restart"]
        seconds = advance.get("advance") if isinstance(advance, dict) else None
        generation = self.generation
        if generation is None:
            raise RuntimeError("no server generation")
        self._merge_ledger(list(generation.night.seen.ledger))
        await generation.graceful_stop()
        # Shutdown may drain and commit accepted work: merge and collect what the retired
        # generation saw only after it stopped (the merge dedupes the pre-stop snapshot).
        self._merge_ledger(list(generation.night.seen.ledger))
        self._collect(generation)
        if seconds is not None:
            if self.clock is None:
                raise Unsupported("a live-timer case has no controlled clock to advance")
            self.clock.advance(int(seconds))
        self._generation_index += 1
        # Recovery runs on the new server's start: overdue committed timers are missed and
        # wake the Commander once per space.
        self.generation = await _Generation(
            self.data_dir, self._left(), self.agent, self.clock
        ).__aenter__()
        try:
            status = await self._base_status()
        except Exception:
            self.steps[index] = False
            return
        self.steps[index] = status.get("space") == SPACE

    async def play(self) -> None:
        """Play the steps, one server generation per restart boundary.

        Each segment runs inside the soak's ``session`` so the stand-in's stream is reading
        (and answering commands) while its steps play; the session's end also snapshots the
        tap ledger, which dies with the process on restart.
        """
        try:
            self.generation = await _Generation(
                self.data_dir, self._left(), self.agent, self.clock
            ).__aenter__()
        except Exception as exc:
            raise _BuildFailed(type(exc).__name__) from exc
        index = 0
        while index < len(self.case.steps):
            generation = self.generation
            segment_end = index
            while (
                segment_end < len(self.case.steps)
                and next(iter(self.case.steps[segment_end])) != "restart"
            ):
                segment_end += 1

            async def segment(
                indices: range = range(index, segment_end), gen: _Generation = generation
            ) -> None:
                # The soak registers the manifests inside the session: the stand-in's stream
                # must already be reading for prepare's connected-wait to pass.
                await gen.night.prepare()
                for i in indices:
                    try:
                        await asyncio.wait_for(self._step(i), timeout=self._left())
                    except Exception as exc:
                        self.steps[i] = False
                        self.log.append(f"step {i + 1} failed: {type(exc).__name__}")
                        return
                    if not self.steps[i]:
                        self.log.append(f"step {i + 1} failed; later steps not run")
                        return

            await generation.night.session(segment)
            if not all(self.steps[index:segment_end]):
                # A failed step ends the case: no restart, no later segments (OpenCode F6
                # on #2306). The check must read the segment that just ran, before index
                # moves — the round-3 review caught the first fix reading an empty slice.
                # The final generation is folded into the evidence in finish.
                break
            index = segment_end
            if index >= len(self.case.steps):
                break
            try:
                # The deadline bounds the stop and the new build/start like every other
                # step: a stalled shutdown or startup fails the case inside its budget,
                # never past it (OpenCode F7 on #2306).
                await asyncio.wait_for(self._restart(index), timeout=self._left())
            except Exception as exc:
                self.steps[index] = False
                self.log.append(f"step {index + 1} failed: {type(exc).__name__}")
                return
            if not self.steps[index]:
                self.log.append(f"step {index + 1} failed; later steps not run")
                return
            index += 1
        if self.case.steps[-1] != {"wait": "settled"}:  # spec §5.3: an implicit final settle
            try:
                await asyncio.wait_for(self._implicit_settle(), timeout=self._left())
            except Exception as exc:
                self.problems.append(f"final settle failed: {type(exc).__name__}")

    async def _implicit_settle(self) -> None:
        if self.generation is not None:
            await self.generation.night.settle("final settle")

    async def finish(self) -> dict[str, Any]:
        """Read the evidence off the final generation and stop it gracefully."""
        generation = self.generation
        if generation is None:
            return {"blocked": "no server generation survived the case"}
        failure: dict[str, Any] | None = None
        try:
            await asyncio.wait_for(self._implicit_settle(), timeout=self._left())
            evidence = await asyncio.wait_for(self._read_evidence(), timeout=self._left())
            self._merge_ledger(evidence.get("ledger", []))
            evidence["ledger"] = list(self.ledger_seen)
        except TimeoutError:
            evidence = {"ledger": list(self.ledger_seen), "feed": [], "status": {}}
            failure = {"blocked": "final settle or evidence read timed out", "calls_used": 0}
        except Exception as exc:
            evidence = {"ledger": list(self.ledger_seen), "feed": [], "status": {}}
            failure = {
                "blocked": f"final settle or evidence read failed: {type(exc).__name__}",
                "calls_used": 0,
            }
        finally:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(generation.graceful_stop(), timeout=self._left())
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
        response = await helpers.request(app, "GET", "/_local/feed", headers=helpers.AUTH)
        if response.status != 200:
            raise _EvidenceReadError(f"feed evidence route answered {response.status}")
        try:
            body = json.loads(response.body)
        except (TypeError, ValueError) as exc:
            raise _EvidenceReadError("feed evidence route returned malformed JSON") from exc
        if not isinstance(body, list):
            raise _EvidenceReadError("feed evidence has no list")
        status = await self._status_doc()
        return {"ledger": ledger, "feed": body, "status": status}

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


# ---------------------------------------------------------------- predicates and receipt


def _predicates(attempt: _Attempt, case: Case) -> list[bool]:
    """Each declared predicate against the evidence the final generation wrote."""
    ledger_path = attempt.directory / "ledger.json"
    status_path = attempt.directory / "status.json"
    ledger = json.loads(ledger_path.read_text(encoding="utf-8")) if ledger_path.is_file() else []
    status = json.loads(status_path.read_text(encoding="utf-8")) if status_path.is_file() else {}
    results = []
    for predicate in case.predicates:
        kind, spec = next(iter(predicate.items()))
        if kind == "ledger":
            results.append(
                _counted(
                    spec,
                    sum(
                        1 for row in ledger if isinstance(row, dict) and _ledger_matches(row, spec)
                    ),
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
        return blocked("the plans entrypoint runs the fake row alone", calls=0)
    if context.get("max_calls") != 0:
        return blocked("the offline row spends no calls", calls=0)
    artifact_dir = context.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        raise ValueError("the runner gives every attempt an artifact directory")
    try:
        live_timer = _admit(checked)
    except Unsupported as exc:
        return blocked(f"unsupported case: {exc}", calls=0)
    # One clock drives both the build (unless the case is the live-timer anchor) and the
    # resolution of relative plan times; the anchor resolves against the wall clock.
    start = datetime.now(UTC) if live_timer else datetime(2026, 11, 3, 12, 0, tzinfo=UTC)
    clock = _ControlledClock(start, live=live_timer)
    try:
        scripts = _request_scripts(checked, clock)
    except Unsupported as exc:
        return blocked(f"unsupported case: {exc}", calls=0)
    agent = _PlansAgent(clock, scripts)
    build_clock = None if live_timer else clock
    seconds = max(30.0, checked.budget.minutes * 60 - RESERVE_SECONDS)
    with (
        tempfile.TemporaryDirectory(prefix="ppma-plans-case-") as data,
        driver.capture_errors() as errors,
    ):
        attempt = _Attempt(checked, Path(artifact_dir), Path(data), agent, build_clock, seconds)
        attempt.error_lines = errors.lines

        async def drive() -> dict[str, Any]:
            try:
                await attempt.play()
            except _BuildFailed as exc:
                return blocked(f"the row could not be built: {exc}", calls=0)
            declined = await attempt.finish()
            if "blocked" in declined:
                return declined
            receipt = {
                "steps": attempt.steps,
                "predicates": _predicates(attempt, checked),
                # The spec's settles/no_errors invariants read the same signals: a settled
                # barrier that gave up, a stall, or a captured ERROR line fails the attempt
                # even when every declared step completed (OpenCode F12 on #2306).
                "hard_invariants": (
                    all(attempt.steps)
                    and not attempt.problems
                    and not attempt.stalls
                    and attempt.unsettled == 0
                    and not attempt.error_lines
                ),
                "calls_used": 0,
            }
            if not receipt["hard_invariants"]:
                code = "step_failed" if not all(attempt.steps) else "driver_problem"
                receipt["failure_code"] = code
            return receipt

        return asyncio.run(drive())
