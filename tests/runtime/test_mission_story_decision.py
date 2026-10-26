"""Decision dependencies use committed ingestion evidence and wake the Commander once ready.

In-flight facts remain pending. Once ingested, their dependencies become satisfied. Requests
retain their original epoch/revision, question and permissions; resubmitting an old ID cannot
reauthorize it or turn a mission's claimed user answer into permission. Fake models only.
"""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from ppma.common.mission_protocol import (
    DecisionRequestPayload,
    ExecutionBinding,
    ExecutionCapabilities,
    ExecutionCondition,
    MatchClause,
    MissionMatcher,
    MissionToCore,
    PermissionRequest,
    RouteState,
    SubmitReceipt,
    SubmitStatus,
    TaskLifecycle,
)
from ppma.core.commander.wakes import WAKE_PREFIX
from ppma.core.facade.mission_messages import sender_key
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import (
    DecisionStatus,
    DependencyState,
    MissionDecisionRequest,
    MissionRecord,
    MissionRoute,
    MissionScope,
    MissionTask,
    parse_mission_record,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.hyper_agent.ports.errors import EngineUnavailableError
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch
from tests.runtime import helpers
from tests.runtime.manual_clock import START, ManualClock

SPACE = "me"
AT = START
"""The instant the manual clock starts at; a test moves it only to separate two deliveries."""

TASK = new_ulid()
DISPATCH = new_ulid()
ATTEMPT = new_ulid()
SCOPE = "scope-calendar"
ROUTE = "route-calendar"
REVISION = 3
OLD_EPOCH = 5
NEW_EPOCH = 6
NEW_REVISION = 4
FACT = "the standup moved to nine"
"""The one fact the story ingests, and then looks for on the surface."""
ACTION = "publish"
ABOUT = "calendar:primary"

CAPABILITIES = ExecutionCapabilities(inspect=True, stop=True)
MATCHER = MissionMatcher(clauses=(MatchClause(app="calendar", event_type="calendar.event"),))


def _task(*, owner_epoch: int = OLD_EPOCH, task_revision: int = REVISION) -> MissionTask:
    """The committed continuing task the request belongs to."""
    return MissionTask(
        task_id=TASK,
        space=SPACE,
        work_key="calendar://primary/2026-10-13",
        worker_key="worker-1",
        partition="calendar/primary",
        task_revision=task_revision,
        owner_epoch=owner_epoch,
        lifecycle=TaskLifecycle.RUNNING,
        execution=ExecutionCondition.RUNNING,
        binding=ExecutionBinding(
            dispatch_id=DISPATCH,
            attempt_id=ATTEMPT,
            status=ExecutionCondition.RUNNING,
            status_sequence=41,
            start_revision=REVISION,
            capabilities=CAPABILITIES,
        ),
        capabilities=CAPABILITIES,
        scope_ids=(SCOPE,),
        created_at=AT,
        updated_at=AT,
    )


def _scope() -> MissionScope:
    """The committed grant behind the task's routes."""
    return MissionScope(
        scope_id=SCOPE,
        task_id=TASK,
        owner_epoch=OLD_EPOCH,
        matcher=MATCHER,
        granted_decision_id=f"decision:{new_ulid()}",
        created_at=AT,
    )


def _route() -> MissionRoute:
    """The committed route that made the fact the task's business in the first place."""
    return MissionRoute(
        route_id=ROUTE,
        task_id=TASK,
        scope_id=SCOPE,
        owner_epoch=OLD_EPOCH,
        route_revision=REVISION,
        matcher=MATCHER,
        reason="watch the primary calendar",
        about=("about_me",),
        state=RouteState.ACTIVE,
        start_sequence=0,
        installed_at=AT,
        activated_at=AT,
        created_at=AT,
    )


def _decision(
    *,
    request_id: str,
    question: str = "may I publish the moved standup?",
    requires_commits: tuple[str, ...] = (),
    permission: PermissionRequest | None = None,
) -> DecisionRequestPayload:
    """One durable question, with whatever basis and permission the step under test needs."""
    return DecisionRequestPayload(
        request_id=request_id,
        question=question,
        reason="the task needs an answer before it can act",
        permission_request=permission,
        requires_commits=requires_commits,
    )


def _request(
    payload: DecisionRequestPayload,
    *,
    message_id: str | None = None,
    owner_epoch: int = OLD_EPOCH,
    task_revision: int = REVISION,
) -> MissionToCore:
    """A decision request is task-scoped, so it carries no execution pair."""
    return MissionToCore(
        message_id=message_id if message_id is not None else new_ulid(),
        space=SPACE,
        task_id=TASK,
        owner_epoch=owner_epoch,
        task_revision=task_revision,
        occurred_at=AT,
        type=payload.type,
        payload=payload,
    )


async def _seed(built: helpers.Built, *records: MissionRecord) -> None:
    """Commit records through the real ``Committer`` seam, the only way state ever changes."""
    assert built.committer is not None
    await built.committer.commit_mission(
        SPACE, MissionCommit(records=tuple(records)), trigger="test.seed"
    )


async def _state(built: helpers.Built) -> dict[str, dict[str, Any]]:
    """Every committed key in the space with its body, so one delivery's effect is exact."""
    return {record.key: dict(record.value) for record in await built.state.list(SPACE)}


async def _parsed(built: helpers.Built, key: str) -> MissionRecord:
    """One committed mission record, parsed by its own key prefix."""
    record = await built.state.get(SPACE, key)
    assert record is not None, f"no committed record at {key}"
    return parse_mission_record(key, record.value)


async def _request_record(built: helpers.Built, request_id: str) -> MissionDecisionRequest:
    """The one committed decision request under ``request_id``."""
    found = await _parsed(built, keys.decision_request_key(request_id))
    assert isinstance(found, MissionDecisionRequest)
    return found


async def _task_record(built: helpers.Built) -> MissionTask:
    """The committed task record."""
    found = await _parsed(built, keys.task_key(TASK))
    assert isinstance(found, MissionTask)
    return found


async def _mentions(built: helpers.Built, prefix: str, needle: str) -> tuple[str, ...]:
    """The keys under one prefix whose committed body names ``needle`` anywhere."""
    return tuple(
        record.key
        for record in await built.state.list(SPACE, prefix=prefix)
        if needle in str(record.value)
    )


async def _submit(built: helpers.Built, message: MissionToCore) -> SubmitReceipt:
    """Hand one message to the Core the way Missions does: through the real bridge and lane."""
    return await built.runtime.missions.submit(message)


def _receipt_key(message: MissionToCore) -> str:
    """The one key a message's own receipt is committed under."""
    return keys.receipt_key(sender_key(TASK), str(message.message_id))


@pytest.mark.anyio
async def test_a_request_arriving_during_ingestion_is_recorded_and_wakes_nothing(
    tmp_path: Path,
) -> None:
    """Steps 1-2: the request is durable while an ingest is parked, and nothing else moves.

    The ingest is parked inside its retry by an ``asyncio.Event``, not by a sleep, so "in flight"
    is a fact about the runtime rather than a guess about timing. The request that arrives then is
    answered ``recorded``: it names the ledger position being ingested, that position has committed
    no evidence yet, and the whole committed effect of the delivery is the request record and its
    receipt — no decision, no wake, no model call, and the parked ingest still parked.
    """
    clock = ManualClock()
    built = helpers.build_runtime(
        tmp_path,
        clock=clock.now,
        agent=helpers.fake_agent(
            {"ingest.extract": [EngineUnavailableError("offline"), helpers.extract_text]}
        ),
    )
    await _seed(built, _task(), _scope())
    waiting = asyncio.Event()
    release = asyncio.Event()

    async def park(delay: float) -> None:
        waiting.set()
        await release.wait()

    built.runtime._engine_sleep = park
    await built.runtime.start()
    try:
        fact = helpers.event(SPACE, "calendar.event", payload={"text": FACT})
        await built.runtime.doorbell.ingest(SPACE, MessageBatch(messages=[fact]))
        await asyncio.wait_for(waiting.wait(), 2)
        assert fact.id in {entry.message.id for entry in await built.core.unhandled(SPACE)}

        position = await built.ledger.head(SPACE)
        assert position > 0, "the event is recorded before the request can name it"
        ref = f"ledger:{position}"
        asks = len(built.agent.requests)
        before = await _state(built)
        decision = _decision(request_id=new_ulid(), requires_commits=(ref,))
        request = _request(decision, message_id=new_ulid())

        receipt = await _submit(built, request)

        assert receipt.status is SubmitStatus.RECORDED
        assert receipt.error is None
        recorded = await _request_record(built, decision.request_id)
        assert recorded.status is DecisionStatus.RECORDED
        assert recorded.blocked_reason == f"unmet dependencies: {ref}"
        assert recorded.requires_commits == (ref,)
        assert [(item.ref, item.state) for item in recorded.dependencies] == [
            (ref, DependencyState.PENDING)
        ]
        assert recorded.dependencies[0].resolved_at is None, "nothing verified it yet"
        assert recorded.wake_ref is None
        assert recorded.resolution_ref is None
        assert recorded.created_at == AT
        # The delivery's entire committed effect: the request and its own receipt.
        after = await _state(built)
        assert set(after) - set(before) == {
            keys.decision_request_key(recorded.request_id),
            _receipt_key(request),
        }
        assert {key for key in before if before[key] != after.get(key)} == set()
        assert len(built.agent.requests) == asks, "a decision request asks no model"
        assert await _mentions(built, "decisions/", recorded.request_id) == ()
        assert await _mentions(built, WAKE_PREFIX, recorded.request_id) == ()
        assert fact.id in {entry.message.id for entry in await built.core.unhandled(SPACE)}, (
            "recording a question does not unblock the ingest it is waiting on"
        )

        release.set()
        assert await built.runtime.settle(3)
        view = await built.views.memory_view(SPACE, "about_me")
        assert view is not None
        assert {statement.text for statement in view.statements} >= {FACT}
        # The fact the request waited for has committed, and the request is still exactly what it
        # was when it was recorded: nothing in this checkout turns a landed fact into a wake (see
        # the module docstring), so the second read is the same durable record.
        settled = await _request_record(built, recorded.request_id)
        assert settled.status is DecisionStatus.RECORDED
        assert settled.updated_at == recorded.updated_at
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_the_landed_fact_reaches_the_surface_and_the_basis_is_recomputed(
    tmp_path: Path,
) -> None:
    """Committed facts satisfy ledger dependencies and publish a correlated wake."""
    clock = ManualClock()
    built = helpers.build_runtime(tmp_path, clock=clock.now)
    await _seed(built, _task(), _scope())
    await built.runtime.start()
    try:
        empty = await built.ledger.head(SPACE)
        ref = f"ledger:{empty + 1}"
        decision = _decision(request_id=new_ulid(), requires_commits=(ref,))
        receipt = await _submit(built, _request(decision))

        assert receipt.status is SubmitStatus.RECORDED
        waiting = await _request_record(built, decision.request_id)
        assert waiting.dependencies[0].state is DependencyState.PENDING

        fact = helpers.event(SPACE, "calendar.event", payload={"text": FACT})
        await built.runtime.doorbell.ingest(SPACE, MessageBatch(messages=[fact]))
        assert await built.runtime.settle(3)

        landed = await built.ledger.get(SPACE, str(fact.id))
        assert landed is not None
        assert landed.seq == empty + 1, "the dependency named the position the fact took"
        view = await built.views.memory_view(SPACE, "about_me")
        assert view is not None
        assert {statement.text for statement in view.statements} >= {FACT}

        await clock.advance_seconds(60)
        later = await _submit(built, _request(decision, message_id=new_ulid()))

        assert later.status is SubmitStatus.COMMITTED
        again = await _request_record(built, waiting.request_id)
        assert again.created_at == waiting.created_at, "one request, one recorded identity"
        assert again.updated_at > waiting.updated_at, "the second delivery re-verified it"
        assert again.dependencies[0].state is DependencyState.SATISFIED
        assert again.status in (DecisionStatus.READY, DecisionStatus.RESOLVED)
        assert again.wake_ref is not None
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_moved_owner_epoch_or_revision_is_re_verified_rather_than_reused(
    tmp_path: Path,
) -> None:
    """An old request cannot be rebound to a newer owner or revision."""
    clock = ManualClock()
    built = helpers.build_runtime(tmp_path, clock=clock.now)
    await _seed(built, _task())
    await built.runtime.start()
    try:
        request_id = new_ulid()
        forged = "cassette:9"
        decision = _decision(request_id=request_id, requires_commits=(forged,))
        receipt = await _submit(built, _request(decision))

        assert receipt.status is SubmitStatus.RECORDED
        assert receipt.owner_epoch == OLD_EPOCH
        assert receipt.task_revision == REVISION
        before = await _request_record(built, request_id)
        assert before.status is DecisionStatus.BLOCKED
        assert before.dependencies[0].state is DependencyState.UNAVAILABLE
        assert before.dependencies[0].detail == "not a reference scheme Core owns"

        # The owner moves on and the task is revised between the two deliveries.
        await _seed(built, _task(owner_epoch=NEW_EPOCH, task_revision=NEW_REVISION))
        await clock.advance_seconds(60)
        later = await _submit(
            built,
            _request(
                decision,
                message_id=new_ulid(),
                owner_epoch=NEW_EPOCH,
                task_revision=NEW_REVISION,
            ),
        )

        assert later.status is SubmitStatus.REJECTED
        assert later.error is not None
        assert later.error.code.value == "stale_owner"
        assert later.owner_epoch is None
        assert later.task_revision is None
        after = await _request_record(built, request_id)
        assert after.created_at == before.created_at
        assert after.updated_at == before.updated_at
        assert after.dependencies[0].state is DependencyState.UNAVAILABLE
        assert after.status is DecisionStatus.BLOCKED
        # The durable basis belongs to the original owner.
        assert after.owner_epoch == OLD_EPOCH
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_user_do_it_binds_only_the_question_it_answered(tmp_path: Path) -> None:
    """Mission resubmission cannot supply a claimed user answer or widen permission."""
    clock = ManualClock()
    built = helpers.build_runtime(tmp_path, clock=clock.now)
    await _seed(built, _task(), _scope(), _route())
    await built.runtime.start()
    try:
        request_id = new_ulid()
        permission = PermissionRequest(
            about=ABOUT, action=ACTION, resource_refs=(ABOUT, "calendar:secondary")
        )
        decision = _decision(request_id=request_id, permission=permission)
        receipt = await _submit(built, _request(decision))

        assert receipt.status is SubmitStatus.COMMITTED
        assert receipt.owner_epoch == OLD_EPOCH
        asked = await _request_record(built, request_id)
        assert asked.status in (DecisionStatus.READY, DecisionStatus.RESOLVED)
        assert asked.wake_ref is not None
        assert asked.permission_request == permission
        assert asked.dependencies == ()
        before = await _state(built)

        await clock.advance_seconds(60)
        answer = f"user:{new_ulid()}"
        answered_request = _request(
            _decision(
                request_id=request_id,
                permission=permission.model_copy(update={"user_answer_ref": answer}),
            ),
            message_id=new_ulid(),
        )
        answered = await _submit(built, answered_request)

        assert answered.status is SubmitStatus.REJECTED
        assert answered.error is not None
        assert answered.error.code.value == "idempotency_conflict"
        settled = await _request_record(built, request_id)
        assert settled.created_at == asked.created_at, "the user answered the same question"
        assert settled.updated_at == asked.updated_at
        assert settled.permission_request is not None
        assert settled.permission_request.user_answer_ref is None
        assert settled.permission_request.about == ABOUT
        assert settled.permission_request.action == ACTION
        assert settled.permission_request.resource_refs == permission.resource_refs
        assert settled.status in (DecisionStatus.READY, DecisionStatus.RESOLVED)
        # Nothing widened: the delivery's whole committed effect is the request and its receipt.
        after = await _state(built)
        assert set(after) - set(before) == {_receipt_key(answered_request)}
        assert {key for key in before if before[key] != after.get(key)} <= {
            keys.decision_request_key(request_id)
        }
        task = await _task_record(built)
        assert task.owner_epoch == OLD_EPOCH
        assert task.task_revision == REVISION
        assert task.lifecycle is TaskLifecycle.RUNNING

        # A second, differently worded question inherits neither the answer nor the permission.
        await clock.advance_seconds(60)
        other = _decision(request_id=new_ulid(), question="may I also publish next week's standup?")
        assert (await _submit(built, _request(other))).status is SubmitStatus.COMMITTED
        separate = await _request_record(built, other.request_id)
        assert separate.request_id != request_id
        assert separate.permission_request is None
        assert separate.wake_ref is not None
        assert separate.created_at > settled.created_at
    finally:
        await built.runtime.stop()
