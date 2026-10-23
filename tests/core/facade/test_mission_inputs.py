"""Core registers a committed ledger event as mission input (handoff §14.1, ADR-0044 §6.3).

These tests drive :class:`MissionInputRegistration` against the in-memory adapter triple and the
real ``Committer``, so one pass exercises what production does: bound each delivering route's
batch, match committed ledger events against the route's matcher, and record the input, the send
intent and the advanced cursor in ONE mission commit.

What they pin, beyond the happy path, is that a registration cannot widen itself or repeat itself:
an event that predates the route's install is never its input, a task with no live assignment
records the input as pending and sends nothing (§6.2), a route that is not installed yet is left
untouched so its later install still scans from its own start, and a second pass over the same
events changes nothing at all. The idempotency case that matters most is the replay: a later route
rescanning an event an earlier route already registered must add no second record and no second
send.

The outbox body is asserted by re-rendering it through ``parse_mission_message`` — the same call
:mod:`ppma.runtime.mission_delivery` makes — never by comparing a string, because the delivery path
BLOCKS any body that does not parse as a committed Core -> Missions message (§9, §14.3).
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest

from ppma.common.mission_protocol import (
    CoreToMission,
    EventInputPayload,
    ExecutionBinding,
    ExecutionCondition,
    InputPhase,
    MatchClause,
    MissionMatcher,
    RouteState,
    TaskLifecycle,
    body_digest,
    parse_mission_message,
)
from ppma.core.commit import Committer
from ppma.core.facade.mission_inputs import (
    INPUT_KIND,
    MissionInputRegistration,
    RegistrationResult,
)
from ppma.core.mission_control import inputs as input_rules
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import (
    InputDisposition,
    MissionAttempt,
    MissionInput,
    MissionInputAttempt,
    MissionOutbox,
    MissionRecord,
    MissionRoute,
    MissionScan,
    MissionTask,
    OutboxKind,
    OutboxState,
    parse_mission_record,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.storage.adapters.memory import in_memory_storage
from ppma.storage.ports.read import StateReader, StateRecord
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.flow import Sensitivity
from ppma_contracts.ids import new_ulid

AT = datetime(2026, 10, 22, 12, 0, 0, tzinfo=UTC)
SPACE = "me"
TASK_ID = new_ulid()
DISPATCH_ID = new_ulid()
ATTEMPT_ID = new_ulid()
ROUTE_ID = "route-ci"
OTHER_ROUTE_ID = "route-ci-again"
SCOPE_ID = "scope-code"
# A second task, for the cases where the same event is input to two of them: the outbox key is
# not task-scoped, so the two sends collide on it unless the lookup also names the task.
OTHER_TASK_ID = new_ulid()
OTHER_DISPATCH_ID = new_ulid()
OTHER_ATTEMPT_ID = new_ulid()

CI_PAYLOAD: dict[str, Any] = {
    "repo": "A",
    "pull": 42,
    "sha": "0" * 40,
    "conclusion": "failure",
    "resource_id": "42",
}


def _now() -> datetime:
    return AT


def _matcher() -> MissionMatcher:
    """A grant over the fixture event: this repo, this pull/issue id, this event type.

    The identity is a payload fact here on purpose: this file exercises the *payload* half of the
    fact mapping (``PAYLOAD_FIELDS``), which is the path an app takes when its own schema declares
    the identity. The story (``tests/runtime/test_mission_story_ci.py``) is what models an event as
    ``code`` really emits it, and pins its revision through the envelope's ``resources``;
    ``tests/core/mission_control/test_routes.py`` covers both sources and which one wins.
    """
    return MissionMatcher(
        clauses=(
            MatchClause(
                app="code", event_type="code.ci_finished", group="repo=A", resource_id="42"
            ),
        )
    )


def _event(
    *,
    app: str = "code",
    event_type: str = "code.ci_finished",
    payload: Mapping[str, Any] | None = None,
) -> Message:
    """One committed ledger event, of the shape the matching route was granted for."""
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=event_type,
        space=SPACE,
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=AT,
        payload=dict(CI_PAYLOAD if payload is None else payload),
    )


def _task(**overrides: object) -> MissionTask:
    """A committed, running task bound to the live attempt below."""
    fields: dict[str, object] = {
        "task_id": TASK_ID,
        "space": SPACE,
        "work_key": "thesis",
        "worker_key": "worker-1",
        "partition": "p1",
        "task_revision": 0,
        "owner_epoch": 0,
        "lifecycle": TaskLifecycle.RUNNING,
        "execution": ExecutionCondition.RUNNING,
        "binding": ExecutionBinding(
            dispatch_id=DISPATCH_ID,
            attempt_id=ATTEMPT_ID,
            status=ExecutionCondition.RUNNING,
            status_sequence=1,
            start_revision=0,
        ),
        "created_at": AT,
        "updated_at": AT,
    }
    fields.update(overrides)
    return MissionTask(**fields)


def _attempt(**overrides: object) -> MissionAttempt:
    """The attempt row the task's binding names, live unless a test says otherwise."""
    fields: dict[str, object] = {
        "attempt_id": ATTEMPT_ID,
        "task_id": TASK_ID,
        "dispatch_id": DISPATCH_ID,
        "owner_epoch": 0,
        "condition": ExecutionCondition.RUNNING,
        "status_sequence": 1,
        "start_revision": 0,
        "created_at": AT,
    }
    fields.update(overrides)
    return MissionAttempt(**fields)


