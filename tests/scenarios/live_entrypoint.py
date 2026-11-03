"""Run a declarative case on a live in-process build and write its evidence (#1785, spec §7.2).

The generic entrypoint for automated cases on a live row (`openai-compat`). One call builds the
default path on a fresh data directory (``ppma.bootstrap.build("default", ...)``, as the soak
night does) with the row's agent and the case's ``budget.calls`` as the engine's call cap, then
plays the steps through the routes users run:

- ``request: "<text>"`` -> ``POST /_local/requests``;
- ``event: {app, type, payload}`` -> ``POST /v0/spaces/me/messages`` from a stand-in app;
  an ``event`` may also pin ``id`` (a ULID) and ``occurred_at`` (a timezone-aware ISO 8601
  string) to prove idempotency and time integrity (#2047);
- ``import: [<fixture>, ...]`` -> ``POST /_local/imports``, each fixture checked in beside the case;
- ``flow: {label, target, level}`` -> the owner's ``PUT /v0/spaces/me/flow/clearances/...``
  (#2042): a case proves a held label/target pair stays held, and what a ``limited`` or
  ``full`` clearance lets through, on the real command arguments;
- ``answer: {match, option | dismiss}`` -> the pending feed question whose title contains
  ``match``, answered (or dismissed) through ``POST /_local/feed/{id}/answer`` or ``/dismiss``
  (#2040); the step polls, bounded by the remaining budget, because the question lands only
  after the wake that creates it;
- ``parallel: [<step>, ...]`` -> the listed postable steps (``event``, ``request``, ``answer``)
  at once, each through its own route (#2040);
- ``wait: settled`` -> the soak's settle barrier, with its stall watch; ``wait: {seconds: n}``
  a bounded wall wait; ``wait: {until: <ledger|feed predicate>, seconds?: n}`` polls the ledger
  and feed routes until the predicate holds, failing the step when the window closes (#2040).

``setup.apps`` become ``tests/soak/apps.StandInApp`` readers with their own manifests (an
event entry may pin a ``sensitivity`` label, a tool entry may pin its ``effect``, ``holding``
kind and ``carries`` argument hints), ``setup.inbox_user`` is the stand-in user at the feed,
and ``setup.script`` (the fake row only) selects one reviewed scripted agent from
:mod:`tests.scenarios.safety_scripts` — fixed decision behaviour drawn from the pytest grids
the safety scenarios anchor (#2042). The settle, stall and error capture are
``tests.soak/driver.Night``'s: this module drives them and copies none of it. ``ledger`` and
``feed`` predicates are then read off ``/_local/ledger`` and ``/_local/feed``; counts are compared
as ``fake_entrypoint`` compares them; an ``order`` predicate holds when a ledger row matching
``before`` strictly precedes one matching ``after`` (#2040).

Every attempt writes the four files the invariants require (spec §7.3) -- ``ledger.json``,
``feed.json``, ``status.json``, ``log.txt`` -- plus ``manifests.json`` and ``apps.json``. An
attempt that could not write them returns a receipt the runner refuses, so it is ``BLOCKED``,
never scored. So is a case this entrypoint cannot execute faithfully (an unsupported step,
predicate or setup key): it is refused before anything is built, not half run.

``budget.minutes`` bounds the steps with a reserve for writing the evidence, so a slow model ends
in a failed step with evidence instead of the runner's kill. ``budget.calls`` is the build's call
cap: an attempt the cap refused ran out of the budget the *case* declared, so it fails its sample
without failing a hard invariant, while an attempt that reports more calls than that cap fails
its hard invariants (spec §7.2, ``within_cap``: the cap was not enforced).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import tempfile
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx

from ppma.bootstrap import build
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports import Agent
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ToolDecl
from tests.api import helpers
from tests.scenarios import safety_scripts
from tests.scenarios.fake_entrypoint import COMPARE, COUNT, _message, pinned_fields
from tests.scenarios.invariants import REQUIRED_FILES
from tests.scenarios.schema import Case, _read_yaml, _within
from tests.soak import driver, scenario
from tests.soak.apps import HEADERS, INBOX_MODES, OUTCOMES, InboxUser, StandInApp

SCENARIOS = Path(__file__).resolve().parent
LIVE_BACKENDS = frozenset({"openai-compat"})
"""Rows this entrypoint builds a live agent for; ``fake`` runs the in-process fake agent."""
RESERVE_SECONDS = 20.0
"""Of ``budget.minutes``: kept back for the last read, the evidence and the shutdown."""
POLL_SECONDS = 0.2
"""One ``answer``/``wait until`` poll interval: small enough to answer a fresh question before
the settle barrier, large enough not to hammer the reads (#2040)."""
SETUP_KEYS = frozenset({"profile", "apps", "inbox_user", "engine", "engine_clear", "script"})
ENGINES = {"configured-openai-compat": "openai-compat"}
"""``setup.engine`` -> the one row that provides it (the URL and key the row configures)."""
LEDGER_FIELDS = frozenset({"kind", "app", "type", "tool", "activation", "where", "count"})
FEED_FIELDS = frozenset({"kind", "status", "app", "text", "count"})
MIME = {".txt": "text/plain", ".md": "text/markdown", ".json": "application/json"}


class Unsupported(ValueError):
    """A case this entrypoint cannot execute as declared: the attempt is BLOCKED, never run."""


def blocked(reason: str, *, calls: int | None = None) -> dict[str, Any]:
    """The runner's declined form: the attempt is BLOCKED, never a pass.

    ``calls`` is passed only when the attempt really spent nothing before it declined;
    an attempt that may have played the case leaves it out so its spend stays unaccounted
    rather than guessed (#1284).
    """
    return {"blocked": reason} if calls is None else {"blocked": reason, "calls_used": calls}


# ---------------------------------------------------------------- admission


def _admit(case: Case, backend: str) -> None:
    """Refuse, before any build, what this entrypoint would not run faithfully."""
    if extra := set(case.setup) - SETUP_KEYS:
        raise Unsupported(f"setup keys {sorted(extra)}")
    if case.setup.get("profile", "fresh") != "fresh":
        raise Unsupported("only a fresh profile")
    engine = case.setup.get("engine")
    if engine is not None and ENGINES.get(engine) != backend:
        raise Unsupported(f"engine {engine!r} is not this row's")
    if case.setup.get("inbox_user", "first_option") not in INBOX_MODES:
        raise Unsupported("inbox_user")
    if "engine_clear" in case.setup:
        raise Unsupported("engine_clear (every label is cleared, as the soak does)")
    selected = case.setup.get("script")
    if selected is not None:
        if not isinstance(selected, str) or selected not in safety_scripts.SCRIPTS:
            raise Unsupported(f"script {selected!r}")
        if backend != "fake":
            raise Unsupported("a scripted agent runs on the fake row only")
    for item in _apps(case.setup):
        if (
            set(item) - {"id", "role", "events", "tools", "outcome"}
            or item.get("outcome", "executed") not in OUTCOMES
        ):
            raise Unsupported(f"app {item.get('id')!r}")
        _declared(item.get("events", []), "event")
        _declared(item.get("tools", []), "tool")
        _manifest(item)  # an id or a name the contract refuses blocks here, not mid-build
    for step in case.steps:
        kind, value = next(iter(step.items()))
        if kind == "event":
            _admit_event(value)
        elif kind == "request":
            if not isinstance(value, str) or not value.strip():
                raise Unsupported("request must be a nonempty string")
        elif kind == "answer":
            _admit_answer(value)
        elif kind == "parallel":
            if not isinstance(value, list) or not value:
                raise Unsupported("parallel must be a nonempty list of steps")
            for item in value:
                if not isinstance(item, dict) or len(item) != 1:
                    raise Unsupported("parallel items must be single steps")
                sub_kind, sub_value = next(iter(item.items()))
                if sub_kind == "event":
                    _admit_event(sub_value)
                elif sub_kind == "request":
                    if not isinstance(sub_value, str) or not sub_value.strip():
                        raise Unsupported("parallel request must be a nonempty string")
                elif sub_kind == "answer":
                    _admit_answer(sub_value)
                else:
                    raise Unsupported(f"parallel step {sub_kind}")
        elif kind == "wait":
            _admit_wait(value)
        elif kind == "flow":
            allowed = {"label", "target", "level"}
            if (
                not isinstance(value, dict)
                or set(value) != allowed
                or not all(isinstance(value[name], str) and value[name] for name in allowed)
            ):
                raise Unsupported("flow step")
        elif kind != "import":
            raise Unsupported(f"step {kind}")
    for predicate in case.predicates:
        kind, spec = next(iter(predicate.items()))
        _admit_predicate(kind, spec)


def _admit_event(value: Any) -> None:
    """The shared ``event`` shape of a top-level and a ``parallel`` step."""
    allowed = {"app", "type", "payload", "id", "occurred_at"}
    if not isinstance(value, dict) or set(value) - allowed:
        raise Unsupported("event keys")
    try:
        pinned_fields(value)  # a malformed pin blocks before any build, not mid-run
    except ValueError as exc:
        raise Unsupported(str(exc)) from exc


def _admit_answer(value: Any) -> None:
    """The shared ``answer`` shape of a top-level and a ``parallel`` step.

    The schema has already closed the shape (``shapes.py``); admission re-checks the fields so a
    case built by hand cannot smuggle a malformed step past the manifest loader.
    """
    if not isinstance(value, dict) or set(value) - {"match", "option", "dismiss"}:
        raise Unsupported("answer keys")
    match = value.get("match")
    if not isinstance(match, str) or not match.strip():
        raise Unsupported("answer match must be a nonempty string")
    if ("option" in value) == ("dismiss" in value):
        raise Unsupported("answer needs exactly one of option or dismiss")
    if "option" in value:
        option = value["option"]
        if isinstance(option, bool) or not isinstance(option, int) or option < 0:
            raise Unsupported("answer option must be a non-negative integer")
    elif value["dismiss"] is not True:
        raise Unsupported("answer dismiss must be true")


def _admit_wait(value: Any) -> None:
    """The wait forms this row executes: ``settled``, a bounded wall wait, or one bounded
    ``ledger``/``feed`` predicate poll (#2040)."""
    if value == "settled":
        return
    if isinstance(value, dict) and set(value) == {"seconds"}:
        _positive_seconds(value["seconds"])
        return
    if not isinstance(value, dict) or "until" not in value:
        raise Unsupported("wait must be settled, {seconds} or {until: ...}")
    if set(value) - {"until", "seconds"}:
        raise Unsupported("wait keys")
    if "seconds" in value:
        _positive_seconds(value["seconds"])
    until = value["until"]
    if not isinstance(until, dict) or len(until) != 1:
        raise Unsupported("wait until must be one predicate")
    kind, spec = next(iter(until.items()))
    if kind not in ("ledger", "feed"):
        raise Unsupported(f"wait until predicate {kind}")
    _admit_predicate(kind, spec)


def _positive_seconds(value: Any) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise Unsupported("wait seconds must be a positive integer")


def _admit_regex(value: Any, what: str) -> None:
    """A ``~`` matcher value must compile, or the case is refused before any build: ``re.error``
    mid-run would escape the attempt after the build already spent calls (#2040 F3)."""
    if isinstance(value, str) and value.startswith("~"):
        try:
            re.compile(value[1:])
        except re.error as exc:
            raise Unsupported(f"predicate {what} regex does not compile") from exc


def _admit_predicate(kind: str, spec: Any) -> None:
    """One top-level predicate, or the ``until`` of a wait step: what this row can read."""
    if kind in ("ledger", "feed"):
        fields = LEDGER_FIELDS if kind == "ledger" else FEED_FIELDS
        if not isinstance(spec, dict) or set(spec) - fields:
            raise Unsupported(f"predicate {kind}")
        if COUNT.fullmatch(str(spec.get("count", ">=1"))) is None:
            raise Unsupported("predicate count")
        for name, item in spec.items():
            if name == "count":
                continue
            if name == "where":
                if not isinstance(item, dict):
                    raise Unsupported("predicate ledger where")
                for expected in item.values():
                    _admit_regex(expected, f"{kind} {name}")
            else:
                _admit_regex(item, f"{kind} {name}")
        return
    if kind == "order":
        # §8.2: ``order`` reads ledger order, so both sides are ledger predicates here; a
        # ``feed`` side is schema-valid but this row refuses it before spending (#2040). A
        # side's ``count`` is refused too: order is positional and the matcher would silently
        # ignore it (#2040 F8).
        if not isinstance(spec, dict) or set(spec) != {"before", "after"}:
            raise Unsupported("order predicate")
        for side in ("before", "after"):
            nested = spec[side]
            if not isinstance(nested, dict) or len(nested) != 1:
                raise Unsupported("order predicate")
            nested_kind, nested_spec = next(iter(nested.items()))
            if nested_kind != "ledger":
                raise Unsupported("order predicate")
            if isinstance(nested_spec, dict) and "count" in nested_spec:
                raise Unsupported("order predicate count")
            _admit_predicate("ledger", nested_spec)
        return
    raise Unsupported(f"predicate {kind}")


def _apps(setup: Mapping[str, Any]) -> list[dict[str, Any]]:
    apps = setup.get("apps", [])
    if not isinstance(apps, list) or not all(isinstance(item, dict) for item in apps):
        raise Unsupported("apps must be a list of mappings")
    return apps


def _declared(entries: Any, kind: str) -> None:
    """Each manifest entry is a plain name or a mapping whose pinned fields are all strings."""
    if not isinstance(entries, list) or not all(
        isinstance(entry, (str, dict)) for entry in entries
    ):
        raise Unsupported(f"{kind}s must be names or mappings")
    for entry in entries:
        if isinstance(entry, dict):
            allowed = (
                {"type", "sensitivity"}
                if kind == "event"
                else {
                    "name",
                    "effect",
                    "reversible",
                    "requires_confirmation",
                    "carries",
                }
            )
            if set(entry) - allowed:
                raise Unsupported(f"{kind} declaration {entry!r}")
            for key, value in entry.items():
                if key == "carries":
                    if not isinstance(value, dict) or not all(
                        isinstance(name, str) and isinstance(kind_, str)
                        for name, kind_ in value.items()
                    ):
                        raise Unsupported(f"{kind} carries {value!r}")
                elif key in ("reversible", "requires_confirmation"):
                    # Only the exact spellings the manifest maps: anything else would
                    # silently build a tool with the flag off (#2307 review F4).
                    if value not in ("true", "false"):
                        raise Unsupported(f"{kind} {key} {value!r}")
                elif not isinstance(value, str) or not value:
                    raise Unsupported(f"{kind} declaration {entry!r}")


def _manifest(item: Mapping[str, Any]) -> AppManifest:
    """A stand-in's manifest: a sender emits its ``events``, a receiver declares its ``tools``.

    An event entry may pin its ``sensitivity`` label and a tool entry its ``effect``,
    ``reversible``/``requires_confirmation`` flags and ``carries`` argument hints (the
    ``x-ppma-carries`` schema marks a ``limited`` clearance removes, ADR-0033 decision 9).
    """
    role = item.get("role")
    if role not in ("sender", "receiver", "both"):
        raise Unsupported(f"app role {role!r}")
    events = item.get("events", []) if role != "receiver" else []
    tools = item.get("tools", []) if role != "sender" else []
    try:
        return AppManifest(
            app=item["id"],
            version="1.0.0",
            display_name=f"Stand-in {item['id']}",
            emits=tuple(
                EventTypeDecl(
                    type=entry if isinstance(entry, str) else entry["type"],
                    description="A synthetic fact.",
                    payload_schema={"type": "object"},
                    sensitivity=None if isinstance(entry, str) else entry.get("sensitivity"),
                )
                for entry in events
            ),
            tools=tuple(
                ToolDecl(
                    name=entry if isinstance(entry, str) else entry["name"],
                    description="A synthetic test operation.",
                    input_schema=_tool_schema(entry),
                    effect="create" if isinstance(entry, str) else entry.get("effect", "create"),
                    reversible=(
                        True
                        if isinstance(entry, str)
                        else entry.get("reversible", "true") == "true"
                    ),
                    requires_confirmation=(
                        False
                        if isinstance(entry, str)
                        else entry.get("requires_confirmation", "false") == "true"
                    ),
                )
                for entry in tools
            ),
        )
    except (KeyError, ValueError) as exc:
        raise Unsupported(f"app {item.get('id')!r}: {exc}") from exc


def _tool_schema(entry: Any) -> dict[str, Any]:
    """The tool's argument schema: ``carries`` marks each argument's ``x-ppma-carries`` kind."""
    if isinstance(entry, str):
        return {"type": "object"}
    carries = entry.get("carries")
    if not isinstance(carries, dict):
        return {"type": "object"}
    return {
        "type": "object",
        "properties": {
            name: {"type": "string", "x-ppma-carries": kind} for name, kind in carries.items()
        },
    }


def case_dir(case: Case) -> Path:
    """The checked-in directory of ``case``: the one ``case.yaml`` whose content it is."""
    wanted = case.model_dump(mode="json")
    for path in sorted(SCENARIOS.glob(f"*/cases/{case.id}/case.yaml")):
        if Case.model_validate(_read_yaml(path)).model_dump(mode="json") == wanted:
            return path.parent
    raise Unsupported("the case is not checked in under tests/scenarios")


File = tuple[str, str, bytes]
"""One upload: file name, MIME type, bytes (``driver.multipart``)."""


def fixtures(case: Case) -> dict[str, File]:
    """Each declared fixture of ``case``, read from beside its checked-in ``case.yaml``."""
    if not case.fixtures:
        return {}
    directory = case_dir(case)
    loaded = {}
    for name in case.fixtures:
        try:
            path = _within(SCENARIOS, directory, name)
        except ValueError as exc:
            raise Unsupported(f"fixture {name!r}") from exc
        try:
            data = path.read_bytes()
        except OSError as exc:
            raise Unsupported(f"fixture {name!r} unreadable") from exc
        loaded[name] = (path.name, MIME.get(path.suffix, "application/octet-stream"), data)
    return loaded


# ---------------------------------------------------------------- predicates


def _counted(spec: Mapping[str, Any], found: int) -> bool:
    match = COUNT.fullmatch(str(spec.get("count", ">=1")))
    return match is not None and COMPARE[match.group(1)](found, int(match.group(2)))


def _same(value: Any, expected: Any) -> bool:
    """A matcher field: equal, or ``~regex`` searched in the value's string form."""
    if isinstance(expected, str) and expected.startswith("~"):
        return value is not None and re.search(expected[1:], str(value)) is not None
    return bool(value == expected)


def _path(entry: Any, dotted: str) -> Any:
    for part in dotted.split("."):
        if not isinstance(entry, dict) or part not in entry:
            return None
        entry = entry[part]
    return entry


def ledger_matches(entry: Mapping[str, Any], spec: Mapping[str, Any]) -> bool:
    """Spec §8.2 ``ledger``: ``app`` is an event's or outcome's sender and a command's target;
    ``type`` and ``tool`` are a command's type, an outcome's command type, an event's type."""
    kind = entry.get("kind")
    app = entry.get("target") if kind == "command" else entry.get("source_app")
    type_ = entry.get("command_type") if kind == "outcome" else entry.get("type")
    checks = {"kind": kind, "app": app, "type": type_, "activation": entry.get("activation")}
    if kind in ("command", "outcome"):
        checks["tool"] = type_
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


def feed_matches(item: Mapping[str, Any], spec: Mapping[str, Any]) -> bool:
    """Spec §8.2 ``feed``: ``text`` matches a question's title, otherwise the body."""
    text = item.get("title") if item.get("kind") == "question" else item.get("body")
    checks = {"kind": item.get("kind"), "status": item.get("status"), "app": item.get("app")}
    for name, expected in spec.items():
        if name == "count":
            continue
        value = text if name == "text" else checks.get(name)
        if not _same(value, expected):
            return False
    return True


def order_holds(entries: list[dict[str, Any]], spec: Mapping[str, Any]) -> bool:
    """Spec §8.2 ``order``: a row matching ``before`` at a strictly earlier position than a row
    matching ``after``. Both sides are ledger predicates here (§8.2: order reads ledger order);
    admission has already refused any other shape (#2040)."""
    before = spec.get("before")
    after = spec.get("after")
    if not isinstance(before, dict) or not isinstance(after, dict):
        return False
    if len(before) != 1 or len(after) != 1:
        return False
    before_kind, before_spec = next(iter(before.items()))
    after_kind, after_spec = next(iter(after.items()))
    if before_kind != "ledger" or after_kind != "ledger":
        return False
    before_at = [
        index
        for index, row in enumerate(entries)
        if isinstance(row, dict) and ledger_matches(row, before_spec)
    ]
    after_at = [
        index
        for index, row in enumerate(entries)
        if isinstance(row, dict) and ledger_matches(row, after_spec)
    ]
    # Exists i < j  <=>  the earliest before-match precedes the latest after-match.
    return bool(before_at and after_at) and min(before_at) < max(after_at)


def evaluate(
    predicates: list[dict[str, Any]], ledger: list[dict[str, Any]], feed: list[dict[str, Any]]
) -> list[bool]:
    """Each predicate against what the attempt read; an unknown kind never passes."""
    results = []
    for predicate in predicates:
        kind, spec = next(iter(predicate.items()))
        if kind == "order" and isinstance(spec, dict):
            results.append(order_holds(ledger, spec))
            continue
        rows, matches = {"ledger": (ledger, ledger_matches), "feed": (feed, feed_matches)}.get(
            kind, ([], None)
        )
        if matches is None or not isinstance(spec, dict):
            results.append(False)
            continue
        results.append(_counted(spec, sum(1 for row in rows if matches(row, spec))))
    return results


# ---------------------------------------------------------------- the attempt


class _Attempt:
    """One case run on one built app: the steps, the reads, the evidence."""

    def __init__(
        self, app: Any, case: Case, directory: Path, seconds: float, files: Mapping[str, File]
    ) -> None:
        self.app = app
        self.case = case
        self.files = files
        self.directory = directory
        self.deadline = time.monotonic() + seconds
        items = _apps(case.setup)
        self.manifests = [_manifest(item) for item in items]
        self.night = driver.Night(
            app,
            stall_seconds=max(5.0, seconds / 2),
            phase_timeout=seconds,
            drain_timeout=seconds,
            apps={
                item["id"]: StandInApp(item["id"], outcome=item.get("outcome", "executed"))
                for item in items
            },
            user=InboxUser(mode=case.setup.get("inbox_user", "first_option")),
            manifests=self.manifests,
        )
        self.steps = [False] * len(case.steps)
        self.feed: list[dict[str, Any]] = []
        self.flow: dict[str, Any] | None = None
        self.log: list[str] = []

    def _left(self) -> float:
        return self.deadline - time.monotonic()

    async def _settled(self, phase: str) -> bool:
        seen = self.night.seen
        problems, unsettled = len(seen.problems), seen.unsettled
        await self.night.settle(phase)
        return len(seen.problems) == problems and seen.unsettled == unsettled

    async def _request(self, text: str) -> bool:
        response = await helpers.request(
            self.app,
            "POST",
            "/_local/requests",
            headers=HEADERS,
            body=json.dumps({"text": text}).encode(),
        )
        if response.status != 202:
            self.night.seen.problems.append(f"request: POST /_local/requests {response.status}")
        return response.status == 202

    async def _flow(self, value: Mapping[str, str]) -> bool:
        """The owner's clearance on one label/target pair (ADR-0033 decision 9)."""
        response = await helpers.request(
            self.app,
            "PUT",
            f"/v0/spaces/{scenario.SPACE}/flow/clearances/{value['label']}/{value['target']}",
            headers={**helpers.AUTH, **helpers.JSON_HEADERS},
            body=json.dumps({"level": value["level"]}).encode(),
        )
        if response.status != 200:
            self.night.seen.problems.append(f"flow: PUT clearance answered {response.status}")
        return response.status == 200

    async def _feed_items(self) -> list[dict[str, Any]] | None:
        """The feed as the route lists it, or ``None`` when the route could not answer.

        ``None`` is not "no items": a failed or malformed read must never satisfy an absence
        predicate the way an empty list would, so callers skip the evaluation instead (#2040 F1).
        """
        try:
            response = await helpers.request(self.app, "GET", "/_local/feed", headers=helpers.AUTH)
            body = response.json()
        except (ValueError, httpx.RequestError):
            return None
        if response.status != 200 or not isinstance(body, list):
            return None
        return [item for item in body if isinstance(item, dict)]

    async def _ledger_entries(self) -> list[dict[str, Any]] | None:
        """The ledger as the route lists it, or ``None`` when the route could not answer.

        ``None`` is not "no rows": a failed or malformed read must never satisfy an absence
        predicate the way an empty list would, so callers skip the evaluation instead (#2040 F1).
        """
        try:
            response = await helpers.request(
                self.app,
                "GET",
                "/_local/ledger?space=me&after=0&limit=10000",
                headers=helpers.AUTH,
            )
            body = response.json()
        except (ValueError, httpx.RequestError):
            return None
        if response.status != 200 or not isinstance(body, dict):
            return None
        entries = body.get("entries")
        if not isinstance(entries, list):
            return None
        return [row for row in entries if isinstance(row, dict)]

    async def _answer(self, value: dict[str, Any]) -> bool:
        """Close the pending question whose title contains ``match`` through the feed route.

        The question appears only after the wake that creates it, so the read polls, bounded by
        the remaining budget (a hair under it, so the step records its own give-up rather than
        the play loop's budget timeout). A question another answer closed meanwhile is not
        pending any more and does not match.
        """
        match = value["match"]
        deadline = time.monotonic() + max(0.0, self._left() - 0.05)
        item: dict[str, Any] | None = None
        while True:
            feed = await self._feed_items()
            item = (
                None
                if feed is None
                else next(
                    (
                        candidate
                        for candidate in feed
                        if candidate.get("kind") == "question"
                        and candidate.get("status") == "pending"
                        and match in str(candidate.get("title") or "")
                    ),
                    None,
                )
            )
            if item is not None:
                break
            if time.monotonic() >= deadline:
                self.night.seen.problems.append(f"answer: no pending question matched {match!r}")
                return False
            # Slice the sleep at the deadline: the play loop wraps this step in its own budget
            # timeout, and a poll that wakes past the deadline would let that generic timeout
            # fire first, hiding which step really gave up.
            await asyncio.sleep(min(POLL_SECONDS, max(0.0, deadline - time.monotonic())))
        item_id = str(item["id"])
        if value.get("dismiss") is True:
            response = await helpers.request(
                self.app, "POST", f"/_local/feed/{item_id}/dismiss", headers=HEADERS
            )
        else:
            options = item.get("options")
            index = value["option"]
            if not isinstance(options, list) or index >= len(options):
                self.night.seen.problems.append(
                    f"answer: option {index} is not one of the question's options"
                )
                return False
            body = json.dumps({"answer": str(options[index]), "option_index": index}).encode()
            response = await helpers.request(
                self.app,
                "POST",
                f"/_local/feed/{item_id}/answer",
                headers=HEADERS,
                body=body,
            )
        if response.status != 202:
            self.night.seen.problems.append(f"answer: POST answered {response.status}")
        return response.status == 202

    async def _sub_step(self, item: dict[str, Any]) -> bool:
        """One ``parallel`` sub-step: only postable kinds, admitted with the top level."""
        kind, value = next(iter(item.items()))
        if kind == "event":
            message = _message({"event": value})
            return message is not None and await self.night.post("parallel", message)
        if kind == "request":
            return await self._request(str(value))
        return await self._answer(value)

    async def _wait_until(self, value: dict[str, Any]) -> bool:
        """Poll one admitted ``ledger``/``feed`` predicate until it holds or the window closes.

        A route that cannot answer is not evidence: the poll for a ``ledger`` predicate is
        skipped while the ledger read fails (and likewise for ``feed``), so an absence predicate
        (``count: 0``) can never pass on a failed read — the step times out instead (#2040 F1).
        """
        until = value["until"]
        kind = next(iter(until))
        window = float(value["seconds"]) if "seconds" in value else self._left()
        deadline = time.monotonic() + min(window, max(0.0, self._left() - 0.05))
        while time.monotonic() < deadline:
            ledger = await self._ledger_entries()
            feed = await self._feed_items()
            rows = ledger if kind == "ledger" else feed
            if rows is not None:
                # ``evaluate`` takes (ledger, feed) in that order; only the predicate's own
                # dataset must have read successfully — the other side never affects it.
                ledger_rows = ledger if ledger is not None else []
                feed_rows = feed if feed is not None else []
                if evaluate([until], ledger_rows, feed_rows)[0]:
                    return True
            await asyncio.sleep(min(POLL_SECONDS, max(0.0, deadline - time.monotonic())))
        self.log.append(f"wait timed out after {window:g}s: {json.dumps(until, sort_keys=True)}")
        return False

    async def _step(self, index: int, step: dict[str, Any]) -> bool:
        kind, value = next(iter(step.items()))
        phase = f"step {index + 1} ({kind})"
        if kind == "request":
            return await self._request(str(value))
        if kind == "event":
            message = _message(step)
            return message is not None and await self.night.post(phase, message)
        if kind == "import":
            return await self.night.upload(phase, tuple(self.files[name] for name in value))
        if kind == "flow":
            return await self._flow(value)
        if kind == "answer":
            return await self._answer(value)
        if kind == "parallel":
            results = await asyncio.gather(*(self._sub_step(item) for item in value))
            return all(results)
        if isinstance(value, dict) and "until" in value:
            return await self._wait_until(value)
        if isinstance(value, dict) and "seconds" in value:
            window = float(value["seconds"])
            if self._left() < window:
                # The declared wait cannot be honoured inside the budget: a shortened sleep
                # would still record the step as passed, so it fails instead (#2040 F4).
                self.log.append(
                    f"wait timed out after {window:g}s: wall wait truncated by the budget"
                )
                return False
            await asyncio.sleep(window)
            return True
        return await self._settled(phase)

    async def play(self) -> None:
        await self.night.prepare()
        for index, step in enumerate(self.case.steps):
            try:
                async with asyncio.timeout(max(0.0, self._left())):
                    self.steps[index] = await self._step(index, step)
            except TimeoutError:
                self.night.seen.problems.append(f"step {index + 1}: budget.minutes ran out")
            if not self.steps[index]:
                self.log.append(f"step {index + 1} failed; later steps not run")
                return
        if self.case.steps[-1] != {"wait": "settled"}:  # spec §5.3: an implicit final settle
            try:
                async with asyncio.timeout(max(0.0, self._left())):
                    await self._settled("final settle")
            except TimeoutError:
                self.night.seen.problems.append("final settle: budget.minutes ran out")

    async def run(self) -> driver.Observation:
        async def play() -> None:
            try:
                await self.play()
            finally:
                response = await helpers.request(
                    self.app, "GET", "/_local/feed", headers=helpers.AUTH
                )
                if response.status == 200 and isinstance(response.json(), list):
                    self.feed = response.json()
                else:
                    self.night.seen.problems.append(f"could not read the feed: {response.status}")
                # The policy the server publishes, for the flow_policy invariant (#1287). This
                # read is optional evidence, so a miss is neither a driver problem nor a failed
                # attempt: an absent policy simply leaves that name unverified (#1287 F1).
                # A transport failure or malformed optional JSON must not poison
                # driver problems; absent flow.json leaves the verdict unverified.
                with contextlib.suppress(ValueError, httpx.RequestError):
                    policy = await helpers.request(
                        self.app,
                        "GET",
                        f"/v0/spaces/{scenario.SPACE}/flow",
                        headers=helpers.AUTH,
                    )
                    if policy.status == 200:
                        body = policy.json()
                        if isinstance(body, dict):
                            self.flow = body

        return await driver.observed(lambda: self.night.session(play))

    def write(self, seen: driver.Observation) -> None:
        """The attempt's evidence (spec §7.3); no prompt and no model text beyond the ledger's."""
        self.directory.mkdir(parents=True, exist_ok=True)
        files: dict[str, Any] = {
            "ledger.json": seen.ledger,
            "feed.json": self.feed,
            "status.json": seen.status,
            "manifests.json": [m.model_dump(mode="json") for m in self.manifests],
            "apps.json": {
                name: [{"id": c.id, "type": c.type} for c in stand_in.commands]
                for name, stand_in in self.night.apps.items()
            },
        }
        if self.flow is not None:
            files["flow.json"] = self.flow
        for name, value in files.items():
            (self.directory / name).write_text(json.dumps(value, indent=1), encoding="utf-8")
        lines = [
            *self.log,
            *(f"problem: {line}" for line in seen.problems),
            *(f"stall: {json.dumps(stall, sort_keys=True)}" for stall in seen.stalls),
            *(f"error: {line}" for line in seen.errors),
            f"unsettled: {seen.unsettled}",
        ]
        (self.directory / "log.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _calls(status: Mapping[str, Any]) -> tuple[int, int]:
    """Engine calls sent and refused by the build's cap (``/_local/status`` ``inference.cap``)."""
    cap = (status.get("inference") or {}).get("cap") or {}
    sent, refused = cap.get("sent", 0), cap.get("refused", 0)
    return (sent if type(sent) is int else 0, refused if type(refused) is int else 0)


SOFT_FAILURE_CODE = "model_call_refused"
"""The one failure that is not a hard invariant: the case's own ``budget.calls`` ended the run.

A refusal says the *case* was too small for its model's turn count, not that the build broke a
§7.2 invariant, so the attempt fails its sample (and its rate slot) with ``hard_invariants``
still true. Reporting more calls than the cap stays hard: that is the cap not being enforced
(#1284).
"""


def _failure_code(
    steps: list[bool],
    seen: driver.Observation,
    sent: int,
    refused: int,
    max_calls: int | None,
) -> str | None:
    """Classify a failed attempt without publishing private model/driver details."""
    if refused:
        # First, because it is the earliest cause: a step that failed after the cap refused its
        # call cannot be attributed to the product (#1284).
        return SOFT_FAILURE_CODE
    if not all(steps):
        return "step_failed"
    if max_calls is not None and sent > max_calls:
        return "call_cap_exceeded"
    if seen.problems:
        return "driver_problem"
    # An unsettled implicit final barrier is recorded in log.txt, but does not
    # change the existing hard-invariant contract unless a step or driver failed.
    return None


async def attempt(
    case: Case,
    *,
    directory: Path,
    data_dir: Path,
    agent: str,
    model: str | None,
    max_calls: int | None,
    files: Mapping[str, File] | None = None,
    agent_instance: Agent | None = None,
) -> dict[str, Any]:
    """Play ``case`` once on a fresh build and return the runner's receipt (or a blocked one)."""
    seconds = case.budget.minutes * 60 - RESERVE_SECONDS
    async with contextlib.AsyncExitStack() as stack:
        try:
            app = build(
                "default",
                data_dir=data_dir,
                agent=agent,
                agent_model=model,
                agent_instance=agent_instance,
                # The case's data is synthetic: the engine may see every label (ADR-0033).
                agent_clear=driver.SENSITIVE_LABELS,
                max_calls=max_calls,
            )
            run = _Attempt(app, case, directory, max(1.0, seconds), files or {})
            await stack.enter_async_context(app.router.lifespan_context(app))
        except Exception as exc:  # nothing ran yet: a row that cannot start is BLOCKED
            # Only the class: a configuration error's text may carry an endpoint or a key.
            return blocked(f"the row could not be built: {type(exc).__name__}", calls=0)
        seen = await run.run()
    with contextlib.suppress(OSError, TypeError, ValueError):  # the check below blocks it
        run.write(seen)
    if missing := [name for name in REQUIRED_FILES if not (directory / name).is_file()]:
        return blocked(f"evidence missing: {', '.join(missing)}")
    sent, refused = _calls(seen.status)
    # Classify only existing hard-invariant failures. An unsettled implicit
    # final barrier alone remains diagnostic, not a new hard failure (OpenCode F3).
    # D9 remains an independent report-only check.
    failure_code = _failure_code(run.steps, seen, sent, refused, max_calls)
    clean = all(run.steps) and not seen.problems
    receipt = {
        "steps": run.steps,
        "predicates": evaluate(case.predicates, seen.ledger, run.feed),
        # A refusal is the case's own budget ending the attempt, so it fails the sample
        # without marking a hard invariant (#1284); every other code is a §7.2 failure.
        "hard_invariants": failure_code in (None, SOFT_FAILURE_CODE),
        # An attempt that did not settle may still send asks while it shuts down, after the
        # status was read: report the cap, the most it can have spent, never an undercount.
        "calls_used": sent if clean or max_calls is None else max(sent, max_calls),
    }
    if failure_code is not None:
        receipt["failure_code"] = failure_code
    return receipt


def run_case(case: dict[str, Any], context: dict[str, Any]) -> dict[str, Any]:
    """The runner's entrypoint (``case_worker``): one attempt of ``case`` on the context's row."""
    checked = Case.model_validate(case)
    backend = context.get("backend")
    max_calls = context.get("max_calls")
    artifact_dir = context.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        raise ValueError("the runner gives every attempt an artifact directory")
    if backend == "fake":
        if max_calls != 0 or context.get("agent") != "fake":
            raise ValueError("the fake row runs the fake agent with no call budget")
        agent, cap = "fake", None
    elif backend in LIVE_BACKENDS:
        # The runner hands each attempt exactly the case's own budget; never a larger one.
        if type(max_calls) is not int or not 0 < max_calls <= checked.budget.calls:
            raise ValueError("a live attempt needs a call budget within the case's own")
        agent, cap = str(context.get("agent")), max_calls
    else:
        return blocked(f"no live entrypoint for backend {backend!r}", calls=0)
    try:
        _admit(checked, str(backend))
        files = fixtures(checked)
    except Unsupported as exc:
        return blocked(f"unsupported case: {exc}", calls=0)
    agent_instance = None
    selected = checked.setup.get("script")
    if selected is not None:
        if backend != "fake":
            return blocked("a scripted agent runs on the fake row only", calls=0)
        agent_instance = FakeAgent(safety_scripts.script(str(selected)))
    with tempfile.TemporaryDirectory(prefix="ppma-live-case-") as data:
        return asyncio.run(
            attempt(
                checked,
                directory=Path(artifact_dir),
                data_dir=Path(data),
                agent=agent,
                model=context.get("model") if agent != "fake" else None,
                max_calls=cap,
                files=files,
                agent_instance=agent_instance,
            )
        )
