"""PR #1477 B4: a forbidden event is disposed explicitly without stalling its route."""

import pytest

from ppma.common.mission_protocol import (
    ContentKind,
    ContentRef,
    ExecutionBinding,
    ExecutionCondition,
    MatchClause,
    MissionMatcher,
    TaskLifecycle,
)
from ppma.core import records
from ppma.core.decisions import DispatchRequest
from ppma.core.flow.state import label_key
from ppma.core.mission_control import inputs, keys
from ppma.core.mission_control.models import (
    InputDisposition,
    MissionInput,
    MissionScan,
)
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.hyper_agent.ports.harness import Budget
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from tests.core.facade.test_mission_messages import (
    AT,
    ATTEMPT_ID,
    DISPATCH_ID,
    SPACE,
    TASK_ID,
    Harness,
    _route,
    _scope,
)


@pytest.mark.anyio
@pytest.mark.parametrize("blocked_count", [1, 70, 1001])
async def test_sensitive_match_does_not_hide_later_authorized_input(blocked_count: int) -> None:
    from ppma.core.mission_control.scanning import MissionScanner

    harness = Harness()
    matcher = MissionMatcher(clauses=(MatchClause(app="calendar"),))
    task = await harness.task(
        source_dispatch_id=DISPATCH_ID,
        binding=ExecutionBinding(
            dispatch_id=DISPATCH_ID,
            attempt_id=ATTEMPT_ID,
            status=ExecutionCondition.RUNNING,
            status_sequence=1,
            start_revision=0,
        ),
    )
    route = _route().model_copy(update={"matcher": matcher, "start_sequence": 0})
    await harness.seed(task, _scope().model_copy(update={"matcher": matcher}), route)
    request = DispatchRequest(
        title="brief",
        goal="brief",
        completion_criteria=(),
        context=(),
        budget=Budget(max_wall_seconds=60),
        sensitivity=frozenset(),
    )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    records.dispatch_key(DISPATCH_ID), records.dispatch_request_fields(request)
                ),
                MissionWrite(label_key("calendar.plain"), {"sensitivity": "general"}),
                MissionWrite(label_key("calendar.health"), {"sensitivity": "health"}),
            )
        ),
        trigger="test.seed",
    )
    events = [
        Message(
            id=new_ulid(),
            kind=Kind.EVENT,
            type=event_type,
            space=SPACE,
            source=Source(app="calendar", app_version="1"),
            occurred_at=AT,
            payload={"private": "must not enter the task context"},
        )
        for event_type in (
            "calendar.plain",
            *(["calendar.health"] * blocked_count),
            "calendar.plain",
        )
    ]
    for event in events:
        await harness.ledger.append(SPACE, event)
    scanner = MissionScanner(harness.state, harness.ledger, ids=new_ulid, clock=lambda: AT)
    delivered: set[str] = set()
    for _ in range((len(events) + 63) // 64):
        plan = await scanner.plan(SPACE)
        assert plan is not None
        delivered.update(intent.body["payload"]["event_id"] for intent in plan.intents)
        await harness.committer.commit_mission(SPACE, plan, trigger="mission.scan")
    last = await harness.state.get(SPACE, keys.input_record_key(TASK_ID, events[-1].id, "event"))
    assert last is not None, "the event after the forbidden one must still be registered"
    blocked = MissionInput.model_validate(
        await harness.stored(keys.input_record_key(TASK_ID, events[1].id, "event"))
    )
    assert blocked.disposition.value == "blocked"
    assert blocked.disposition_reason
    assert blocked.content is None
    assert not blocked.open, "blocked evidence must not consume pending delivery capacity"
    assert delivered == {
        events[0].id,
        events[-1].id,
    }
    scan = MissionScan.model_validate(await harness.stored(keys.scan_key(route.route_id)))
    assert scan.cursor == len(events)
    assert scan.live_joined
    assert (await harness.stored(keys.route_key(route.route_id)))["state"] == "active"
    from ppma.core.mission_control.assignment import assign_context

    _, context_keys = await assign_context(harness.state, SPACE, task, now=AT)
    assert len(context_keys) == 2, "blocked data cannot prevent the next authorized turn"

    from tests.scenarios.missions_observation import observe

    observe(
        blocked_open=blocked.open,
        blocked_content=blocked.content,
        later_input_delivered=events[-1].id in delivered,
    )


@pytest.mark.anyio
async def test_a_blocked_event_at_the_pending_cap_is_recorded_and_passes_the_cursor() -> None:
    """F15: a blocked match at the cap consumes no capacity, so it cannot pin the cursor."""
    from ppma.core.mission_control.scanning import MissionScanner

    harness = Harness()
    matcher = MissionMatcher(clauses=(MatchClause(app="calendar"),))
    task = await harness.task(
        source_dispatch_id=DISPATCH_ID,
        lifecycle=TaskLifecycle.PAUSED,
        binding=ExecutionBinding(
            dispatch_id=DISPATCH_ID,
            attempt_id=ATTEMPT_ID,
            status=ExecutionCondition.STOPPED,
            status_sequence=1,
            start_revision=0,
        ),
    )
    route = _route().model_copy(update={"matcher": matcher, "start_sequence": 0})
    await harness.seed(task, _scope().model_copy(update={"matcher": matcher}), route)
    request = DispatchRequest(
        title="brief",
        goal="brief",
        completion_criteria=(),
        context=(),
        budget=Budget(max_wall_seconds=60),
        sensitivity=frozenset(),
    )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(
            extra=(
                MissionWrite(
                    records.dispatch_key(DISPATCH_ID), records.dispatch_request_fields(request)
                ),
                MissionWrite(label_key("calendar.plain"), {"sensitivity": "general"}),
                MissionWrite(label_key("calendar.health"), {"sensitivity": "health"}),
            )
        ),
        trigger="test.seed",
    )
    buffered = []
    for _ in range(inputs.PENDING_CAP):
        event_id = new_ulid()
        buffered.append(
            MissionInput(
                task_id=TASK_ID,
                event_id=event_id,
                ledger_seq=0,
                route_refs=(route.route_id,),
                content=ContentRef(
                    kind=ContentKind.TEXT,
                    text="buffered while paused",
                    source_event_ids=(event_id,),
                ),
                registered_at=AT,
                updated_at=AT,
            )
        )
    await harness.committer.commit_mission(
        SPACE,
        MissionCommit(records=tuple(buffered)),
        trigger="test.seed",
    )
    blocked_event = Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="calendar.health",
        space=SPACE,
        source=Source(app="calendar", app_version="1"),
        occurred_at=AT,
        payload={"private": "must not enter the task context"},
    )
    later_event = Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="calendar.plain",
        space=SPACE,
        source=Source(app="calendar", app_version="1"),
        occurred_at=AT,
        payload={"public": "later"},
    )
    for event in (blocked_event, later_event):
        await harness.ledger.append(SPACE, event)
    scanner = MissionScanner(harness.state, harness.ledger, ids=new_ulid, clock=lambda: AT)

    plan = await scanner.plan(SPACE)

    assert plan is not None, "a blocked match is still a durable observation"
    await harness.committer.commit_mission(SPACE, plan, trigger="mission.scan")
    blocked = MissionInput.model_validate(
        await harness.stored(keys.input_record_key(TASK_ID, blocked_event.id, "event"))
    )
    assert blocked.disposition is InputDisposition.BLOCKED
    assert blocked.disposition_reason
    assert blocked.content is None
    assert not blocked.open, "blocked evidence must not consume pending delivery capacity"
    scan = MissionScan.model_validate(await harness.stored(keys.scan_key(route.route_id)))
    assert scan.cursor == 1, "the cursor must pass the blocked event"
    assert await harness.absent(keys.input_record_key(TASK_ID, later_event.id, "event")), (
        "the cap still holds back the later authorized event"
    )
