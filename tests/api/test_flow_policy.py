"""Core rule 13 (ADR-0033): a command never carries a label its target is not cleared for.

Through the real API on the default path, with a scripted Commander that always acts: a health
fact from the diet app may go back to the diet app, but a calendar command bound to it is held
until the owner clears health for the calendar; an undecided pair is listed as pending, a denied
one is not; a ``general`` event needs no clearance; the owner's label wins over the manifest; a
mission's report shapes entries with the sources its dispatch carried.

Every notice here is bound to a ``health`` entry, so its copy says what was observed and suggests
a doctor: rule 21 would withhold anything else before rule 13 is read.
"""

import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.core.commander.plan_timers import PLAN_STEP
from ppma.core.records import INBOX_APP, OWNER_SPACE
from ppma.core.triggers import BACKGROUND, TimerTrigger
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.envelope import Message
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ToolDecl
from ppma_contracts.standard import UI_NOTIFY
from tests.api import helpers
from tests.api import system_helpers as v0

MEAL = "diet.meal_logged"
BOOK = "calendar.add_block"

HEALTH_COPY = "If any of this worries you, talk to a doctor."
"""Rule 21 copy: what the notices below say, since the meal entry is health content."""


def _manifest(app: str, emits: str, sensitivity: str | None) -> AppManifest:
    return AppManifest(
        app=app,
        version="1.0.0",
        display_name=app.title(),
        emits=(
            EventTypeDecl(
                type=emits, description="An event.", payload_schema={}, sensitivity=sensitivity
            ),
        ),
        tools=(
            ToolDecl(
                name=f"{app}.add_block",
                description="Add a block.",
                input_schema={"type": "object"},
                effect="create",
                reversible=True,
            ),
        ),
    )


def _hinted_calendar() -> AppManifest:
    """A calendar whose block says which argument carries a title, a time and a value."""
    return AppManifest(
        app="calendar",
        version="1.0.0",
        display_name="Calendar",
        emits=(
            EventTypeDecl(
                type="calendar.block_added",
                description="An event.",
                payload_schema={},
                sensitivity="general",
            ),
        ),
        tools=(
            ToolDecl(
                name=BOOK,
                description="Add a block.",
                input_schema={
                    "type": "object",
                    "properties": {
                        "title": {"type": "string", "x-ppma-carries": "title"},
                        "start": {"type": "string", "x-ppma-carries": "time"},
                        "notes": {"type": "string", "x-ppma-carries": "value"},
                    },
                },
                effect="create",
                reversible=True,
            ),
        ),
    )


def _book_with_notes(request: AskRequest) -> dict[str, Any]:
    """Book a run bound to the meal, with the meal's own numbers in the notes argument."""
    meals = [e["id"] for e in v0.surface_entries(request) if "kcal" in str(e["text"])]
    if not meals:
        return v0.SILENT_DECIDE
    book = {
        "target": "calendar",
        "type": BOOK,
        "args": {"title": "Run", "start": "18:00", "notes": "dinner was 1400 kcal"},
        "about": meals[-1:],
        "confidence": 0.9,
        "reason": "burn it off",
        "expires_at": None,
    }
    return v0.decide([book])


def _book_and_tell(request: AskRequest) -> dict[str, Any]:
    """Book a run in the calendar and tell the diet app, both bound to the meal entry."""
    meals = [e["id"] for e in v0.surface_entries(request) if "kcal" in str(e["text"])]
    if not meals:
        return v0.SILENT_DECIDE
    book = {
        "target": "calendar",
        "type": BOOK,
        "args": {"title": "Run: dinner was 1400 kcal"},
        "about": meals[-1:],
        "confidence": 0.9,
        "reason": "burn it off",
        "expires_at": None,
    }
    return v0.decide([book, v0.notify(meals[-1:], target="diet", body=f"On record. {HEALTH_COPY}")])


def _agent() -> FakeAgent:
    return FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Dinner 1400 kcal, over target")),
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0, confidence=0.9)),
            "command.decide": _book_and_tell,
        },
        clock=v0.utcnow,
    )


