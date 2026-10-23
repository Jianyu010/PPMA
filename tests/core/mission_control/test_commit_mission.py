"""One authorized mission mutation, published atomically (handoff 2026-10-22 §12.2, §12.3).

``Committer.commit_mission`` is the one write path for the ``mission_*`` records: it renders the
plan, commits every record, receipt and publish intent in ONE state commit, and — when a route's
``start_sequence`` must be fixed — reads the ledger boundary through the storage capability that
holds the ledger's own write lock. These tests drive it against the in-memory adapter triple built
by ``in_memory_storage``, which orders appends and state writes exactly as the SQLite pair does.
"""

import asyncio
from datetime import UTC, datetime

import pytest

from ppma.common.mission_protocol import (
    MatchClause,
    MissionMatcher,
    RouteState,
    SubmitReceipt,
    SubmitStatus,
)
from ppma.core import records
from ppma.core.commit import Committer
from ppma.core.decisions import StaleDecision
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import (
    MissionOutbox,
    MissionReceipt,
    MissionRoute,
    MissionScope,
    OutboxKind,
    OutboxState,
)
from ppma.core.mission_control.plan import MissionCommit, MissionWrite
from ppma.core.observations import Observation, StateObserved
from ppma.storage.adapters.memory import in_memory_storage
from ppma.storage.ports.write import BoundaryStore, BoundaryUnavailable
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

AT = datetime(2026, 10, 22, 12, 0, 0, tzinfo=UTC)
SPACE = "me"
OUTBOX_ID = new_ulid()
RECEIPT_ID = new_ulid()


def _now() -> datetime:
    return AT


def _matcher() -> MissionMatcher:
    return MissionMatcher(clauses=(MatchClause(app="calendar", event_type="x"),))


def _message() -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="calendar.event.created",
        space=SPACE,
        source=Source(app="calendar", app_version="0.1.0"),
        occurred_at=AT,
        payload={"nested": {"x": 1}},
    )


def _route(*, state: RouteState = RouteState.COMMITTED, start_sequence: int = 0) -> MissionRoute:
    return MissionRoute(
        route_id="route-1",
        task_id="task-1",
        scope_id="scope-1",
        owner_epoch=2,
        route_revision=1,
        matcher=_matcher(),
        reason="the owner approved this route",
        about=("calendar",),
        state=state,
        start_sequence=start_sequence,
        installed_at=AT,
        created_at=AT,
    )


def _scope() -> MissionScope:
    return MissionScope(
        scope_id="scope-1",
        task_id="task-1",
        owner_epoch=2,
        matcher=_matcher(),
        granted_decision_id="decision-1",
        authorization_refs=("ask:1",),
        task_quota_per_hour=120,
        created_at=AT,
    )


def _outbox() -> MissionOutbox:
    return MissionOutbox(
        message_id=OUTBOX_ID,
        task_id="task-1",
        kind=OutboxKind.ROUTE_RESULT,
        body={"type": "route.result", "route_id": "route-1"},
        body_hash="sha256:0",
        owner_epoch=2,
        route_id="route-1",
        required_refs=("ledger:3",),
        state=OutboxState.PENDING,
        created_at=AT,
        updated_at=AT,
    )


def _receipt() -> MissionReceipt:
    return MissionReceipt(
        sender_key="mission:task-1",
        message_id=RECEIPT_ID,
        payload_type="mission.task.submit",
        body_hash="sha256:1",
        receipt=SubmitReceipt(
            message_id=RECEIPT_ID,
            status=SubmitStatus.COMMITTED,
            commit_ref="ledger:3",
            task_revision=1,
            owner_epoch=2,
        ),
        recorded_at=AT,
    )


class Harness:
    """A wired Core over one ordered in-memory ledger/state/boundary triple."""

    def __init__(self, *, with_boundary: bool = True) -> None:
        ledger, state, boundary = in_memory_storage(clock=_now)
        self.ledger = ledger
        self.state = state
        self.boundary: BoundaryStore | None = boundary if with_boundary else None
        self.observed: list[Observation] = []
        self.committer = Committer(
            ledger,
            state,
            clock=_now,
            observe=self.observed.append,
            boundary=self.boundary,
        )

    async def append(self, count: int = 3) -> int:
        for _ in range(count):
            await self.ledger.append(SPACE, _message())
        return await self.ledger.head(SPACE)

    async def commit(self, plan: MissionCommit, *, expected_version: int | None = None) -> object:
        return await self.committer.commit_mission(
            SPACE, plan, trigger="mission:test", expected_version=expected_version
        )

    def state_observations(self) -> list[StateObserved]:
        return [item for item in self.observed if isinstance(item, StateObserved)]


