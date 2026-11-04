"""The context blocks of ``command.decide``: ``OPEN_WORK``, ``WOKE_BY``, ``SURFACE_EXTERNAL``."""

import asyncio
import json
from typing import Any

from ppma.core.commander.plans import Plan, Step, StepCommand, install
from ppma.core.commander.wakes import (
    APP_REF_PREFIX,
    WokeBy,
    dispatch_proposers,
    mission_report_ids,
    render_woke_by,
    woke_by_from,
)
from ppma.core.commander.work import parse_all
from ppma.core.surface.entry import Unplaced
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.envelope import Kind, Message, ResourceRef, Source
from tests.core.commander.helpers import (
    DECISION,
    HEALTH,
    NOW,
    RECORD_ECG,
    SHELL,
    SPACE,
    at,
    clock,
    commander,
    decide,
    entry,
    entry_delta,
    health_manifest,
    seed,
    seed_system,
    shell_manifest,
    wake_delta,
    woke,
    work_delta,
)


def _block(request: AskRequest, label: str) -> Any:
    block = next(b for b in request.context if b.label == label)
    return block.content if block.media_type == "text/plain" else json.loads(block.content)


async def _request(woke_by: WokeBy | None = None, events: tuple[Message, ...] = ()) -> AskRequest:
    state = InMemoryStateStore(clock=clock)
    await seed_system(
        state,
        (health_manifest(), shell_manifest()),
        usage={HEALTH: "Health app."},
        guide="Watch the heart.",
    )
    plan = Plan(
        plan_id="p1",
        version=2,
        about=("s1",),
        steps=(
            Step(
                step_id="e",
                kind="effect",
                at=at(3),
                command=StepCommand(target=HEALTH, type=RECORD_ECG),
            ),
        ),
        installed_by=DECISION,
        installed_at=at(-5),
        updated_at=at(-4),
    )
    ended = plan.model_copy(update={"plan_id": "p0", "status": "ended"})
    await seed(
        state,
        SPACE,
        [
            entry_delta(entry("s1")),
            entry_delta(entry("s2", "Low confidence guess", confidence=0.2)),
            entry_delta(entry("s3", "Old situation", retired=True)),
            work_delta("c1", about=("s1",), status="answered", answer={"status": "executed"}),
            work_delta("c2", about=("s1",), status="settled"),
            work_delta("m1", about=("s2",), kind="dispatch", title="Investigate"),
            *install(plan, now=NOW),
            ended.delta(),
        ],
    )
    agent = FakeAgent({"command.decide": decide(silence="quiet")}, clock=clock)
    await commander(state, agent).wake(SPACE, woke_by or woke(), events=events)
    return agent.requests[0]


def test_open_work_shows_answered_work_and_active_plans_but_not_settled_work() -> None:
    request = asyncio.run(_request())
    labels = [block.label for block in request.context]
    assert labels == ["TOOLS", "GUIDE", "SURFACE_EXTERNAL", "WOKE_BY", "OPEN_WORK", "NOW"]
    assert _block(request, "NOW")["time"] == NOW.isoformat()
    assert _block(request, "GUIDE") == "Watch the heart."
    open_work = _block(request, "OPEN_WORK")
    by_id = {item["id"]: item for item in open_work}
    assert set(by_id) == {"c1", "m1", "p1"}
    assert by_id["c1"]["status"] == "answered"
    assert by_id["c1"]["answer"] == {"status": "executed"}
    assert by_id["c1"]["type"] == RECORD_ECG
    assert by_id["c1"]["target"] == HEALTH
    assert by_id["m1"]["kind"] == "dispatch"
    assert by_id["m1"]["goal"] == "Investigate"
    assert by_id["p1"]["kind"] == "plan"
    assert by_id["p1"]["version"] == 2
    assert by_id["p1"]["steps"][0]["step_id"] == "e"


def test_surface_external_carries_each_entrys_open_work_and_no_evidence() -> None:
    request = asyncio.run(_request())
    surface = _block(request, "SURFACE_EXTERNAL")
    assert [item["id"] for item in surface] == ["s1"]  # s2 below threshold, s3 retired
    s1 = surface[0]
    assert "evidence" not in s1
    assert s1["evidence_count"] == 1
    hanging = {(item["kind"], item["id"]) for item in s1["open_work"]}
    assert hanging == {("command", "c1"), ("plan", "p1")}
    assert all("answer" not in item for item in s1["open_work"])
    assert _block(request, "OPEN_WORK")[0]["answer"] == {"status": "executed"}
    tools = _block(request, "TOOLS")
    assert {app["app"] for app in tools["apps"]} == {HEALTH, SHELL}


def test_the_surface_leaves_each_works_answer_to_open_work() -> None:
    # #2296: OPEN_WORK carries every open record once, answer and ``about`` included; each
    # entry's open work is a pointer, so a record about hundreds of entries cannot repeat one
    # answer on every one of them until the ask outgrows the model.
    request = asyncio.run(_request())
    (line,) = _block(request, "SURFACE_EXTERNAL")
    item = next(item for item in line["open_work"] if item["id"] == "c1")
    assert "answer" not in item
    assert item["status"] == "answered"
    assert next(i for i in _block(request, "OPEN_WORK") if i["id"] == "c1")["answer"] == {
        "status": "executed"
    }
    context = "".join(block.content for block in request.context)
    assert context.count('"executed"') == 1, "the answer rides the ask once, in OPEN_WORK"