async def _setup(
    app: Any, *, meal_label: str | None = "health", calendar: AppManifest | None = None
) -> None:
    await v0.register(app, _manifest("diet", MEAL, meal_label))
    await v0.register(app, calendar or _manifest("calendar", "calendar.block_added", "general"))


async def _meal(app: Any, space: str = v0.SPACE) -> Message:
    message = v0.event(MEAL, app="diet", payload={"kcal": 1400}, space=space)
    await v0.post(app, message, space=space)
    return message


async def _owner(app: Any, method: str, path: str, body: Any = None) -> Any:
    response = await helpers.request(
        app,
        method,
        f"/v0/spaces/{v0.SPACE}/flow{path}",
        headers={**v0.AUTH, **v0.JSON},
        body=json.dumps(body).encode() if body is not None else b"",
    )
    assert response.status == 200, response.body
    return json.loads(response.body)


async def _status(app: Any) -> Any:
    response = await helpers.request(
        app, "GET", f"/_local/status?space={v0.SPACE}", headers=v0.AUTH
    )
    assert response.status == 200, response.body
    return json.loads(response.body)


async def _commands(app: Any, space: str = v0.SPACE) -> list[Message]:
    return [m for m in await v0.ledger_messages(app, space) if m.kind.value == "command"]


async def _wait_commands(app: Any, count: int, space: str = v0.SPACE) -> list[Message]:
    async def enough() -> list[Message] | None:
        found = await _commands(app, space)
        return found if len(found) >= count else None

    found = await v0.wait_for(enough)
    assert isinstance(found, list)
    return found


async def _unmet(app: Any, decision_id: str, space: str = v0.SPACE) -> list[str]:
    explanation = await v0.explain(app, decision_id, space)
    return [item.note or "" for item in explanation.basis if item.kind == "unmet"]


@pytest.mark.anyio
async def test_a_health_fact_is_held_from_the_calendar_until_the_owner_clears_it(
    tmp_path: Path,
) -> None:
    async with v0.v0_backend(tmp_path, _agent()) as app:
        await _setup(app)
        await _meal(app)
        notice = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY, app_id="diet"))[-1]

        assert notice.target == "diet", "its own information may go back to the diet app"
        assert [(m.target, m.type) for m in await _commands(app)] == [("diet", UI_NOTIFY)]
        assert notice.decision_id is not None
        (note,) = await _unmet(app, notice.decision_id)
        assert note == (
            "withheld by flow policy (core rule 13): health from diet is not cleared for "
            "calendar: the owner has not decided (pending)"
        )
        policy = await _owner(app, "GET", "")
        (pending,) = policy["pending"]
        assert (pending["label"], pending["target"], pending["held"]) == ("health", "calendar", 1)
        assert pending["example"] == BOOK
        explanation = await v0.explain(app, notice.decision_id)
        holds = [(b.ref, b.note) for b in explanation.basis if b.kind == "flow_hold"]
        assert holds == [("health/calendar", "ask")]
        status = await _status(app)
        assert status["flow"]["holds"] == {
            "total": 1,
            "ask": 1,
            "deny": 0,
            "limited": 0,
            "pairs": [{"label": "health", "target": "calendar", "ask": 1, "deny": 0, "limited": 0}],
        }
        assert status["flow"]["refused"] == {"total": 0, "tasks": {}, "recent": []}

        cleared = await _owner(app, "PUT", "/clearances/health/calendar", {"level": "full"})
        assert (cleared["label"], cleared["level"]) == ("health", "full")
        policy = await _owner(app, "GET", "")
        assert policy["pending"] == []
        assert [(c["label"], c["target"], c["level"]) for c in policy["clearances"]] == [
            ("health", "calendar", "full")
        ]

        # The clearance wakes the Commander (#437): the held booking issues with no new event.
        commands = await _wait_commands(app, 3)
        assert ("calendar", BOOK) in [(m.target, m.type) for m in commands]


