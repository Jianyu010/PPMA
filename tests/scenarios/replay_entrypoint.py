"""Run a zero-network record/replay case on the fake row (#2044).

The nightly replay anchor reuses ``tests/api/test_replay_scenario_158.py``'s proof as a
checked-in scenario case: one API take over fresh SQLite records every ask a small domain
flow needs, then a second build replays the cassette with every live-engine constructor
trapped — constructing a real provider or launching a CLI fails the attempt, so a replay
that silently reached the network cannot pass. A pinned clock and ULID source give both
runs the same ingress, and the replayed domain ledger and surface must match the recorded
ones exactly (model provenance aside, which cassette replay marks).

Both runs are in-process builds on the fake row (D7): the record side asks the scripted
fake agent (real asks, recorded to the cassette), the replay side answers from the cassette
with zero live asks. Only ``event`` steps are admitted: each event is posted to both takes,
with manifests registered for every app a case names. The evidence files (spec §7.3) are
read off the *replayed* build, plus a ``replay`` status block naming the recorded ask count,
the replay's live asks (always 0) and its cassette hits; a case that cannot run faithfully
on this row is refused before anything is built, never half run.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import re
import tempfile
import time
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from typing import Any, cast

import ppma.bootstrap as bootstrap
import ppma.bootstrap.wiring as wiring
from ppma.bootstrap import build
from ppma_contracts.ids import ULID_PATTERN
from ppma_contracts.ingest import MessageBatch
from tests.api import helpers
from tests.api import system_helpers as v0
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
from tests.scenarios.runtime_entrypoint import RESERVE_SECONDS, Unsupported, _Attempt
from tests.scenarios.schema import Case
from tests.soak import driver

AT = datetime(2026, 10, 20, 12, 0, tzinfo=UTC)
"""The pinned clock both takes share, exactly as ``test_replay_scenario_158.py`` pins it."""
SPACE = v0.SPACE
SETUP_KEYS = frozenset({"profile"})
POLICY = "s2"
"""Record on the fake agent; replay the cassette behind a provider-shaped config (trapped)."""
REPLAY_AGENT = "openai"
"""The replayed build asks for a live provider by name; the traps make that construction fatal."""
TRAPPED_CONSTRUCTORS = (
    "FakeAgent",
    "OpenAIAgent",
    "ClaudeCodeAgent",
    "CliAgent",
    "check_agent_sandbox",
)
_ULID_ATTR: str = "new_ulid"
"""``bootstrap`` re-imports the ULID source without an explicit export (PEP 484), so the
pin goes through a named attribute: mypy sees no ``bootstrap.new_ulid`` and ruff bans a
constant ``getattr`` (B009)."""


def _ids() -> Any:
    serial = itertools.count(100)
    return lambda: f"01K{next(serial):023d}"


def _canonical(value: Any) -> Any:
    """Replayed model provenance is intentionally marked; everything else must match."""
    if isinstance(value, dict):
        return {key: _canonical(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_canonical(item) for item in value]
    if isinstance(value, str):
        return value.replace("record:fake", "cassette:fake").replace("replay:fake", "cassette:fake")
    return value


def _no_engine(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("replay constructed a live provider or launched a CLI")


def _admit(case: Case) -> list[dict[str, Any]]:
    """Refuse, before any build, what this entrypoint would not run faithfully."""
    if case.fixtures:
        raise Unsupported("fixtures/imports are not part of the replay row")
    if set(case.setup) - SETUP_KEYS:
        raise Unsupported(f"setup keys {sorted(set(case.setup) - SETUP_KEYS)}")
    if case.setup.get("profile", "fresh") != "fresh":
        raise Unsupported("only a fresh profile")
    events: list[dict[str, Any]] = []
    for step in case.steps:
        kind, value = next(iter(step.items()))
        if kind != "event":
            raise Unsupported(f"step {kind}: the replay row admits event steps only")
        if not isinstance(value, dict) or set(value) - {
            "app",
            "type",
            "payload",
            "id",
            "occurred_at",
        }:
            raise Unsupported("event keys")
        if "occurred_at" in value:
            # The replay row pins one clock for both takes; a per-event timestamp would be
            # silently dropped, so the case is refused rather than run unfaithfully.
            raise Unsupported("the replay row pins its own clock: no occurred_at")
        if "payload" in value and not isinstance(value["payload"], dict):
            raise Unsupported("event payload must be a mapping")
        if not isinstance(value.get("type"), str) or not value["type"].strip():
            raise Unsupported("event type must be a nonempty string")
        app = value.get("app", "notes")
        if not isinstance(app, str) or not app.strip():
            raise Unsupported("event app must be a nonempty string")
        pinned = value.get("id")
        if pinned is not None and (
            not isinstance(pinned, str) or re.fullmatch(ULID_PATTERN, pinned) is None
        ):
            raise Unsupported("event id must be a ULID")
        events.append(value)
    if not events:
        raise Unsupported("at least one event")
    for predicate in case.predicates:
        kind, spec = next(iter(predicate.items()))
        if kind == "ledger":
            if not isinstance(spec, dict) or set(spec) - LEDGER_FIELDS:
                raise Unsupported("predicate ledger")
        elif kind == "feed":
            if not isinstance(spec, dict) or set(spec) - FEED_FIELDS:
                raise Unsupported("predicate feed")
        elif kind == "status":
            if (
                not isinstance(spec, dict)
                or set(spec) != {"path", "value"}
                or not isinstance(spec["path"], str)
                or not spec["path"]
            ):
                raise Unsupported("predicate status")
        else:
            raise Unsupported(f"predicate {kind}")
    return events


async def _decisions_after(app: Any, previous: int) -> dict[str, Any] | None:
    decisions = await v0.records(app, "decisions/")
    return decisions if len(decisions) > previous else None


class _Run:
    """One take (record or replay) of the case's events over a fresh data directory."""

    def __init__(self, root: Path, events: list[dict[str, Any]]) -> None:
        self.root = root
        self.events = events
        self.posted = 0
        """Events accepted by this take: a step counts only when both takes accepted it."""
        self.problems: list[str] = []
        self.ledger: list[dict[str, Any]] = []
        """The domain ledger messages, for the record/replay canonical comparison."""
        self.tap: list[dict[str, Any]] = []
        """The tap-shaped evidence the predicates read, as every other entrypoint writes."""
        self.surface: dict[str, Any] = {}
        self.feed: list[dict[str, Any]] = []
        self.status: dict[str, Any] = {}
        self.tally: dict[str, Any] = {}

    def _message(self, event: dict[str, Any]) -> Any:
        message = v0.event(
            str(event["type"]),
            app=str(event.get("app", "notes")),
            payload=event.get("payload") if isinstance(event.get("payload"), dict) else {},
            occurred_at=AT,
        )
        pinned = event.get("id")
        return message.model_copy(update={"id": pinned}) if isinstance(pinned, str) else message

    async def exercise(self, app: Any) -> None:
        apps = sorted({str(event.get("app", "notes")) for event in self.events})
        for name in apps:
            await v0.register(app, v0.manifest(name))
        assert await app.state.runtime.settle(10.0), "registration work did not settle"
        decisions = await v0.records(app, "decisions/")
        for event in self.events:
            before = len(decisions)
            message = self._message(event)
            posted = await helpers.request(
                app,
                "POST",
                f"/v0/spaces/{SPACE}/messages",
                headers={**helpers.AUTH, **helpers.JSON_HEADERS},
                body=helpers.json_body(MessageBatch(messages=[message])),
            )
            assert posted.status == 202, f"the event post answered {posted.status}"
            decisions = await v0.wait_for(partial(_decisions_after, app, before))
            assert len(decisions) > before, "the accepted event was not decided"
            assert await app.state.runtime.settle(10.0), "event work did not settle"
            self.posted += 1  # counted only once acceptance and a decision are proven
        assert await app.state.runtime.settle(10.0), "final work did not settle"
        self.ledger = [entry.model_dump(mode="json") for entry in await v0.ledger_messages(app)]
        self.surface = await v0.records(app, "surface/entries/")
        tap = await helpers.request(
            app,
            "GET",
            f"/_local/ledger?space={SPACE}&after=0&limit=10000",
            headers=helpers.AUTH,
        )
        if tap.status == 200:
            body = json.loads(tap.body)
            entries = body.get("entries") if isinstance(body, dict) else None
            if isinstance(entries, list):
                self.tap = cast(list[dict[str, Any]], entries)
        if not self.tap:
            self.problems.append("the tap evidence is empty")

    async def take(self, cassette: Path, *, replay: bool) -> None:
        app = build(
            "default",
            data_dir=self.root,
            agent=REPLAY_AGENT if replay else "fake",
            inference="replay" if replay else "record",
            cassette=cassette,
            replay_policy=POLICY,
            replay_engine_version=None,
        )
        async with app.router.lifespan_context(app):
            await self.exercise(app)
            feed = await helpers.request(app, "GET", "/_local/feed", headers=helpers.AUTH)
            if feed.status == 200:
                body = json.loads(feed.body)
                if isinstance(body, list):
                    self.feed = cast(list[dict[str, Any]], body)
            else:
                self.problems.append(f"the feed route answered {feed.status}")
            status = await helpers.request(
                app, "GET", f"/_local/status?space={SPACE}", headers=helpers.AUTH
            )
            if status.status == 200:
                body = json.loads(status.body)
                if isinstance(body, dict):
                    self.status = cast(dict[str, Any], body)
            else:
                self.problems.append(f"the status route answered {status.status}")
            self.tally = app.state.local.inference.__self__.snapshot()