def _route(**overrides: object) -> MissionRoute:
    """An installed, unexpired route subscribed to this task."""
    fields: dict[str, object] = {
        "route_id": ROUTE_ID,
        "task_id": TASK_ID,
        "scope_id": SCOPE_ID,
        "owner_epoch": 0,
        "route_revision": 0,
        "matcher": _matcher(),
        "reason": "the user asked to be told when CI fails on this pull",
        "state": RouteState.ACTIVE,
        "start_sequence": 0,
        "installed_at": AT,
        "created_at": AT,
    }
    fields.update(overrides)
    return MissionRoute(**fields)


class Harness:
    """The in-memory adapter triple, the real committer and one registration pass per space."""

    def __init__(self) -> None:
        ledger, state, boundary = in_memory_storage(clock=_now)
        self.ledger = ledger
        self.state = state
        self.boundary = boundary
        self.committer = Committer(ledger, state, clock=_now, boundary=boundary)
        self.ids = iter(new_ulid() for _ in range(10_000))
        self.registration = MissionInputRegistration(
            self.committer,
            state,
            ledger,
            ids=lambda: next(self.ids),
            clock=_now,
        )

    async def seed(self, *records: MissionRecord) -> None:
        """Commit the records a registration pass reads: the task, its attempt and its routes."""
        await self.committer.commit_mission(
            SPACE, MissionCommit(records=tuple(records)), trigger="test.seed"
        )

    async def append(self, message: Message, *, space: str = SPACE) -> int:
        """Commit one ledger event and answer its sequence."""
        appended = await self.ledger.append(space, message)
        return appended.entry.seq

    async def records(self) -> tuple[MissionRecord, ...]:
        """Every committed mission record in the space, parsed the way recovery parses them."""
        stored = await self.state.list(SPACE, prefix=keys.MISSION_PREFIX)
        return tuple(parse_mission_record(record.key, record.value) for record in stored)

    async def inputs(self) -> tuple[MissionInput, ...]:
        return tuple(item for item in await self.records() if isinstance(item, MissionInput))

    async def attempts(self) -> tuple[MissionInputAttempt, ...]:
        return tuple(item for item in await self.records() if isinstance(item, MissionInputAttempt))

    async def outbox(self) -> tuple[MissionOutbox, ...]:
        return tuple(item for item in await self.records() if isinstance(item, MissionOutbox))

    async def scan(self, route_id: str = ROUTE_ID) -> MissionScan:
        """One route's scan record; a missing scan fails the test instead of returning ``None``."""
        found = await self.state.get(SPACE, keys.scan_key(route_id))
        assert found is not None, f"route {route_id} has no scan record"
        parsed = parse_mission_record(found.key, found.value)
        assert isinstance(parsed, MissionScan), f"route {route_id} stored a {type(parsed).__name__}"
        return parsed

    async def register(self) -> RegistrationResult:
        return await self.registration.register(SPACE)

    async def register_twice(self) -> tuple[int, int]:
        """Register, then register again over the same events; answer both space versions."""
        await self.registration.register(SPACE)
        first = await self.state.version(SPACE)
        await self.registration.register(SPACE)
        return first, await self.state.version(SPACE)


def _run(coroutine: object) -> object:
    return asyncio.run(coroutine)  # type: ignore[arg-type]


# ------------------------------------------------------------------ one event, one input, one send


def test_a_matching_event_becomes_one_input_and_one_send_for_the_live_assignment() -> None:
    harness = Harness()

    async def scenario() -> None:
        event = _event()
        sequence = await harness.append(event)
        await harness.seed(_task(), _attempt(), _route())

        result = await harness.register()

        inputs = await harness.inputs()
        assert len(inputs) == 1
        registered = inputs[0]
        assert registered.task_id == TASK_ID
        assert registered.event_id == event.id
        assert registered.input_kind == INPUT_KIND
        assert registered.ledger_seq == sequence
        assert registered.route_refs == (ROUTE_ID,)
        assert registered.phase is InputPhase.RECEIVED
        assert registered.disposition is InputDisposition.NONE
        # The input is assigned to the one assignment the task runs now.
        assert registered.assignment == keys.binding_key(0, DISPATCH_ID, ATTEMPT_ID)

        sends = await harness.outbox()
        assert len(sends) == 1
        send = sends[0]
        assert send.kind is OutboxKind.EVENT_INPUT
        assert send.task_id == TASK_ID
        assert send.input_key == keys.input_key(event.id, INPUT_KIND)
        assert send.route_id == ROUTE_ID
        assert send.required_refs == (keys.route_key(ROUTE_ID),)
        assert send.owner_epoch == 0
        assert (send.dispatch_id, send.attempt_id) == (DISPATCH_ID, ATTEMPT_ID)

        attempts = await harness.attempts()
        assert len(attempts) == 1
        assert attempts[0].input_key == keys.input_key(event.id, INPUT_KIND)
        assert attempts[0].binding == keys.binding_key(0, DISPATCH_ID, ATTEMPT_ID)
        assert attempts[0].send_message_id == send.message_id
        assert attempts[0].phase is InputPhase.RECEIVED
        assert result.inputs == (keys.input_record_key(TASK_ID, event.id, INPUT_KIND),)
        assert result.deliveries == (send.message_id,)

    _run(scenario())