@pytest.mark.anyio
async def test_a_limited_clearance_lets_the_command_go_with_its_values_removed(
    tmp_path: Path,
) -> None:
    """ADR-0033 decision 9 (#446): the owner allows times and generic titles only, so the held
    booking goes out without its value argument and the record names what it lost."""
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Dinner 1400 kcal, over target")),
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0, confidence=0.9)),
            "command.decide": _book_with_notes,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await _setup(app, calendar=_hinted_calendar())
        await _meal(app)
        await _settle(app)
        assert not await v0.ledger_of_type(app, BOOK), "nothing is cleared yet"

        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "limited"})

        async def booked() -> list[Message] | None:
            found = await v0.ledger_of_type(app, BOOK)
            return found or None

        (book,) = await v0.wait_for(booked)
        assert book.payload == {"title": "Run", "start": "18:00"}
        assert book.decision_id is not None
        explanation = await v0.explain(app, str(book.decision_id))
        assert ("flow_reduced", "health/calendar", "removed notes") in [
            (b.kind, b.ref, b.note) for b in explanation.basis
        ]
        assert not [b for b in explanation.basis if b.kind == "flow_hold"]
        status = await _status(app)
        assert status["flow"]["holds"]["limited"] == 0


def _book_value_only(request: AskRequest) -> dict[str, Any]:
    """Book a run carrying only the meal's numbers: nothing a ``limited`` clearance can keep."""
    meals = [e["id"] for e in v0.surface_entries(request) if "kcal" in str(e["text"])]
    if not meals:
        return v0.SILENT_DECIDE
    book = {
        "target": "calendar",
        "type": BOOK,
        "args": {"notes": "dinner was 1400 kcal"},
        "about": meals[-1:],
        "confidence": 0.9,
        "reason": "burn it off",
        "expires_at": None,
    }
    return v0.decide([book])


@pytest.mark.anyio
async def test_raising_a_limited_pair_to_full_wakes_the_work_it_held(tmp_path: Path) -> None:
    """#446 F2, F4: a command ``limited`` cannot reduce (nothing kept, so no empty tool call) is
    held whole without a pending record; ``full`` wakes the Commander as `deny` → `full` does,
    and answering the same level again wakes nothing."""
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Dinner 1400 kcal, over target")),
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0, confidence=0.9)),
            "command.decide": _book_value_only,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await _setup(app, calendar=_hinted_calendar())
        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "limited"})
        await _meal(app)
        await _settle(app)
        assert not await v0.ledger_of_type(app, BOOK)
        assert (await _status(app))["flow"]["holds"]["limited"] == 1
        before = len(_decides(agent))

        # The same answer again: nothing new may issue, so nothing wakes.
        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "limited"})
        await _settle(app)
        assert len(_decides(agent)) == before
        assert await v0.records(app, "surface/wake/") == {}

        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "full"})

        async def booked() -> list[Message] | None:
            return await v0.ledger_of_type(app, BOOK) or None

        (book,) = await v0.wait_for(booked)
        assert book.payload == {"notes": "dinner was 1400 kcal"}, "cleared whole, nothing removed"
        woke = v0.block(_decides(agent)[before], "WOKE_BY")
        assert woke["kinds"] == ["flow_cleared"]
        assert woke["text"].startswith(
            "the owner cleared health for calendar (was times and titles only)"
        )


def _decides(agent: FakeAgent) -> list[AskRequest]:
    return v0.requests_for(agent, "command.decide")


async def _settle(app: Any) -> None:
    assert await app.state.runtime.settle(10.0)


@pytest.mark.anyio
async def test_clearing_a_held_pair_wakes_the_commander_with_the_pair(tmp_path: Path) -> None:
    agent = _agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await _setup(app)
        await _meal(app)
        await v0.stream_until(app, lambda m: m.type == UI_NOTIFY, app_id="diet")
        await _settle(app)
        before = len(_decides(agent))

        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "full"})
        book = await v0.stream_until(app, lambda m: m.type == BOOK, app_id="calendar")
        assert book[-1].target == "calendar"

        woke = v0.block(_decides(agent)[before], "WOKE_BY")
        assert woke["kinds"] == ["flow_cleared"]
        assert woke["refs"] == ["flow:health/calendar"]
        assert woke["text"].startswith("the owner cleared health for calendar (was undecided)")
        assert f"1 command(s) were held for it, e.g. {BOOK}" in woke["text"]
        await _settle(app)
        assert await v0.records(app, "surface/wake/") == {}