# ---------------------------------------------------------------- the plan itself


def test_a_plan_renders_records_intents_receipt_extras_and_deletes_in_order() -> None:
    plan = MissionCommit(
        records=(_route(),),
        intents=(_outbox(),),
        receipt=_receipt(),
        extra=(MissionWrite(key="memory/about_me/s1", value={"v": 1}),),
        deletes=(keys.scan_key("route-1"),),
    )
    writes = plan.writes()

    assert [write.key for write in writes] == [
        keys.route_key("route-1"),
        keys.outbox_key(OUTBOX_ID),
        keys.receipt_key("mission:task-1", RECEIPT_ID),
        "memory/about_me/s1",
        keys.scan_key("route-1"),
    ]
    assert writes[-1].value is None
    assert writes[0].value is not None
    assert writes[0].value["start_sequence"] == 0
    assert not plan.pins_boundary


def test_a_plan_refuses_to_be_empty_or_to_write_one_key_twice() -> None:
    with pytest.raises(ValueError, match="at least one write or delete"):
        MissionCommit()
    with pytest.raises(ValueError, match="one key twice"):
        MissionCommit(records=(_route(),), deletes=(keys.route_key("route-1"),))
    with pytest.raises(ValueError, match="one key twice"):
        MissionCommit(records=(_route(), _route()), boundary_routes=())
    with pytest.raises(ValueError, match="one key twice"):
        MissionCommit(extra=(MissionWrite(key="a", value=None),), deletes=("a",))


def test_only_a_route_the_plan_writes_may_pin_the_boundary() -> None:
    plan = MissionCommit(records=(_route(),), boundary_routes=("route-1",))
    assert plan.pins_boundary
    with pytest.raises(ValueError, match="does not write"):
        MissionCommit(records=(_route(),), boundary_routes=("route-2",))
    with pytest.raises(ValueError, match="repeats a route id"):
        MissionCommit(records=(_route(),), boundary_routes=("route-1", "route-1"))
    with pytest.raises(ValueError, match="pins_boundary=True but boundary=None"):
        plan.writes()
    with pytest.raises(ValueError, match="pins_boundary=False but boundary=7"):
        MissionCommit(records=(_route(),)).writes(boundary=7)


def test_a_pinned_plan_writes_the_boundary_into_its_route_and_nowhere_else() -> None:
    plan = MissionCommit(records=(_route(), _outbox()), boundary_routes=("route-1",))
    writes = plan.writes(boundary=41)
    route_value = writes[0].value
    assert route_value is not None
    assert route_value["start_sequence"] == 41
    outbox_value = writes[1].value
    assert outbox_value is not None
    assert "start_sequence" not in outbox_value
    assert plan.writes(boundary=41) == plan.writes(boundary=41)


# ---------------------------------------------------------------- committing it


def test_commit_mission_pins_the_ledger_boundary_inside_the_same_commit() -> None:
    async def scenario() -> None:
        harness = Harness()
        head = await harness.append(3)
        result = await harness.committer.commit_mission(
            SPACE,
            MissionCommit(
                records=(_route(state=RouteState.COMMITTED), _scope()),
                intents=(_outbox(),),
                boundary_routes=("route-1",),
            ),
            trigger="mission:test",
        )

        assert result.boundary == head == 3
        assert result.version == 1
        # Records come back in key order: outbox < routes < scopes.
        assert [record.key for record in result.records] == [
            keys.outbox_key(OUTBOX_ID),
            keys.route_key("route-1"),
            keys.scope_key("scope-1"),
        ]
        stored = await harness.state.get(SPACE, keys.route_key("route-1"))
        assert stored is not None
        assert stored.value["start_sequence"] == 3
        assert stored.value["state"] == "committed"
        # The boundary is a read of the ledger, never a write to it.
        assert await harness.ledger.head(SPACE) == 3
        observed = harness.state_observations()
        # The space is marked discoverable first (§17 step 1), so a restart finds a space
        # whose only writes are mission records; the marker lives in the system space.
        assert [(item.space, item.version) for item in observed] == [
            (records.SYSTEM_SPACE, 1),
            (SPACE, 1),
        ]
        # Observed in the plan's own order, so the tap sees the commit the plan described.
        assert [change.key for change in observed[1].changes] == [
            keys.route_key("route-1"),
            keys.scope_key("scope-1"),
            keys.outbox_key(OUTBOX_ID),
        ]

    asyncio.run(scenario())