def test_the_queued_body_re_renders_as_the_event_input_message_host_delivers() -> None:
    harness = Harness()

    async def scenario() -> None:
        event = _event()
        sequence = await harness.append(event)
        await harness.seed(_task(), _attempt(), _route())
        await harness.register()

        (send,) = await harness.outbox()
        # The same call the delivery path makes; anything that does not parse is BLOCKED there.
        message = parse_mission_message(dict(send.body))

        assert isinstance(message, CoreToMission)
        assert message.message_id == send.message_id
        assert message.type == "event.input"
        assert message.task_id == TASK_ID
        assert (message.dispatch_id, message.attempt_id) == (DISPATCH_ID, ATTEMPT_ID)
        assert message.owner_epoch == 0
        assert isinstance(message.payload, EventInputPayload)
        assert message.payload.event_id == event.id
        assert message.payload.ledger_seq == sequence
        assert message.payload.input_kind == INPUT_KIND
        assert message.payload.work_key == "thesis"
        assert [route.route_id for route in message.payload.routes] == [ROUTE_ID]
        assert message.payload.delivery_key == keys.delivery_key(TASK_ID, event.id, INPUT_KIND)
        # The hash names exactly the bytes that were committed, so a replay cannot drift.
        assert send.body_hash == body_digest(message)

    _run(scenario())


def test_an_event_no_route_matches_registers_nothing_and_is_still_past_the_cursor() -> None:
    harness = Harness()

    async def scenario() -> None:
        sequence = await harness.append(_event(app="gmail", event_type="gmail.message_received"))
        await harness.seed(_task(), _attempt(), _route())

        result = await harness.register()

        assert await harness.inputs() == ()
        assert await harness.outbox() == ()
        assert await harness.attempts() == ()
        assert result.inputs == ()
        # A no-match is a decision that was recorded, not a cursor that stalled: the scan moved
        # past the event so the next pass does not read it again (fail-closed, but not stuck).
        scan = await harness.scan()
        assert scan.cursor == sequence
        assert scan.unregistered == 0

    _run(scenario())


def test_an_event_the_matcher_cannot_judge_is_not_matched_but_is_scanned() -> None:
    harness = Harness()

    async def scenario() -> None:
        sequence = await harness.append(_event())
        await harness.seed(
            _task(),
            _attempt(),
            _route(
                matcher=MissionMatcher(clauses=(MatchClause(app="code", work_uri="work://thesis"),))
            ),
        )

        await harness.register()

        # The event declares no work_uri, and a pinned field the event does not carry must never
        # be ignored — that would widen the route the user authorized.
        assert await harness.inputs() == ()
        scan = await harness.scan()
        assert scan.cursor == sequence

    _run(scenario())


# ------------------------------------------------------------------ what a registration is not


def test_an_event_that_predates_the_install_is_not_the_routes_input() -> None:
    harness = Harness()

    async def scenario() -> None:
        before = await harness.append(_event())
        await harness.seed(_task(), _attempt(), _route(start_sequence=before))
        after = await harness.append(_event())

        await harness.register()

        inputs = await harness.inputs()
        assert [item.ledger_seq for item in inputs] == [after]
        assert (await harness.scan()).cursor == after

    _run(scenario())


def test_a_task_with_no_live_assignment_records_the_input_and_sends_nothing() -> None:
    harness = Harness()

    async def scenario() -> None:
        event = _event()
        await harness.append(event)
        await harness.seed(
            _task(lifecycle=TaskLifecycle.PAUSING, execution=ExecutionCondition.RUNNING),
            _attempt(),
            _route(),
        )

        await harness.register()

        # The logical input is durable, so a resume can deliver it (§6.2); nothing is sent while
        # the task is pausing, and no assignment is invented for a send that did not happen.
        inputs = await harness.inputs()
        assert len(inputs) == 1
        assert inputs[0].event_id == event.id
        assert inputs[0].phase is InputPhase.RECEIVED
        assert await harness.outbox() == ()
        assert await harness.attempts() == ()

    _run(scenario())


def test_an_attempt_that_is_no_longer_live_holds_the_input_pending() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.append(_event())
        await harness.seed(_task(), _attempt(condition=ExecutionCondition.STOPPED), _route())

        await harness.register()

        assert len(await harness.inputs()) == 1
        assert await harness.outbox() == ()
        assert await harness.attempts() == ()

    _run(scenario())


def test_a_route_that_is_not_installed_yet_registers_nothing_and_creates_no_scan() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.append(_event())
        await harness.seed(_task(), _attempt(), _route(state=RouteState.COMMITTED))

        await harness.register()

        assert await harness.inputs() == ()
        assert await harness.outbox() == ()
        # No scan may be created either: a cursor written before the install would skip the
        # events the install itself must still scan from its own start_sequence.
        assert await harness.state.get(SPACE, keys.scan_key(ROUTE_ID)) is None

    _run(scenario())