@pytest.mark.anyio
async def test_clearing_a_denied_pair_wakes_the_commander(tmp_path: Path) -> None:
    agent = _agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await _setup(app)
        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "deny"})
        await _meal(app)
        await v0.stream_until(app, lambda m: m.type == UI_NOTIFY, app_id="diet")
        await _settle(app)

        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "full"})
        await v0.stream_until(app, lambda m: m.type == BOOK, app_id="calendar")
        woke = v0.block(_decides(agent)[-1], "WOKE_BY")
        assert "(was denied)" in woke["text"]


@pytest.mark.anyio
@pytest.mark.parametrize("level", ["deny", "ask"])
async def test_deny_or_ask_on_a_held_pair_does_not_wake(tmp_path: Path, level: str) -> None:
    agent = _agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await _setup(app)
        await _meal(app)
        await v0.stream_until(app, lambda m: m.type == UI_NOTIFY, app_id="diet")
        await _settle(app)
        before = len(_decides(agent))

        await _owner(app, "PUT", "/clearances/health/calendar", {"level": level})
        await _settle(app)
        assert len(_decides(agent)) == before
        assert await v0.records(app, "surface/wake/") == {}


@pytest.mark.anyio
async def test_clearing_a_pair_nothing_was_held_for_does_not_wake(tmp_path: Path) -> None:
    agent = _agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await _setup(app)
        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "full"})
        await _settle(app)
        assert _decides(agent) == []
        # Already full: clearing again wakes nothing either.
        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "full"})
        await _settle(app)
        assert _decides(agent) == []


@pytest.mark.anyio
async def test_a_denied_pair_is_held_and_not_pending(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent()) as app:
        await _setup(app)
        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "deny"})
        await _meal(app)
        notice = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY, app_id="diet"))[-1]

        assert [m.type for m in await _commands(app)] == [UI_NOTIFY]
        assert notice.decision_id is not None
        (note,) = await _unmet(app, notice.decision_id)
        assert note.endswith("health from diet is not cleared for calendar: the owner denied it")
        assert (await _owner(app, "GET", ""))["pending"] == []


@pytest.mark.anyio
async def test_general_information_needs_no_clearance(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent()) as app:
        await _setup(app, meal_label="general")
        await _meal(app)
        commands = await _wait_commands(app, 2)
        assert {(m.target, m.type) for m in commands} == {("calendar", BOOK), ("diet", UI_NOTIFY)}


@pytest.mark.anyio
async def test_an_unlabelled_event_counts_as_every_sensitive_label(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent()) as app:
        await _setup(app, meal_label=None)
        await _meal(app)
        notice = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY, app_id="diet"))[-1]

        assert notice.decision_id is not None
        (note,) = await _unmet(app, notice.decision_id)
        for label in ("financial", "health", "personal"):
            assert f"{label} from diet is not cleared for calendar" in note
        pending = (await _owner(app, "GET", ""))["pending"]
        assert sorted(p["label"] for p in pending) == ["financial", "health", "personal"]


HEART = "watch.heart_logged"


def _tell_everyone(request: AskRequest) -> dict[str, Any]:
    """On the meal's wake: tell the diet app (the event's app) and the calendar about every entry
    on the surface, the watch's heart reading included."""
    texts = {str(e["text"]): str(e["id"]) for e in v0.surface_entries(request)}
    if not any("kcal" in text for text in texts):
        return v0.SILENT_DECIDE
    ids = sorted(texts.values())
    return v0.decide(
        [
            v0.notify(ids, target="diet", body=f"On record. {HEALTH_COPY}"),
            v0.notify(ids, target="calendar", body=f"On record. {HEALTH_COPY}"),
        ]
    )