def test_commit_mission_without_a_route_uses_the_plain_ordered_state_commit() -> None:
    async def scenario() -> None:
        harness = Harness()
        result = await harness.committer.commit_mission(
            SPACE,
            MissionCommit(
                records=(_scope(),),
                extra=(MissionWrite(key=keys.quota_key("task-1"), value={"burst": 1}),),
                deletes=(keys.lock_key("calendar/evt-1"),),
            ),
            trigger="mission:test",
        )
        assert result.boundary is None
        assert result.version == 1
        assert [record.key for record in result.records] == [
            keys.quota_key("task-1"),
            keys.scope_key("scope-1"),
        ]
        assert await harness.state.get(SPACE, keys.quota_key("task-1")) is not None
        assert await harness.state.get(SPACE, keys.lock_key("calendar/evt-1")) is None

    asyncio.run(scenario())


def test_commit_mission_refuses_a_pinned_plan_when_no_boundary_was_wired() -> None:
    async def scenario() -> None:
        harness = Harness(with_boundary=False)
        await harness.append(3)
        with pytest.raises(BoundaryUnavailable, match="BoundaryStore"):
            await harness.committer.commit_mission(
                SPACE,
                MissionCommit(records=(_route(),), boundary_routes=("route-1",)),
                trigger="mission:test",
            )
        assert await harness.state.version(SPACE) == 0
        assert list(await harness.state.list(SPACE)) == []
        # Nothing lands in the space. The one write is the discoverability marker, which
        # belongs to the system space and moves no version or compare-and-set token here.
        assert [(item.space, item.version) for item in harness.state_observations()] == [
            (records.SYSTEM_SPACE, 1)
        ]

    asyncio.run(scenario())


def test_commit_mission_reports_a_stale_decision_and_writes_nothing() -> None:
    async def scenario() -> None:
        harness = Harness()
        await harness.append(3)
        first = await harness.committer.commit_mission(
            SPACE, MissionCommit(records=(_scope(),)), trigger="mission:test"
        )
        assert first.version == 1

        with pytest.raises(StaleDecision):
            await harness.committer.commit_mission(
                SPACE,
                MissionCommit(records=(_route(),), boundary_routes=("route-1",)),
                trigger="mission:test",
                expected_version=0,
            )

        assert await harness.state.version(SPACE) == 1
        assert await harness.state.get(SPACE, keys.route_key("route-1")) is None
        # A refused decision is not observed either: the tap sees the marker and the one
        # commit that happened, never the attempt that was refused.
        assert [(item.space, item.version) for item in harness.state_observations()] == [
            (records.SYSTEM_SPACE, 1),
            (SPACE, 1),
        ]

    asyncio.run(scenario())


def test_commit_mission_records_the_sender_receipt_in_the_same_commit() -> None:
    async def scenario() -> None:
        harness = Harness()
        result = await harness.committer.commit_mission(
            SPACE, MissionCommit(records=(_scope(),), receipt=_receipt()), trigger="mission:test"
        )
        stored = await harness.state.get(SPACE, keys.receipt_key("mission:task-1", RECEIPT_ID))
        assert stored is not None
        assert stored.value["receipt"]["status"] == "committed"
        assert [record.key for record in result.records] == [
            keys.receipt_key("mission:task-1", RECEIPT_ID),
            keys.scope_key("scope-1"),
        ]

    asyncio.run(scenario())


def test_a_pinned_plan_and_a_plain_plan_share_one_space_version() -> None:
    async def scenario() -> None:
        harness = Harness()
        await harness.append(3)
        first = await harness.committer.commit_mission(
            SPACE,
            MissionCommit(records=(_route(),), boundary_routes=("route-1",)),
            trigger="mission:test",
        )
        second = await harness.committer.commit_mission(
            SPACE, MissionCommit(records=(_scope(),)), trigger="mission:test"
        )
        assert (first.version, first.boundary) == (1, 3)
        assert (second.version, second.boundary) == (2, None)
        assert await harness.state.version(SPACE) == 2

    asyncio.run(scenario())
