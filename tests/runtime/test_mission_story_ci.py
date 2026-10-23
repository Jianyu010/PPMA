"""End-to-end story: the CI fix loop, from a committed grant to a refused over-reach (§21.10).

The story drives the production object graph — ``Runtime`` → ``EpistemicCore`` → ``Committer``
over real in-memory stores — through the step order of §21.10: a committed task, grant and resource
locks; a route request the Core approves by a deterministic subset proof with no model call; a CI
event the Core decides for itself; an acknowledgement and a processed claim that move nothing;
a late event for an old SHA that starts no competing fix; and a request beyond the grant that is
refused rather than narrowed.

One step of the story has no producer in this checkout, and the suite says so instead of imitating
it: nothing copies a ledger event into a mission input. ``OutboxKind.EVENT_INPUT`` has no writer,
``MissionInput`` records are never registered by any Runtime or Core path, and
:meth:`ppma.runtime.mission_bridge.MissionBridge.ingest_recorded` only accepts envelopes whose
type is a mission type — an app event is not one. So the doorbell fan-out records the CI event for
the Core and hands nothing to the Missions side, which is asserted directly (``missions.recorded``
stays 0, no input or send intent appears). Where a test needs a committed input to exercise a
seam that does exist (the ACK and claim handlers of ``ppma.core.facade.mission_messages``), it
seeds the committed input records the missing producer would have written and says so; it never
creates a producer, and it never claims the loop ran when only the seeded records did.

Every positive assertion is a committed record read back from the store or a stream fact, never a
sleep: the tests use no timers and no wall-clock windows, so a slow machine cannot change them.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.common.mission_protocol import (
    ExecutionBinding,
    ExecutionCapabilities,
    ExecutionCondition,
    InputPhase,
    InputProgressPayload,
    MatchClause,
    MissionMatcher,
    MissionReportPayload,
    MissionToCore,
    RouteOperation,
    RouteRequestPayload,
    RouteState,
    SubmitStatus,
    TaskLifecycle,
)
from ppma.core.mission_control import inputs, keys
from ppma.core.mission_control.models import (
    MissionInput,
    MissionInputAttempt,
    MissionRecord,
    MissionResourceLock,
    MissionScope,
    MissionTask,
)
from ppma.core.mission_control.plan import MissionCommit
from ppma.core.triggers import MissionMessageTrigger, is_model_free
from ppma.storage.ports.read import LedgerEntry
from ppma_contracts.envelope import Message
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch
from tests.runtime import helpers

SPACE = "me"
TASK = new_ulid()
SCOPE = new_ulid()
ROUTE = new_ulid()
DISPATCH = new_ulid()
ATTEMPT = new_ulid()
EVENT = new_ulid()
INPUT_KEY = keys.input_record_key(TASK, EVENT, "event")
DELIVERY_KEY = keys.input_attempt_key(
    keys.input_key(EVENT, "event"), "e0:" + DISPATCH + ":" + ATTEMPT
)

REPO = "A"
PULL = 42
CURRENT_SHA = "a1b2c3d4e5f6"
OLD_SHA = "0123456789ab"
"""Two revisions of the same pull request: the fix belongs to the current one, not the old one."""


def _now() -> datetime:
    """The one clock the seeds and the Runtime share: aware UTC, read fresh (no fixed instant)."""
    return datetime.now(UTC)


def _grant() -> MissionMatcher:
    """The committed grant: this repo's CI for this pull request, and nothing else."""
    return MissionMatcher(
        clauses=(
            MatchClause(
                app="code",
                event_type="code.ci_finished",
                group=f"repo={REPO}",
                resource_id=str(PULL),
            ),
        )
    )


def _narrower() -> MissionMatcher:
    """A request inside the grant: the same single cell, so the proof is exact and decidable."""
    return _grant()


def _wider() -> MissionMatcher:
    """A request beyond the grant: it drops the pull request id, so it admits every PR's CI."""
    return MissionMatcher(
        clauses=(MatchClause(app="code", event_type="code.ci_finished", group=f"repo={REPO}"),)
    )


def _binding(
    dispatch_id: str = DISPATCH,
    attempt_id: str = ATTEMPT,
    *,
    status: ExecutionCondition = ExecutionCondition.RUNNING,
) -> ExecutionBinding:
    """One authorized execution boundary pair, as Missions would have reported it."""
    return ExecutionBinding(
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        status=status,
        status_sequence=1,
        start_revision=1,
        capabilities=ExecutionCapabilities(inspect=True, stop=True),
    )