@pytest.mark.anyio
async def test_telling_the_user_through_the_events_own_app_needs_no_clearance(
    tmp_path: Path,
) -> None:
    """#428, ADR-0033 amendment 1: a ``ui.*`` command to the app the waking event came in is the
    user being told where they are; rule 13 is not applied. To any other app it still is."""
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract_title,
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0, confidence=0.9)),
            "command.decide": _tell_everyone,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await _setup(app)
        await v0.register(app, _manifest("watch", HEART, "health"))
        await v0.post(app, v0.event(HEART, app="watch", payload={"title": "Heart rate 150"}))
        await v0.wait_for(lambda: v0.records(app, "surface/entries/"))
        await v0.post(app, v0.event(MEAL, app="diet", payload={"title": "Dinner 1400 kcal"}))
        notice = (await v0.stream_until(app, lambda m: m.type == UI_NOTIFY, app_id="diet"))[-1]

        assert [(m.target, m.type) for m in await _commands(app)] == [("diet", UI_NOTIFY)]
        assert notice.decision_id is not None
        (note,) = await _unmet(app, notice.decision_id)
        assert note.startswith("withheld by flow policy (core rule 13): health from diet, watch")
        assert "not cleared for calendar" in note


def _tell_inbox_and_calendar(request: AskRequest) -> dict[str, Any]:
    meals = [e["id"] for e in v0.surface_entries(request) if "kcal" in str(e["text"])]
    if not meals:
        return v0.SILENT_DECIDE
    return v0.decide(
        [
            v0.notify(meals, target=INBOX_APP, body=f"On record. {HEALTH_COPY}"),
            v0.notify(meals, target="calendar", body=f"On record. {HEALTH_COPY}"),
        ]
    )


@pytest.mark.anyio
async def test_telling_the_user_in_the_ppma_inbox_needs_no_clearance(tmp_path: Path) -> None:
    """#609, ADR-0033 amendment 2: the PPMA app's own inbox shows the owner what PPMA holds and
    nothing leaves PPMA, so a ``ui.*`` to it in the owner's space is not checked. To any other
    app it still is; in a space the inbox does not follow, its notice is unmet before rule 13
    (#646)."""
    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Dinner 1400 kcal, over target")),
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0, confidence=0.9)),
            "command.decide": _tell_inbox_and_calendar,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await _setup(app)
        await _meal(app, OWNER_SPACE)
        # The first: the inbox's quick "shown" report wakes the Commander, which may tell again
        notice = (await _wait_commands(app, 1, OWNER_SPACE))[0]

        assert (notice.target, notice.type) == (INBOX_APP, UI_NOTIFY)
        assert notice.decision_id is not None
        (note,) = await _unmet(app, notice.decision_id, OWNER_SPACE)
        assert note.startswith("withheld by flow policy (core rule 13): health from diet")
        assert "not cleared for calendar" in note

        await _meal(app)

        # In a space the inbox does not follow, its notice is unmet before rule 13 (#646) —
        # never a flow question about an app that cannot show anything there — while the
        # calendar's notice is still held for the owner's answer.
        async def held_for_calendar() -> bool:
            pending = (await _owner(app, "GET", ""))["pending"]
            return any(p["target"] == "calendar" for p in pending)

        await v0.wait_for(held_for_calendar)
        assert await _commands(app) == [], "in another space nothing shows the inbox"

        async def inbox_elsewhere() -> bool:
            decisions = await v0.records(app, "decisions/")
            return any("reads only space `me`" in str(value) for value in decisions.values())

        assert await v0.wait_for(inbox_elsewhere)


@pytest.mark.anyio
async def test_the_owners_label_wins_over_the_manifest(tmp_path: Path) -> None:
    async with v0.v0_backend(tmp_path, _agent()) as app:
        await _setup(app, meal_label="general")
        setting = await _owner(app, "PUT", f"/labels/{MEAL}", {"sensitivity": "health"})
        assert (setting["type"], setting["sensitivity"]) == (MEAL, "health")
        await _meal(app)
        await v0.stream_until(app, lambda m: m.type == UI_NOTIFY, app_id="diet")

        assert [m.type for m in await _commands(app)] == [UI_NOTIFY]
        assert [label["type"] for label in (await _owner(app, "GET", ""))["labels"]] == [MEAL]


@pytest.mark.anyio
async def test_entries_record_the_events_that_shaped_them(tmp_path: Path) -> None:
    agent = _agent()
    async with v0.v0_backend(tmp_path, agent) as app:
        await _setup(app)
        await _meal(app)
        await v0.stream_until(app, lambda m: m.type == UI_NOTIFY, app_id="diet")
        entries = await v0.records(app, "surface/entries/")
        shaped = [entry["shaped_by"] for entry in entries.values()]
        assert shaped
        assert all(s == [{"app": "diet", "type": MEAL}] for s in shaped)
        assert agent.requests
        rendered = json.dumps([b.content for r in agent.requests for b in r.context])
        assert "shaped_by" not in rendered