def test_a_retired_route_registers_nothing() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.append(_event())
        await harness.seed(
            _task(),
            _attempt(),
            _route(state=RouteState.RETIRED, retired_at=AT, retired_cause="done"),
        )

        await harness.register()

        assert await harness.inputs() == ()
        assert await harness.outbox() == ()
        assert await harness.state.get(SPACE, keys.scan_key(ROUTE_ID)) is None

    _run(scenario())


def test_an_expired_route_registers_nothing() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.append(_event())
        await harness.seed(_task(), _attempt(), _route(expires_at=AT - timedelta(minutes=1)))

        await harness.register()

        # The grant may not outlive the authorization that installed it (§10.1).
        assert await harness.inputs() == ()
        assert await harness.outbox() == ()

    _run(scenario())


def test_a_finished_task_registers_nothing() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.append(_event())
        await harness.seed(
            _task(lifecycle=TaskLifecycle.COMPLETED, execution=ExecutionCondition.STOPPED),
            _attempt(),
            _route(),
        )

        await harness.register()

        assert await harness.inputs() == ()
        assert await harness.outbox() == ()

    _run(scenario())


# ------------------------------------------------------------------ overlap, replay, rescan


def test_two_routes_matching_one_event_register_one_input_naming_both() -> None:
    harness = Harness()

    async def scenario() -> None:
        event = _event()
        await harness.append(event)
        await harness.seed(
            _task(),
            _attempt(),
            _route(),
            _route(route_id=OTHER_ROUTE_ID, reason="the same ask, re-installed"),
        )

        await harness.register()

        # One logical input per (task, event, kind): overlapping routes converge on it (§6.3).
        inputs = await harness.inputs()
        assert len(inputs) == 1
        assert inputs[0].route_refs == tuple(sorted({ROUTE_ID, OTHER_ROUTE_ID}))
        sends = await harness.outbox()
        assert len(sends) == 1
        # One row, several routes: it cannot name one route honestly, but names them all as refs.
        assert sends[0].route_id is None
        assert sends[0].required_refs == tuple(
            keys.route_key(route_id) for route_id in sorted({ROUTE_ID, OTHER_ROUTE_ID})
        )

    _run(scenario())


def test_a_later_route_replaying_a_registered_event_widens_the_one_input_and_send() -> None:
    harness = Harness()

    async def scenario() -> None:
        event = _event()
        sequence = await harness.append(event)
        await harness.seed(_task(), _attempt(), _route())
        await harness.register()
        registered = await harness.inputs()
        sent = await harness.outbox()
        assert registered[0].route_refs == (ROUTE_ID,)
        assert sent[0].route_id == ROUTE_ID

        # A second route for the same task, installed after the event, still replays it from its
        # own start_sequence. The event is already registered, so nothing is duplicated — but the
        # newcomer does authorize that input, and leaving it out of the record would let a retired
        # route block a send a live route covers (§6.3).
        await harness.seed(_route(route_id=OTHER_ROUTE_ID, reason="a second ask, same event"))
        await harness.register()

        inputs = await harness.inputs()
        assert len(inputs) == 1
        assert inputs[0].route_refs == tuple(sorted({ROUTE_ID, OTHER_ROUTE_ID}))
        assert len(await harness.attempts()) == 1
        sends = await harness.outbox()
        assert len(sends) == 1
        # The one route id a send may carry is honest only while a single route backs it.
        assert sends[0].route_id is None
        assert sends[0].required_refs == tuple(
            keys.route_key(route_id) for route_id in sorted({ROUTE_ID, OTHER_ROUTE_ID})
        )
        # The replay's own progress is still recorded, so it is not re-read forever.
        replay = await harness.scan(OTHER_ROUTE_ID)
        assert replay.cursor == sequence
        assert replay.unregistered == 0

    _run(scenario())


def test_a_full_cap_does_not_stop_a_later_route_from_widening_what_it_holds() -> None:
    harness = Harness()

    async def scenario() -> None:
        cap = input_rules.PENDING_CAP
        # A task holding its whole cap with every input still open: the pass below may materialize
        # nothing at all, which is exactly the state that used to make its own repair impossible.
        for _ in range(cap):
            await harness.append(_event())
        await harness.seed(_task(), _attempt(), _route())
        await harness.register()
        assert len(await harness.inputs()) == cap

        # A later route over the same events. Every key is already held, so nothing it can do needs
        # the room the task no longer has: widening an input's routes and its pending send's refs
        # spends no budget. Bounding the read window by the room silenced that repair precisely
        # while the cap was full, and the blocked state that needed it was the state that blocked
        # it (§6.3, §15).
        await harness.seed(_route(route_id=OTHER_ROUTE_ID, reason="a second ask, same events"))
        widened = await harness.register()

        assert widened.blocked == 0, "a full cap is not a reason to stop reading"
        assert len(widened.inputs) == cap, "every held input learned the route that now covers it"
        assert len(await harness.inputs()) == cap, "and none of them was duplicated"
        both = tuple(sorted({ROUTE_ID, OTHER_ROUTE_ID}))
        assert all(record.route_refs == both for record in await harness.inputs())
        sends = await harness.outbox()
        assert len(sends) == cap
        assert all(send.route_id is None for send in sends)
        assert all(
            send.required_refs == tuple(keys.route_key(route_id) for route_id in both)
            for send in sends
        )

    _run(scenario())


