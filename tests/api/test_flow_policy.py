"""Core rule 13 (ADR-0033): a command never carries a label its target is not cleared for.

Through the real API on the default path, with a scripted Commander that always acts: a health
fact from the diet app may go back to the diet app, but a calendar command bound to it is held
until the owner clears health for the calendar; an undecided pair is listed as pending, a denied
one is not; a ``general`` event needs no clearance; the owner's label wins over the manifest; a
mission's report shapes entries with the sources its dispatch carried.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma_contracts.envelope import Message
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ToolDecl
from ppma_contracts.standard import UI_NOTIFY
from tests.api import helpers
from tests.api import system_helpers as v0

MEAL = "diet.meal_logged"
BOOK = "calendar.add_block"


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
    return v0.decide([book, v0.notify(meals[-1:], target="diet")])


def _agent() -> FakeAgent:
    return FakeAgent(
        {
            "ingest.extract": v0.extract(v0.record("Dinner 1400 kcal, over target")),
            "ingest.jurisdiction": v0.jurisdiction(v0.observe(0, confidence=0.9)),
            "command.decide": _book_and_tell,
        },
        clock=v0.utcnow,
    )


async def _setup(app: Any, *, meal_label: str | None = "health") -> None:
    await v0.register(app, _manifest("diet", MEAL, meal_label))
    await v0.register(app, _manifest("calendar", "calendar.block_added", "general"))


async def _meal(app: Any) -> Message:
    message = v0.event(MEAL, app="diet", payload={"kcal": 1400})
    await v0.post(app, message)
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


async def _commands(app: Any) -> list[Message]:
    return [m for m in await v0.ledger_messages(app) if m.kind.value == "command"]


async def _wait_commands(app: Any, count: int) -> list[Message]:
    async def enough() -> list[Message] | None:
        found = await _commands(app)
        return found if len(found) >= count else None

    found = await v0.wait_for(enough)
    assert isinstance(found, list)
    return found


async def _unmet(app: Any, decision_id: str) -> list[str]:
    explanation = await v0.explain(app, decision_id)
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

        cleared = await _owner(app, "PUT", "/clearances/health/calendar", {"level": "full"})
        assert (cleared["label"], cleared["level"]) == ("health", "full")
        policy = await _owner(app, "GET", "")
        assert policy["pending"] == []
        assert [(c["label"], c["target"], c["level"]) for c in policy["clearances"]] == [
            ("health", "calendar", "full")
        ]

        await _meal(app)
        commands = await _wait_commands(app, 3)
        assert (commands[-2].target, commands[-2].type) == ("calendar", BOOK)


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