@pytest.mark.anyio
async def test_a_mission_report_carries_its_dispatchs_sources(tmp_path: Path) -> None:
    def dispatch(request: AskRequest) -> dict[str, Any]:
        meals = [e["id"] for e in v0.surface_entries(request) if "kcal" in str(e["text"])]
        if not meals:
            return v0.SILENT_DECIDE
        return v0.decide(
            dispatch={
                "goal": "Look into the dinner",
                "context": "",
                "tools": [],
                "about": meals,
                "deadline": None,
            }
        )

    agent = FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Dinner 1400 kcal, over target")),
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0, confidence=0.9)),
            "command.decide": [dispatch, v0.SILENT_DECIDE],
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await _setup(app)
        await _meal(app)

        async def reported() -> bool:
            return bool(await v0.ledger_of_type(app, "ppma.mission_reported"))

        await v0.wait_for(reported)
        report = (await v0.ledger_of_type(app, "ppma.mission_reported"))[0]

        async def from_report() -> list[dict[str, Any]]:
            entries = await v0.records(app, "surface/entries/")
            return [
                entry
                for entry in entries.values()
                if any(r["event_id"] == report.id for r in entry["evidence"])
            ]

        (entry, *_) = await v0.wait_for(from_report)
        assert {"app": "diet", "type": MEAL} in entry["shaped_by"]
        assert all(source["app"] != "ppma" for source in entry["shaped_by"])


# ---------------------------------------------------------------- plans (review of #396)

BLOCK_ADDED = "calendar.block_added"


def _planner(due: datetime, args: dict[str, Any] | None = None) -> Any:
    """Install a calendar plan bound to the calendar's own (general) entry, on the meal's wake."""
    step_args = {"title": "Run"} if args is None else args

    def decide(request: AskRequest) -> dict[str, Any]:
        texts = {e["id"]: str(e["text"]) for e in v0.surface_entries(request)}
        blocks = [i for i, text in texts.items() if "block" in text]
        if not blocks or not any("kcal" in text for text in texts.values()):
            return v0.SILENT_DECIDE
        step = {
            "step_id": "s1",
            "kind": "effect",
            "at": due.isoformat(),
            "command": {"target": "calendar", "type": BOOK, "args": step_args},
        }
        plan = {"op": "install", "plan_id": "p1", "about": blocks, "ends": None, "steps": [step]}
        return v0.decide(plans=[plan])

    return decide


def _title_extract(request: AskRequest) -> dict[str, Any]:
    event = v0.block(request, "EVENT")
    kind = event.get("type") if isinstance(event, dict) else ""
    text = "Dinner 1400 kcal" if kind == MEAL else "A calendar block was added"
    return v0.extract(v0.record(text))


async def _fire(app: Any, due: datetime, space: str = v0.SPACE) -> Any:
    plan = (await v0.records(app, "surface/plans/", space))["surface/plans/p1"]
    timers = await v0.records(app, "scheduler/timers/", space)
    key = next(k for k in timers if k.startswith("scheduler/timers/plan:p1:s1:"))
    timer = await v0.state_of(app).get(space, key)
    assert timer is not None
    fired = TimerTrigger(
        space=space,
        timer_id=key.removeprefix("scheduler/timers/"),
        fired_at=datetime.now(UTC),
        payload={
            "kind": PLAN_STEP,
            "plan_id": "p1",
            "plan_version": plan["version"],
            "step_id": "s1",
            "at": due.isoformat(),
            "timer_key": key,
            "timer_version": timer.version,
        },
    )
    return await app.state.core.handle(fired, BACKGROUND)