def test_a_batch_stops_at_the_first_event_the_cap_cannot_admit() -> None:
    harness = Harness()

    async def scenario() -> None:
        cap = input_rules.PENDING_CAP
        for _ in range(cap - 1):
            await harness.append(_event())
        await harness.seed(_task(), _attempt(), _route())
        await harness.register()
        assert len(await harness.inputs()) == cap - 1, "one room is still open"

        admitted = await harness.append(_event())
        refused = await harness.append(_event())

        blocked = await harness.register()

        # The batch took the entry it could admit and stopped before the one it could not, so a
        # pass with a full cap makes whatever progress is left instead of nothing at all. The scan
        # advances to the last entry actually taken, never to the last entry read: an entry skipped
        # here would be an entry no later pass retries (§15).
        assert len(blocked.inputs) == 1, "the last room was spent, not wasted"
        assert blocked.blocked == 1
        scan = await harness.scan()
        assert scan.cursor == admitted
        assert scan.unregistered == refused - admitted
        assert len(await harness.inputs()) == cap

    _run(scenario())


def test_a_second_pass_over_the_same_events_changes_nothing() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.append(_event())
        await harness.seed(_task(), _attempt(), _route())
        await harness.register()
        inputs, sends, attempts = (
            await harness.inputs(),
            await harness.outbox(),
            await harness.attempts(),
        )
        cursor = (await harness.scan()).cursor

        first, second = await harness.register_twice()

        # A pass with nothing new commits nothing: no record, no send, no version move, and the
        # cursor stays exactly where the previous pass left it.
        assert await harness.inputs() == inputs
        assert await harness.outbox() == sends
        assert await harness.attempts() == attempts
        assert (await harness.scan()).cursor == cursor
        assert second == first

    _run(scenario())


def test_the_cursor_advances_by_exactly_what_the_pass_scanned() -> None:
    harness = Harness()

    async def scenario() -> None:
        sequences = [await harness.append(_event()) for _ in range(3)]
        await harness.seed(_task(), _attempt(), _route())

        await harness.register()

        scan = await harness.scan()
        assert len(await harness.inputs()) == 3
        assert scan.cursor == sequences[-1]
        assert scan.unregistered == 0
        # Caught up to the install boundary, so there is no replay left to cover.
        assert scan.backfill_until is None
        assert scan.route_revision == 0
        assert scan.task_id == TASK_ID

    _run(scenario())


def test_a_backlog_is_drained_in_bounded_batches_up_to_the_pending_cap() -> None:
    harness = Harness()

    async def scenario() -> None:
        cap = input_rules.PENDING_CAP
        sequences = [await harness.append(_event()) for _ in range(cap + 5)]
        await harness.seed(_task(), _attempt(), _route())

        await harness.register()

        # One pass materializes at most the per-task pending cap (§15), and the scan record says
        # exactly how much it left behind: the cursor stops at what was read, not at the head.
        assert len(await harness.inputs()) == cap
        scan = await harness.scan()
        assert scan.cursor == sequences[cap - 1]
        assert scan.unregistered == 5
        assert scan.backlog_since == AT

        # With the cap reached the next pass may not materialize more, so the backlog stays put
        # instead of the pass quietly over-delivering past the cap.
        await harness.register()
        assert len(await harness.inputs()) == cap
        assert (await harness.scan()).cursor == scan.cursor

    _run(scenario())


def test_a_pass_blocked_by_the_cap_reports_it_instead_of_reporting_nothing_to_do() -> None:
    harness = Harness()

    async def scenario() -> None:
        cap = input_rules.PENDING_CAP
        for _ in range(cap + 3):
            await harness.append(_event())
        await harness.seed(_task(), _attempt(), _route())

        filling = await harness.register()

        # The pass that filled the cap was not blocked: it materialized input and moved the cursor.
        assert len(filling.inputs) == cap
        assert filling.blocked == 0
        # A pass left with nothing to do because the cap is full is a different answer from one
        # with nothing to do because the ledger has not moved, and the caller needs to tell them
        # apart: the first is a backlog that only settling an input can drain (§15).
        blocked = await harness.register()

        assert blocked.inputs == ()
        assert blocked.deliveries == ()
        assert blocked.blocked == 1
        assert blocked.version == await harness.state.version(SPACE)
        # Reported, never retried in a loop: the backlog is exactly where it was.
        assert len(await harness.inputs()) == cap
        assert (await harness.scan()).cursor == cap

    _run(scenario())