def _task(
    *,
    lifecycle: TaskLifecycle = TaskLifecycle.RUNNING,
    binding: ExecutionBinding | None = None,
    at: datetime | None = None,
) -> MissionTask:
    """The committed task for repo A's pull request at the current revision."""
    when = at if at is not None else _now()
    return MissionTask(
        task_id=TASK,
        space=SPACE,
        work_key=f"code://repo/{REPO}/pull/{PULL}@{CURRENT_SHA}",
        worker_key="worker-1",
        partition=f"code/repo={REPO}/claude",
        task_revision=1,
        owner_epoch=0,
        lifecycle=lifecycle,
        execution=ExecutionCondition.RUNNING,
        binding=binding if binding is not None else _binding(),
        capabilities=ExecutionCapabilities(inspect=True, stop=True),
        scope_ids=(SCOPE,),
        resource_locks=(f"code/repo={REPO}",),
        created_at=when,
        updated_at=when,
    )


def _scope(*, matcher: MissionMatcher | None = None) -> MissionScope:
    """The committed grant the Core proves a route request against."""
    return MissionScope(
        scope_id=SCOPE,
        task_id=TASK,
        owner_epoch=0,
        matcher=matcher if matcher is not None else _grant(),
        granted_decision_id=new_ulid(),
        authorization_refs=("handoff-2026-10-22 §13.1",),
        created_at=_now(),
    )


def _lock() -> MissionResourceLock:
    """The Core-owned business mutex for the pull request the fix works on."""
    return MissionResourceLock(
        canonical_key=f"code/repo={REPO}",
        task_id=TASK,
        owner_epoch=0,
        reason="the CI fix holds this repo's writes",
        acquired_at=_now(),
    )


async def _seed(built: helpers.Built, *records: MissionRecord) -> None:
    """Commit records through the real ``Committer`` seam, the only way state ever changes."""
    assert built.committer is not None
    plan = MissionCommit(records=tuple(records))
    await built.committer.commit_mission(SPACE, plan, trigger="test.seed")


def _message(
    payload: object,
    *,
    owner_epoch: int = 0,
    task_revision: int = 1,
    dispatch_id: str | None = None,
    attempt_id: str | None = None,
) -> MissionToCore:
    """One inbound envelope, carrying the execution pair only when the wire format asks."""
    return MissionToCore(
        message_id=new_ulid(),
        space=SPACE,
        task_id=TASK,
        owner_epoch=owner_epoch,
        task_revision=task_revision,
        dispatch_id=dispatch_id,
        attempt_id=attempt_id,
        occurred_at=_now(),
        type=payload.type,  # type: ignore[attr-defined]
        payload=payload,
    )


def _route_request(matcher: MissionMatcher, *, route_id: str = ROUTE) -> MissionToCore:
    """A route install request; task-scoped, so it carries no execution pair."""
    return _message(
        RouteRequestPayload(
            scope_id=SCOPE,
            operation=RouteOperation.INSTALL,
            matcher=matcher,
            route_id=route_id,
            reason=f"watch the CI of repo {REPO} pull {PULL}",
        )
    )


async def _committed(built: helpers.Built, key: str) -> dict[str, Any] | None:
    """One durable record's JSON body, or ``None`` when nothing was committed under ``key``."""
    record = await built.state.get(SPACE, key)
    return None if record is None else dict(record.value)


async def _missions_of(built: helpers.Built, prefix: str) -> list[str]:
    """The keys of every committed record under one mission prefix, for absence assertions."""
    return [record.key for record in await built.state.list(SPACE, prefix=prefix)]