@asynccontextmanager
async def _installed(
    tmp_path: Path,
    due: datetime,
    *,
    planner: Any = None,
    calendar: AppManifest | None = None,
) -> AsyncIterator[Any]:
    """A plan p1 installed while health may reach the calendar, on the meal's wake."""
    agent = FakeAgent(
        {
            "ingest.extract": _title_extract,
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0, confidence=0.9)),
            "command.decide": planner or _planner(due),
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await _setup(app, calendar=calendar)
        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "full"})
        await v0.post(app, v0.event(BLOCK_ADDED, app="calendar", payload={}))
        await v0.wait_for(lambda: v0.records(app, "surface/entries/"))
        await _meal(app)

        async def installed() -> bool:
            return "surface/plans/p1" in await v0.records(app, "surface/plans/")

        await v0.wait_for(installed)
        yield app


@pytest.mark.anyio
async def test_a_plan_keeps_the_flow_of_the_wake_it_was_installed_on(tmp_path: Path) -> None:
    due = datetime.now(UTC) + timedelta(minutes=10)
    async with _installed(tmp_path, due) as app:
        plan = (await v0.records(app, "surface/plans/"))["surface/plans/p1"]
        assert {"app": "diet", "type": MEAL} in plan["flow_sources"]

        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "deny"})
        handled = await _fire(app, due)
        assert not handled.decision.commands
        (unmet,) = [b for b in handled.decision.basis if b.kind == "unmet"]
        assert "health from diet is not cleared for calendar: the owner denied it" in (
            unmet.note or ""
        )


@pytest.mark.anyio
async def test_a_plan_step_goes_out_reduced_under_a_limited_clearance(
    tmp_path: Path,
) -> None:
    """#446: the owner narrows the pair to ``limited`` after the plan was installed, so the
    firing step drops its value argument and its record names what it lost."""
    due = datetime.now(UTC) + timedelta(minutes=10)
    args = {"title": "Run", "start": "18:00", "notes": "dinner was 1400 kcal"}
    async with _installed(
        tmp_path, due, planner=_planner(due, args), calendar=_hinted_calendar()
    ) as app:
        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "limited"})
        handled = await _fire(app, due)
        (command,) = [c for c in handled.decision.commands if c.type == BOOK]
        assert command.args == {"title": "Run", "start": "18:00"}
        assert ("flow_reduced", "health/calendar", "removed notes") in [
            (b.kind, b.ref, b.note) for b in handled.decision.basis
        ]
        assert not [b for b in handled.decision.basis if b.kind == "flow_hold"]


@pytest.mark.anyio
async def test_a_plan_step_drops_a_title_that_copies_health(
    tmp_path: Path,
) -> None:
    """#446 F1: rule 12 read the title when the plan was installed (cleared then), and the entry
    may be gone when the step fires; the argument names travel with the step, so ``limited``
    drops the title even though its schema hint would keep it."""
    due = datetime.now(UTC) + timedelta(minutes=10)
    args = {"title": "Dinner 1400 kcal", "start": "18:00"}
    async with _installed(
        tmp_path, due, planner=_planner(due, args), calendar=_hinted_calendar()
    ) as app:
        plan = (await v0.records(app, "surface/plans/"))["surface/plans/p1"]
        assert plan["steps"][0]["copied_args"] == ["title"]

        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "limited"})
        handled = await _fire(app, due)
        (command,) = [c for c in handled.decision.commands if c.type == BOOK]
        assert command.args == {"start": "18:00"}
        assert ("flow_reduced", "health/calendar", "removed title") in [
            (b.kind, b.ref, b.note) for b in handled.decision.basis
        ]


@pytest.mark.anyio
async def test_a_plan_step_whose_only_kept_argument_copies_health_is_held(
    tmp_path: Path,
) -> None:
    """Dropping the copied title would leave an empty tool call (#446 F4): the step is held."""
    due = datetime.now(UTC) + timedelta(minutes=10)
    args = {"title": "Dinner 1400 kcal"}
    async with _installed(
        tmp_path, due, planner=_planner(due, args), calendar=_hinted_calendar()
    ) as app:
        await _owner(app, "PUT", "/clearances/health/calendar", {"level": "limited"})
        handled = await _fire(app, due)
        assert not handled.decision.commands
        assert ("flow_hold", "health/calendar", "limited") in [
            (b.kind, b.ref, b.note) for b in handled.decision.basis
        ]
        assert not [b for b in handled.decision.basis if b.kind == "flow_reduced"]