def test_two_routes_share_one_task_wide_pending_cap() -> None:
    harness = Harness()

    async def scenario() -> None:
        cap = input_rules.PENDING_CAP
        # Two subscriptions on one task that match disjoint events: each route on its own would
        # admit a full cap, so a per-route budget would let one task hold twice the cap (§15).
        for _ in range(cap):
            await harness.append(_event(payload={**CI_PAYLOAD, "resource_id": "42"}))
        for _ in range(cap):
            await harness.append(_event(payload={**CI_PAYLOAD, "resource_id": "43"}))
        await harness.seed(
            _task(),
            _attempt(),
            _route(),
            _route(
                route_id=OTHER_ROUTE_ID,
                reason="the second pull, a separate ask",
                matcher=MissionMatcher(
                    clauses=(
                        MatchClause(
                            app="code",
                            event_type="code.ci_finished",
                            group="repo=A",
                            resource_id="43",
                        ),
                    )
                ),
            ),
        )

        result = await harness.register()

        assert len(result.inputs) == cap
        assert len(await harness.inputs()) == cap
        assert await harness.scan(ROUTE_ID) is not None
        # The second route found the budget already spent. The read window is not bounded by the
        # room — a capped pass still has widening to do — so it examined the entries it had a
        # window for and materialized none of them: the budget is per task, not per route.
        second = await harness.scan(OTHER_ROUTE_ID)
        assert second.cursor == cap
        assert result.blocked == 0, "it stopped at the batch bound, not at the cap"

        # The next pass meets the events it cannot materialize and says so, leaving its cursor
        # where the first of them is so a later settlement retries rather than skips it (§15).
        blocked = await harness.register()
        assert blocked.inputs == ()
        assert blocked.blocked == 1
        assert (await harness.scan(OTHER_ROUTE_ID)).cursor == cap

    _run(scenario())


def test_the_first_scan_fixes_its_boundary_at_the_install_head() -> None:
    harness = Harness()

    async def scenario() -> None:
        await harness.append(_event())
        await harness.seed(_task(), _attempt(), _route(start_sequence=1))

        await harness.register()

        scan = await harness.scan()
        # boundary is the head this pass observed and cursor is the route's committed start, so
        # the record says exactly which window the route was installed over (§12.3).
        assert scan.boundary == 1
        assert scan.cursor == 1
        assert scan.route_id == ROUTE_ID
        # Nothing to replay, so the route has joined live delivery already.
        assert scan.backfill_until is None
        assert scan.live_joined is True

    _run(scenario())


# ------------------------------------------------------- warnings an installer can act on