def test_woke_by_resolves_entries_work_plans_and_apps() -> None:
    woke_by = woke_by_from(
        [],
        kinds=("answer", "plan_step", "user_request", "until"),
        refs=("c1", "p1", "s3", "ev7", f"{APP_REF_PREFIX}{SHELL}", "s1"),
        text="Is the heart rate back to normal?",
    )
    request = asyncio.run(_request(woke_by))
    block = _block(request, "WOKE_BY")
    assert block["kinds"] == ["answer", "plan_step", "user_request", "until"]
    assert block["text"] == "Is the heart rate back to normal?"
    assert block["requesting_apps"] == [SHELL]
    assert [item["id"] for item in block["entries"]] == ["s3", "s1"]
    assert block["entries"][0]["state"] == "retired"
    assert block["entries"][0]["reason"] == "let go"
    assert block["entries"][1]["until"] == at(24).isoformat()
    assert [item["id"] for item in block["work"]] == ["c1"]
    assert block["work"][0]["answer"] == {"status": "executed"}
    assert [item["id"] for item in block["plans"]] == ["p1"]
    assert block["refs"] == ["ev7"]


def test_woke_by_names_the_app_an_unplaced_response_came_in() -> None:
    # #428: the model is told to send `ui.*` to the app the event came in; WOKE_BY names it.
    unplaced = entry("s4").model_copy(
        update={"unplaced": Unplaced(presupposes="an invitation PPMA sent", app=SHELL)}
    )
    refs = ("s4", "unplaced:s4", f"from:{SHELL}")
    woke_by = woke_by_from([], kinds=("surface_change", "unplaced"), refs=refs)
    block = json.loads(render_woke_by(woke_by, entries={"s4": unplaced}, work={}, plans={}))
    assert block["came_in"] == [SHELL]
    assert block["refs"] == []
    assert block["entries"][0]["unplaced"] == "an invitation PPMA sent"
    assert block["entries"][0]["came_in"] == SHELL


def test_woke_by_from_folds_wake_records_without_duplicates() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        await seed(
            state,
            SPACE,
            [
                wake_delta("d1", ["surface_change"], ["s1", "ev1"]),
                wake_delta("d2", ["surface_change", "user_request"], ["s1", "ev2"]),
                wake_delta("d3", [], []),
            ],
        )
        records = await state.list(SPACE, prefix="surface/wake/")
        woke_by = woke_by_from(records, refs=(f"{APP_REF_PREFIX}{SHELL}", "ev2"))
        assert woke_by.kinds == ("surface_change", "user_request")
        assert woke_by.refs == ("s1", "ev1", "ev2", f"{APP_REF_PREFIX}{SHELL}")
        assert woke_by.requesting_apps == (SHELL,)
        assert woke_by.plain_refs == ("s1", "ev1", "ev2")

    asyncio.run(scenario())


def test_mission_report_ids_names_only_the_dispatch_work_it_answered() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        await seed(
            state,
            SPACE,
            [
                # A report's wake names the answered work beside the entry and event refs
                # ingestion wrote; only the work id is the dispatch.
                wake_delta("d1", ["mission_report"], ["w1", "e1", "from:notes"]),
                # A coalesced wake names both reports, in order, without duplicates.
                wake_delta("d2", ["mission_report"], ["w2", "w1", "e2", "from:notes"]),
                wake_delta("d3", ["surface_change"], ["w3"]),
                wake_delta("d4", ["mission_report", "surface_change"], ["w3"]),
            ],
        )
        records = await state.list(SPACE, prefix="surface/wake/")
        assert mission_report_ids(records, {"w1", "w2", "w3"}) == ("w1", "w2", "w3")
        assert mission_report_ids(records, ()) == ()

    asyncio.run(scenario())


def test_dispatch_proposers_read_settled_dispatches_and_never_a_command() -> None:
    """#774 review F1, F2: the fresh work read, settled dispatches included, dispatches only."""

    async def scenario() -> None:
        state = InMemoryStateStore(clock=clock)
        await seed(
            state,
            SPACE,
            [
                # A report's wake and an outcome folded into one record: both ids are refs, and
                # only the dispatch is a mission.
                wake_delta("d1", ["mission_report", "outcome"], ["w1", "c9", "e1"]),
                # The dispatch settled between the ask and the commit: it is still the mission
                # that proposed the effect, so it is still found.
                work_delta("w1", about=("s1",), kind="dispatch", status="settled"),
                work_delta("c9", about=("s1",)),
            ],
        )
        records = await state.list(SPACE, prefix="surface/wake/")
        work = parse_all(await state.list(SPACE, prefix="surface/work/"))
        assert dispatch_proposers(records, work) == ("w1",)
        assert dispatch_proposers(records, {}) == ()

    asyncio.run(scenario())


def test_a_waking_events_photo_travels_with_the_decide_ask() -> None:
    """#601: the Commander carries the waking events' attachments, and its EVENT block says so,
    unlike jurisdiction's event summary."""
    photo = "data:image/jpeg;base64," + "A" * 8
    event = Message(
        id="01J0000000000000000000EV01",
        kind=Kind.EVENT,
        type="diet.meal_logged",
        space=SPACE,
        source=Source(app="diet", app_version="0.1.0"),
        occurred_at=NOW,
        payload={"kcal": 1200},
        resources=[ResourceRef(uri=photo, mime_type="image/jpeg", title="lunch.jpg")],
    )
    request = asyncio.run(_request(events=(event,)))
    assert [attachment.uri for attachment in request.attachments] == [photo]
    assert _block(request, "EVENT")["resources"][0]["uri"] == "data:image/jpeg (6 bytes, attached)"