def _write_evidence(
    directory: Path,
    run: _Run,
    replay_block: dict[str, Any],
    problems: list[str],
    error_lines: list[str],
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    status = dict(run.status)
    status["replay"] = replay_block
    files: dict[str, Any] = {
        "ledger.json": run.tap,
        "feed.json": run.feed,
        "status.json": status,
    }
    for name, value in files.items():
        (directory / name).write_text(json.dumps(value, indent=1), encoding="utf-8")
    # Spec §7.3: the log ends with the driver tail (``unsettled: <n>``), never only problems,
    # so no_errors and settles stay verifiable like every other entrypoint's attempts.
    lines = [
        *(f"error: {line}" for line in error_lines),
        *(f"problem: {line}" for line in problems),
        "unsettled: 0",  # every settle above asserts; reaching here means nothing is owed
    ]
    (directory / "log.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _predicates(case: Case, directory: Path) -> list[bool]:
    ledger = json.loads((directory / "ledger.json").read_text(encoding="utf-8"))
    feed = json.loads((directory / "feed.json").read_text(encoding="utf-8"))
    status = json.loads((directory / "status.json").read_text(encoding="utf-8"))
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
    """The runner's entrypoint: one record/replay attempt on the offline row."""
    checked = Case.model_validate(case)
    if context.get("backend") != "fake" or context.get("agent") != "fake":
        return blocked("the replay entrypoint runs the fake row alone", calls=0)
    if context.get("max_calls") != 0:
        return blocked("the offline row spends no calls", calls=0)
    artifact_dir = context.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        raise ValueError("the runner gives every attempt an artifact directory")
    try:
        events = _admit(checked)
    except Unsupported as exc:
        return blocked(f"unsupported case: {exc}", calls=0)
    directory = Path(artifact_dir)
    deadline = time.monotonic() + max(30.0, checked.budget.minutes * 60 - RESERVE_SECONDS)
    steps = [False] * len(events)
    problems: list[str] = []
    replay_block: dict[str, Any] = {}
    replay = _Run(Path(), events)
    try:
        with (
            tempfile.TemporaryDirectory(prefix="ppma-replay-case-") as tmp,
            driver.capture_errors() as errors,
        ):
            root = Path(tmp)
            cassette = root / "take.json"
            record = _Run(root / "record", events)
            replay = _Run(root / "replay", events)

            fixed_wire = bootstrap._wire
            fixed_utcnow = bootstrap._utcnow
            fixed_ulid = getattr(bootstrap, _ULID_ATTR)
            saved_constructors = {name: getattr(wiring, name) for name in TRAPPED_CONSTRUCTORS}

            def wired(*args: Any, **kwargs: Any) -> Any:
                kwargs.setdefault("clock", lambda: AT)
                return fixed_wire(*args, **kwargs)

            take_error: str | None = None
            try:
                bootstrap._wire = wired
                bootstrap._utcnow = lambda: AT
                setattr(bootstrap, _ULID_ATTR, _ids())
                try:
                    asyncio.run(
                        asyncio.wait_for(
                            record.take(cassette, replay=False),
                            timeout=deadline - time.monotonic(),
                        )
                    )
                except Exception as exc:
                    take_error = f"record take failed: {type(exc).__name__}"
                if take_error is None:
                    recorded_asks = record.tally.get("live", {}).get("asks", 0)
                    if not cassette.is_file():
                        problems.append("the recording wrote no cassette")
                    if recorded_asks <= 0:
                        problems.append("the recording made no real ask")

                    for name in TRAPPED_CONSTRUCTORS:
                        setattr(wiring, name, _no_engine)
                    setattr(bootstrap, _ULID_ATTR, _ids())
                    try:
                        asyncio.run(
                            asyncio.wait_for(
                                replay.take(cassette, replay=True),
                                timeout=deadline - time.monotonic(),
                            )
                        )
                    except Exception as exc:
                        take_error = f"replay take failed: {type(exc).__name__}"
            finally:
                bootstrap._wire = fixed_wire
                bootstrap._utcnow = fixed_utcnow
                setattr(bootstrap, _ULID_ATTR, fixed_ulid)
                for name, original in saved_constructors.items():
                    setattr(wiring, name, original)

            if take_error is not None:
                # A failure inside a take is a failing case (spec §7.2), never BLOCKED:
                # the traps raise AssertionError exactly when a live engine is built, and a
                # refused event or an undecided trigger is product breakage, not an
                # unavailable runner.
                problems.append(take_error)
                for index in range(len(events)):
                    steps[index] = record.posted > index and replay.posted > index
                replay_block = {
                    "same_domain": False,
                    "recorded_asks": record.tally.get("live", {}).get("asks", 0),
                    "live_asks": replay.tally.get("live", {}).get("asks", -1),
                    "hits_asks": replay.tally.get("hits", {}).get("asks", 0),
                }
                problems.extend(record.problems)
                problems.extend(replay.problems)
                _write_evidence(directory, replay, replay_block, problems, errors.lines)
                return {
                    "steps": steps,
                    "predicates": _predicates(checked, directory),
                    "hard_invariants": False,
                    "calls_used": 0,
                    "failure_code": "step_failed",
                }
            same_domain = _canonical(record.ledger) == _canonical(replay.ledger) and _canonical(
                record.surface
            ) == _canonical(replay.surface)
            live_asks = replay.tally.get("live", {}).get("asks", 0)
            hits = replay.tally.get("hits", {}).get("asks", 0)
            if not same_domain:
                problems.append("the replayed domain ledger and surface differ from the recording")
            if live_asks != 0:
                problems.append(f"the replay used {live_asks} live asks")
            if hits <= 0:
                problems.append("the replay made no cassette hit")
            problems.extend(record.problems)
            problems.extend(replay.problems)
            for index in range(len(events)):
                steps[index] = record.posted > index and replay.posted > index
            replay_block = {
                "same_domain": same_domain,
                "recorded_asks": recorded_asks,
                "live_asks": live_asks,
                "hits_asks": hits,
            }
    except Exception as exc:
        return {
            "blocked": f"the record/replay attempt failed: {type(exc).__name__}",
            "calls_used": 0,
        }
    _write_evidence(directory, replay, replay_block, problems, errors.lines)
    missing = [name for name in REQUIRED_FILES if not (directory / name).is_file()]
    if missing:
        return {"blocked": f"evidence missing: {', '.join(missing)}", "calls_used": 0}
    receipt = {
        "steps": steps,
        "predicates": _predicates(checked, directory),
        "hard_invariants": all(steps) and not problems,
        "calls_used": 0,
    }
    if not receipt["hard_invariants"]:
        receipt["failure_code"] = "step_failed" if not all(steps) else "driver_problem"
    return receipt