def test_a_subscription_that_can_never_fire_says_so_when_its_scan_is_created(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Fail-closed is silent by construction, so the one moment it is knowable must not be."""
    harness = Harness()
    dead = MissionMatcher(clauses=(MatchClause(app="code", labels=(Sensitivity.PERSONAL,)),))

    async def scenario() -> None:
        await harness.seed(_task(), _attempt(), _route(matcher=dead))

        with caplog.at_level(logging.WARNING, logger="ppma.core.facade.mission_inputs"):
            await harness.register()

    _run(scenario())

    logged = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("requires flow labels" in message for message in logged), logged
    assert not any("excepts on flow labels" in message for message in logged), logged


def test_a_dead_exception_is_reported_as_too_broad_not_as_inert(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The route does fire here; saying "can never register" would hide that it over-delivers."""
    harness = Harness()
    broad = MissionMatcher(
        clauses=(MatchClause(app="code", event_type="code.ci_finished"),),
        except_=(MatchClause(labels=(Sensitivity.FINANCIAL,)),),
    )

    async def scenario() -> None:
        await harness.seed(_task(), _attempt(), _route(matcher=broad))

        with caplog.at_level(logging.WARNING, logger="ppma.core.facade.mission_inputs"):
            await harness.register()

    _run(scenario())

    logged = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("excepts on flow labels" in message for message in logged), logged
    assert not any("requires flow labels" in message for message in logged), logged


def test_an_inert_route_with_something_to_replay_is_reported_too(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The warning cannot hang off the idle branch: a backfilled install has entries to scan."""
    harness = Harness()
    dead = MissionMatcher(clauses=(MatchClause(app="code", labels=(Sensitivity.PERSONAL,)),))

    async def scenario() -> None:
        await harness.append(_event())
        # Installed at the start of the ledger, so the first pass has one event to replay.
        await harness.seed(_task(), _attempt(), _route(matcher=dead, start_sequence=0))

        with caplog.at_level(logging.WARNING, logger="ppma.core.facade.mission_inputs"):
            result = await harness.register()

        # The pass did scan: it is not the idle case that used to be the only place to warn.
        assert result.scans == (ROUTE_ID,)
        assert await harness.inputs() == ()
        assert (await harness.scan()).cursor == 1

    _run(scenario())

    logged = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("requires flow labels" in message for message in logged), logged


def test_an_inert_route_is_not_also_reported_as_registering_too_much(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """One route, one honest warning: an inert subscription cannot over-deliver anything.

    Its labels exception is dead too, so the dangerous report ("registers more than it was
    authorized to") would be false here — and a route that registers nothing cannot register too
    much. The caller reports the exception only for a matcher that can fire (§6.3).
    """
    harness = Harness()
    both = MissionMatcher(
        clauses=(MatchClause(app="code", labels=(Sensitivity.PERSONAL,)),),
        except_=(MatchClause(labels=(Sensitivity.FINANCIAL,)),),
    )

    async def scenario() -> None:
        await harness.seed(_task(), _attempt(), _route(matcher=both))

        with caplog.at_level(logging.WARNING, logger="ppma.core.facade.mission_inputs"):
            await harness.register()

    _run(scenario())

    logged = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("requires flow labels" in message for message in logged), logged
    assert not any("excepts on flow labels" in message for message in logged), logged


def _second_task() -> tuple[MissionTask, MissionAttempt]:
    """A second live task, bound to its own execution pair, for the cross-task cases."""
    task = _task(
        task_id=OTHER_TASK_ID,
        binding=ExecutionBinding(
            dispatch_id=OTHER_DISPATCH_ID,
            attempt_id=OTHER_ATTEMPT_ID,
            status=ExecutionCondition.RUNNING,
            status_sequence=1,
            start_revision=0,
        ),
    )
    attempt = _attempt(
        attempt_id=OTHER_ATTEMPT_ID,
        task_id=OTHER_TASK_ID,
        dispatch_id=OTHER_DISPATCH_ID,
    )
    return task, attempt


def test_widening_one_tasks_send_never_rewrites_another_tasks_pending_row() -> None:
    """Two tasks' routes can match one event, and their sends collide on the outbox's input key.

    ``input_key`` names the event and the kind but deliberately omits the task, so the two pending
    rows are indistinguishable to a lookup that forgets the task: widening one task's input would
    then rewrite the other task's row — clearing the route id egress checks and adding refs it was
    never authorized by — while the row that needed the widened route kept its old one and would be
    refused once that route retired (over-delivery one way, lost input the other).
    """
    harness = Harness()
    # Pin the two send ids, smallest first, so the row that must stay untouched is the one a
    # task-blind lookup finds first — whichever order the store happens to list them in.
    pinned = sorted(new_ulid() for _ in range(4))
    harness.ids = (value for value in pinned)

    async def scenario() -> None:
        event = _event()
        await harness.append(event)
        second_task, second_attempt = _second_task()
        await harness.seed(_task(), _attempt(), _route(route_id="aaa"))
        await harness.seed(
            second_task, second_attempt, _route(route_id="bbb", task_id=OTHER_TASK_ID)
        )

        await harness.register()
        # The first pass wrote one send per task; the first row in key order is the first task's.
        first_pass = {send.task_id: send for send in await harness.outbox()}
        assert set(first_pass) == {TASK_ID, OTHER_TASK_ID}
        untouched = first_pass[TASK_ID]

        # A route for the SECOND task replays the same event: only that task's send may change.
        await harness.seed(_route(route_id="zzz", task_id=OTHER_TASK_ID))
        await harness.register()

        sends = {send.task_id: send for send in await harness.outbox()}
        assert len(sends) == 2, "widening rewrites a row, it never adds one"
        still = sends[TASK_ID]
        assert still.message_id == untouched.message_id
        assert still.route_id == "aaa", "the other task's send keeps the one route id it earned"
        assert still.required_refs == (keys.route_key("aaa"),)
        assert still.body == untouched.body, "nor may its delivered body change under it"

        widened = sends[OTHER_TASK_ID]
        assert widened.route_id is None, "two routes back this input, so no single id is honest"
        assert widened.required_refs == (keys.route_key("bbb"), keys.route_key("zzz"))

    _run(scenario())


def test_a_widened_send_carries_a_body_that_names_the_widened_routes() -> None:
    """The Host delivers the body, and a Mission reads provenance from it, so it must agree."""
    harness = Harness()

    async def scenario() -> None:
        event = _event()
        await harness.append(event)
        await harness.seed(_task(), _attempt(), _route())
        await harness.register()
        (before,) = await harness.outbox()
        original = parse_mission_message(before.body)
        assert isinstance(original.payload, EventInputPayload)
        assert [ref.route_id for ref in original.payload.routes] == [ROUTE_ID]

        await harness.seed(_route(route_id=OTHER_ROUTE_ID))
        await harness.register()

        (after,) = await harness.outbox()
        delivered = parse_mission_message(after.body)
        assert isinstance(delivered.payload, EventInputPayload)
        assert after.body_hash == body_digest(delivered), (
            "the hash follows the body it was made for"
        )
        assert [ref.route_id for ref in delivered.payload.routes] == sorted(
            (ROUTE_ID, OTHER_ROUTE_ID)
        )
        assert after.message_id == before.message_id, "widening never re-keys the deliverable"
        assert delivered.payload.event_id == event.id

    _run(scenario())


def test_a_send_that_already_left_is_never_re_rendered_under_the_same_id() -> None:
    """``sent_at`` means the Mission may hold that id, so those bytes are fixed for good.

    Every path that hands the message over stamps it — a receipt, a receipt refusal, and an inbox
    call that did not settle — so a row carrying ``sent_at`` names content a receiver may have
    already deduped on. Re-rendering it for a route that matched later would make one id mean two
    messages, and the wider provenance would live only in a record no Mission ever read (§12.1).
    What still widens is the input: Core's own record of who authorized the event.
    """
    harness = Harness()

    async def scenario() -> None:
        event = _event()
        await harness.append(event)
        await harness.seed(_task(), _attempt(), _route())
        await harness.register()
        (before,) = await harness.outbox()

        # The row a failed inbox call leaves behind: still PENDING and due later, already tried,
        # and marked as possibly seen by the peer.
        await harness.seed(before.model_copy(update={"attempts": 1, "sent_at": AT}))

        await harness.seed(_route(route_id=OTHER_ROUTE_ID))
        result = await harness.register()

        (after,) = await harness.outbox()
        assert after.message_id == before.message_id
        assert after.body == before.body, "never rewrite bytes a Mission may already hold"
        assert after.body_hash == before.body_hash
        assert after.route_id == ROUTE_ID, "nor the id egress would check"
        assert after.required_refs == (keys.route_key(ROUTE_ID),)
        assert after.sent_at == AT
        assert after.state is OutboxState.PENDING, "it is still owed, on its own schedule"
        assert result.deliveries == (), "a send that already left is not new work to queue"

        (item,) = await harness.inputs()
        assert item.route_refs == tuple(sorted({ROUTE_ID, OTHER_ROUTE_ID})), (
            "the input still records every route that authorized the event"
        )

    _run(scenario())


def test_a_send_blocked_before_it_ever_left_is_revived_by_a_route_that_covers_the_event() -> None:
    """A BLOCKED row with no ``sent_at`` was refused by its authorization, not by the Mission.

    Egress refuses a send whose route was retired or expired, and that verdict is terminal for the
    row: it stays BLOCKED although nothing was ever sent and the Mission said nothing. A route
    installed later still authorizes that same committed event, so leaving the row parked would
    lose input the Core has a live subscription for (§6.3, §10.1). Once anything HAS left, the
    bytes are fixed and the row stays blocked instead.
    """
    harness = Harness()

    async def scenario() -> None:
        event = _event()
        await harness.append(event)
        await harness.seed(_task(), _attempt(), _route())
        await harness.register()
        (before,) = await harness.outbox()

        # Exactly what a terminal egress refusal commits once ROUTE_ID was retired: one attempt
        # counted, a cause, and no ``sent_at`` because the message never left the house.
        await harness.seed(
            before.model_copy(
                update={
                    "state": OutboxState.BLOCKED,
                    "attempts": 1,
                    "blocked_cause": f"route {ROUTE_ID} is retired",
                }
            )
        )

        await harness.seed(_route(route_id=OTHER_ROUTE_ID))
        result = await harness.register()

        (after,) = await harness.outbox()
        assert after.state is OutboxState.PENDING, "a live route makes the send deliverable again"
        assert after.blocked_cause is None
        assert after.next_due_at == AT, "revived work is due now, not on the old schedule"
        assert after.attempts == 1, "the ladder is not reset: the send was already tried once"
        assert after.sent_at is None
        assert after.route_id is None, "two routes back this input, so no single id is honest"
        assert after.required_refs == (keys.route_key(ROUTE_ID), keys.route_key(OTHER_ROUTE_ID))
        delivered = parse_mission_message(after.body)
        assert isinstance(delivered.payload, EventInputPayload)
        assert [ref.route_id for ref in delivered.payload.routes] == sorted(
            (ROUTE_ID, OTHER_ROUTE_ID)
        )
        assert result.deliveries == (after.message_id,), "the revived row is work for the sender"

    _run(scenario())


def test_a_route_replaying_many_events_lists_the_outbox_once() -> None:
    """Widening N registered events must not cost N scans of the family that grows forever.

    The outbox is read on demand, and a backfilled route can match every event another route
    already registered. A lookup per event would make the pass quadratic in delivery history while
    it holds the space's registration lock, so one index per pass answers them all (§15).
    """
    harness = Harness()
    counter = _ListingCounter(harness.state)
    harness.registration = MissionInputRegistration(
        harness.committer,
        counter,
        harness.ledger,
        ids=lambda: next(harness.ids),
        clock=_now,
    )

    async def scenario() -> None:
        for _ in range(3):
            await harness.append(_event())
        await harness.seed(_task(), _attempt(), _route())
        await harness.register()
        assert len(await harness.outbox()) == 3

        # A second route replays all three, so every held input wants its pending send widened.
        await harness.seed(_route(route_id=OTHER_ROUTE_ID))
        counter.lists = 0
        result = await harness.register()

        assert len(result.deliveries) == 3, "each widened send is reported as work to do"
        assert counter.lists == 1, "one listing answers every widening in the pass"

    _run(scenario())


class _ListingCounter:
    """A ``StateReader`` proxy that counts how often one prefix is listed."""

    def __init__(self, inner: StateReader) -> None:
        self._inner = inner
        self.lists = 0

    async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
        if prefix == keys.OUTBOX_PREFIX:
            self.lists += 1
        return await self._inner.list(space, prefix=prefix)

    async def get(self, space: str, key: str) -> StateRecord | None:
        return await self._inner.get(space, key)

    async def version(self, space: str) -> int:
        return await self._inner.version(space)