@pytest.mark.anyio
async def test_a_plan_step_narrowed_inside_its_commit_records_the_limited_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#446 F5: the pair becomes ``limited`` between the check and the commit attempt, so the
    step cannot be rewritten to its reduced form and is held; the basis says it was held, not
    that arguments were removed from a command that never went out."""
    due = datetime.now(UTC) + timedelta(minutes=10)
    args = {"title": "Run", "start": "18:00", "notes": "dinner was 1400 kcal"}
    async with _installed(
        tmp_path, due, planner=_planner(due, args), calendar=_hinted_calendar()
    ) as app:
        timers = app.state.core._timers
        original = timers._flow_hold
        calls = 0

        async def limit_after_first(*passed: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 2:
                await _owner(app, "PUT", "/clearances/health/calendar", {"level": "limited"})
            return await original(*passed, **kwargs)

        monkeypatch.setattr(timers, "_flow_hold", limit_after_first)
        handled = await _fire(app, due)
        assert calls >= 2
        assert not handled.decision.commands
        assert ("flow_hold", "health/calendar", "limited") in [
            (b.kind, b.ref, b.note) for b in handled.decision.basis
        ]
        assert not [b for b in handled.decision.basis if b.kind == "flow_reduced"]


@pytest.mark.anyio
async def test_a_plan_step_is_rechecked_inside_its_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The step passes the check before its commit; the owner denies meanwhile, so the check
    the commit attempt runs again holds it."""
    due = datetime.now(UTC) + timedelta(minutes=10)
    async with _installed(tmp_path, due) as app:
        timers = app.state.core._timers
        original = timers._flow_hold
        calls = 0

        async def deny_after_first(*args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            calls += 1
            if calls == 2:
                await _owner(app, "PUT", "/clearances/health/calendar", {"level": "deny"})
            return await original(*args, **kwargs)

        monkeypatch.setattr(timers, "_flow_hold", deny_after_first)
        handled = await _fire(app, due)
        assert calls >= 2
        assert not handled.decision.commands
        assert "not issued" in handled.decision.rationale
        assert not await v0.ledger_of_type(app, BOOK)
        assert ("flow_hold", "health/calendar", "deny") in [
            (b.kind, b.ref, b.note) for b in handled.decision.basis
        ]


@pytest.mark.anyio
async def test_a_plans_notice_to_the_inbox_needs_no_clearance(tmp_path: Path) -> None:
    """#609: a plan's ``ui.*`` step to the inbox is installed and fires although the plan's flow
    carries health that no app is cleared for. Its text is health copy, so it is compliant copy
    (rule 21, #1113)."""
    due = datetime.now(UTC) + timedelta(minutes=10)

    def decide(request: AskRequest) -> dict[str, Any]:
        texts = {e["id"]: str(e["text"]) for e in v0.surface_entries(request)}
        meals = [i for i, text in texts.items() if "kcal" in text]
        if not meals:
            return v0.SILENT_DECIDE
        step = {
            "step_id": "s1",
            "kind": "effect",
            "at": due.isoformat(),
            "command": {
                "target": INBOX_APP,
                "type": UI_NOTIFY,
                "args": {"title": "Evening check", "body": f"Dinner was 1400 kcal. {HEALTH_COPY}"},
            },
        }
        plan = {"op": "install", "plan_id": "p1", "about": meals, "ends": None, "steps": [step]}
        return v0.decide(plans=[plan])

    agent = FakeAgent(
        {
            "ingest.extract": _title_extract,
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0, confidence=0.9)),
            "command.decide": decide,
        },
        clock=v0.utcnow,
    )
    async with v0.v0_backend(tmp_path, agent) as app:
        await _setup(app)
        await _meal(app, OWNER_SPACE)

        async def installed() -> bool:
            return "surface/plans/p1" in await v0.records(app, "surface/plans/", OWNER_SPACE)

        await v0.wait_for(installed)
        handled = await _fire(app, due, OWNER_SPACE)
        assert [(c.target, c.type) for c in handled.decision.commands] == [(INBOX_APP, UI_NOTIFY)]
        assert not [b for b in handled.decision.basis if b.kind == "flow_hold"]