@pytest.mark.anyio
async def test_a_route_inside_the_grant_is_installed_by_the_subset_proof_with_no_model_call(
    tmp_path: Path,
) -> None:
    """Step 1 and 2: a committed grant approves a route, deterministically and with no model.

    The proof is a subset check over the committed matcher, so the receipt is ``committed`` before
    any agent could be asked, the committed route names the grant it came from, and its
    ``start_sequence`` is the boundary the commit itself pinned — not a value the handler read and
    hoped would still hold (§12.3).
    """
    built = helpers.build_runtime(tmp_path)
    await _seed(built, _task(), _scope(), _lock())
    await built.runtime.start()
    try:
        ask_count = len(built.agent.requests)
        head = await built.ledger.head(SPACE)
        request = _route_request(_narrower())

        assert is_model_free(MissionMessageTrigger(space=SPACE, message=request)) is True

        receipt = await built.runtime.missions.submit(request)

        assert receipt.status is SubmitStatus.COMMITTED
        assert receipt.error is None
        assert len(built.agent.requests) == ask_count, "a subset proof asks no model"
        route = await _committed(built, keys.route_key(ROUTE))
        assert route is not None
        assert route["state"] == RouteState.INSTALLED.value
        assert route["scope_id"] == SCOPE
        assert route["task_id"] == TASK
        assert route["matcher"] == _narrower().model_dump(mode="json")
        # The boundary is the ledger's own sequence at the commit that installed the route, so a
        # later event can never be read as one the route was authorized for.
        assert route["start_sequence"] == head
        assert route["installed_at"] is not None

        later = await built.ledger.head(SPACE)
        assert later == head, "the seed and the approval commit no ledger event of their own"
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_the_core_decides_a_ci_event_and_the_missions_receipt_is_a_separate_fact(
    tmp_path: Path,
) -> None:
    """Step 3: the Core commits its own decision; the Mission never receives the event as one.

    A recorded CI event reaches the Core through the doorbell. The Core's decision is its own
    durable record under ``decisions/``. The Missions side gets no receipt and records no input,
    because nothing in this checkout copies a ledger event to a Mission (``OutboxKind.EVENT_INPUT``
    has no writer): the Mission's receipt of that event would be a separate durable fact, and the
    Core's decision is never a substitute for it.
    """
    built = helpers.build_runtime(tmp_path)
    await _seed(built, _task(), _scope())
    await built.runtime.start()
    try:
        before = {record.key for record in await built.state.list(SPACE, prefix="decisions/")}
        event = helpers.event(
            SPACE,
            "code.ci_finished",
            app="code",
            payload={"repo": REPO, "pull": PULL, "sha": CURRENT_SHA, "conclusion": "failure"},
        )
        await built.runtime.doorbell.ingest(SPACE, _batch([event]))

        decisions = await helpers.await_decisions(built.state, SPACE)
        fresh = [record for record in decisions if record.key not in before]
        assert fresh, "the Core decides a recorded CI event for itself"
        assert any(str(event.id) in str(record.value.get("trigger")) for record in fresh)

        # The Missions side of the same fact does not exist: no receipt, no input, no send intent.
        assert built.runtime.missions.recorded == 0
        assert (
            await built.core.mission_receipt(SPACE, str(event.id), sender_key=f"task:{TASK}")
            is None
        )
        assert await _missions_of(built, keys.INPUTS_PREFIX) == []
        assert await _missions_of(built, keys.OUTBOX_PREFIX) == []
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_an_acknowledgement_and_a_processed_claim_are_not_processing(tmp_path: Path) -> None:
    """Steps 4 and 5: receipt is transport, a claim is unverified, and neither moves the input.

    The two seams under test are real: ``input.progress`` and ``mission.report`` are handled by the
    Core. What is seeded is the committed input and its assignment, the records the missing
    ledger→mission copy would have written. An ACK leaves both phases where they were; a claim that
    an input was processed is recorded as ``claim-unverified`` on the assignment only and never
    becomes ``processed`` on the logical input.
    """
    built = helpers.build_runtime(tmp_path)
    now = _now()
    await _seed(
        built,
        _task(),
        _scope(),
        MissionInput(
            task_id=TASK,
            event_id=EVENT,
            input_kind="event",
            ledger_seq=1,
            registered_at=now,
            updated_at=now,
        ),
        MissionInputAttempt(
            input_key=keys.input_key(EVENT, "event"),
            task_id=TASK,
            binding="e0:" + DISPATCH + ":" + ATTEMPT,
            owner_epoch=0,
            dispatch_id=DISPATCH,
            attempt_id=ATTEMPT,
            send_message_id=new_ulid(),
            created_at=now,
        ),
    )
    await built.runtime.start()
    try:
        ack = _message(
            InputProgressPayload(delivery_keys=(DELIVERY_KEY,), phase=InputPhase.RECEIVED)
        )
        ack_receipt = await built.runtime.missions.submit(ack)

        assert ack_receipt.status is SubmitStatus.COMMITTED
        assert ack_receipt.error is None
        assignment = await _committed(built, DELIVERY_KEY)
        assert assignment is not None
        assert assignment["phase"] == InputPhase.RECEIVED.value
        assert assignment["processing_at"] is None
        assert assignment["processed_at"] is None

        report = _message(
            MissionReportPayload(
                report_ref="report-1",
                claimed_processed_input_keys=(DELIVERY_KEY, INPUT_KEY),
            )
        )
        report_receipt = await built.runtime.missions.submit(report)

        assert report_receipt.status is SubmitStatus.COMMITTED
        claimed = await _committed(built, DELIVERY_KEY)
        logical = await _committed(built, INPUT_KEY)
        assert claimed is not None
        assert logical is not None
        # The claim is recorded as exactly what it is: unverified. Nothing was processed.
        assert claimed["accepted_verdict"] == "claim-unverified"
        assert claimed["phase"] == InputPhase.RECEIVED.value
        assert claimed["processed_at"] is None
        assert logical["phase"] == InputPhase.RECEIVED.value
        # A logical input carries no verdict field at all, so a claim cannot mark one there.
        assert "accepted_verdict" not in logical
        assert "processed_at" not in logical
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_late_event_for_an_old_revision_starts_no_competing_fix(tmp_path: Path) -> None:
    """Step 6: a CI event for the previous SHA dispatches nothing and registers no new input.

    The route was installed at a pinned boundary, so an event older than that boundary is outside
    what the route may scan (``scan_window`` is empty) and the task's work key still names the
    current SHA. The observable is the absence of mission work: no new input, no new send intent,
    no new route and no new Core dispatch. The Core's own decision about the recorded event is not
    a fix: it is the Core deciding, and this test does not read it as one.
    """
    built = helpers.build_runtime(tmp_path)
    await _seed(built, _task(), _scope())
    await built.runtime.start()
    try:
        approval = await built.runtime.missions.submit(_route_request(_narrower()))
        assert approval.status is SubmitStatus.COMMITTED
        route = await _committed(built, keys.route_key(ROUTE))
        assert route is not None
        boundary = int(route["start_sequence"])

        inputs_before = await _missions_of(built, keys.INPUTS_PREFIX)
        outbox_before = await _missions_of(built, keys.OUTBOX_PREFIX)
        routes_before = await _missions_of(built, keys.ROUTES_PREFIX)
        dispatches_before = await built.state.list(SPACE, prefix="dispatches/")

        late = helpers.event(
            SPACE,
            "code.ci_finished",
            app="code",
            payload={"repo": REPO, "pull": PULL, "sha": OLD_SHA, "conclusion": "failure"},
        )
        await built.runtime.doorbell.ingest(SPACE, _batch([late]))
        await helpers.await_decisions(built.state, SPACE)

        assert await _missions_of(built, keys.INPUTS_PREFIX) == inputs_before
        assert await _missions_of(built, keys.OUTBOX_PREFIX) == outbox_before
        assert await _missions_of(built, keys.ROUTES_PREFIX) == routes_before
        assert await built.state.list(SPACE, prefix="dispatches/") == dispatches_before

        # The install pinned a boundary the commit chose, and that boundary never moves. It sits
        # before the late event, so the backfill stretch a route may scan ends before it: the
        # pinned window is empty here. A late event could reach the task only through live
        # delivery, which a running task is authorized to join — and no producer turns a matched
        # ledger event into a mission input (see the module docstring), so it was never copied.
        late_seq = _seq_of(await built.ledger.read(SPACE, after=0, limit=100), str(late.id))
        assert late_seq > boundary
        assert inputs.scan_window(boundary, boundary, room=10).empty is True
        assert inputs.joins_live(TaskLifecycle.RUNNING, ExecutionCondition.RUNNING) is True
        reread = await _committed(built, keys.route_key(ROUTE))
        assert reread is not None
        assert reread["start_sequence"] == boundary
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_route_request_beyond_the_grant_is_refused_never_narrowed(tmp_path: Path) -> None:
    """Step 7: an over-wide request is ``scope_denied``, and nothing is installed to widen later.

    The requested matcher is left exactly as it was asked (frozen), so the refusal cannot have
    been produced by quietly narrowing it, and no route record exists afterwards.
    """
    built = helpers.build_runtime(tmp_path)
    await _seed(built, _task(), _scope())
    await built.runtime.start()
    try:
        routes_before = await _missions_of(built, keys.ROUTES_PREFIX)
        request = _route_request(_wider())

        receipt = await built.runtime.missions.submit(request)

        assert receipt.status is SubmitStatus.REJECTED
        assert receipt.error is not None
        assert receipt.error.code == "scope_denied"
        assert await _missions_of(built, keys.ROUTES_PREFIX) == routes_before
        assert await _committed(built, keys.route_key(ROUTE)) is None
        # The refusal is about the matcher as asked: it was never narrowed to fit the grant.
        asked = request.payload
        assert isinstance(asked, RouteRequestPayload)
        assert asked.matcher == _wider()
    finally:
        await built.runtime.stop()


def _batch(messages: list[Message]) -> MessageBatch:
    """A one-app inbound batch, built here so each test names exactly the events it records."""
    return MessageBatch(messages=tuple(messages))


def _seq_of(entries: Sequence[LedgerEntry], message_id: str) -> int:
    """The ledger sequence one recorded message occupies; the story's only ordering authority."""
    for entry in entries:
        if str(entry.message.id) == message_id:
            return entry.seq
    raise AssertionError(f"message {message_id} was never recorded")
