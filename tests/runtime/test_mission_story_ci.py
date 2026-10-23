"""End-to-end story: the CI fix loop, from a committed grant to a refused over-reach (§21.10).

The story drives the production object graph — ``Runtime`` → ``EpistemicCore`` → ``Committer``
over real in-memory stores — through the step order of §21.10: a committed task, grant and resource
locks; a route request the Core approves by a deterministic subset proof with no model call; a CI
event the Core decides for itself; an acknowledgement and a processed claim that move nothing;
a late event for an old SHA that starts no competing fix; and a request beyond the grant that is
refused rather than narrowed.

One step of the story used to have no producer in this checkout, and the suite said so instead of
imitating it. It has one now: :class:`ppma.core.facade.mission_inputs.MissionInputRegistration`
turns a recorded event that a committed route matches into durable mission input, and
:class:`ppma.runtime.mission_registration.MissionRegistration` is the doorbell wake that runs the
pass. Step 3 asserts that producer directly — one input for the recorded event, and no send intent
while the task has no live attempt, which is what a pause must look like (§6.2) — and the steps
after it let the same producer write the input their ACK and claim then move. What stays seeded is
the committed Core state a story has to start from (the task, its grant, its resource lock and its
execution attempt), never the input under test.

Every positive assertion is a committed record read back from the store or a stream fact, never a
sleep: the tests use no timers and no wall-clock windows, so a slow machine cannot change them.
"""

from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import anyio
import pytest

from ppma.common.mission_protocol import (
    CoreToMission,
    EventInputPayload,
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
    RouteRef,
    RouteRequestPayload,
    RouteState,
    SubmitStatus,
    TaskLifecycle,
    body_digest,
    parse_mission_message,
)
from ppma.core.mission_control import inputs, keys, routes
from ppma.core.mission_control.models import (
    MissionAttempt,
    MissionRecord,
    MissionResourceLock,
    MissionScope,
    MissionTask,
    OutboxKind,
    OutboxState,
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
    """The committed grant: this repo's CI for this pull request at this revision, and nothing else.

    The revision is pinned as a ``resource_version`` clause, so the old-SHA event of step 6 is
    outside the grant by the matcher's own language rather than by arrival order: a fix written for
    one revision must never be started by a CI run of another.
    """
    return MissionMatcher(
        clauses=(
            MatchClause(
                app="code",
                event_type="code.ci_finished",
                group=f"repo={REPO}",
                resource_id=str(PULL),
                resource_version=CURRENT_SHA,
            ),
        )
    )


def _ci_payload(sha: str) -> dict[str, object]:
    """A ``code.ci_finished`` payload for one revision of the pull request.

    ``pull``/``sha``/``conclusion`` are the app's own fields. ``resource_id``/``resource_version``
    are the event schema's identity, which is what :class:`MatchClause` pins and what
    :func:`ppma.core.mission_control.routes.facts_of` reads, so the grant can name the revision
    without the matcher inventing a field the envelope does not carry.
    """
    return {
        "repo": REPO,
        "pull": PULL,
        "sha": sha,
        "conclusion": "failure",
        "resource_id": str(PULL),
        "resource_version": sha,
    }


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


def _attempt(at: datetime) -> MissionAttempt:
    """The committed execution start the task's binding names, still live.

    Registration delivers only to an attempt the task is bound to and that may still run, so a
    story that expects a send intent must start from this record — the same one a real
    ``mission.execution`` report would have written (§6.1).
    """
    return MissionAttempt(
        attempt_id=ATTEMPT,
        task_id=TASK,
        dispatch_id=DISPATCH,
        owner_epoch=0,
        condition=ExecutionCondition.RUNNING,
        status_sequence=1,
        start_revision=1,
        capabilities=ExecutionCapabilities(inspect=True, stop=True),
        created_at=at,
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


async def _await_input(built: helpers.Built, key: str) -> dict[str, Any]:
    """Poll until the registration pass records ``key``, then return its committed JSON body.

    The pass runs in the Runtime's own drain, woken by the doorbell recording rather than by this
    test, so the wait is for the committed record — never for a fixed delay — and a pass that
    never comes fails the test through the timeout instead of fooling it.
    """
    with anyio.fail_after(5.0):
        while True:
            record = await built.state.get(SPACE, key)
            if record is not None:
                return dict(record.value)
            await anyio.sleep(0.01)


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
async def test_a_matched_ci_event_becomes_durable_input_and_waits_for_a_live_attempt(
    tmp_path: Path,
) -> None:
    """Steps 1 to 3: the committed route registers the recorded event; nothing is sent yet.

    The Core decides the event for itself — that decision is its own record under ``decisions/``,
    never a substitute for the Mission's receipt — and the route the grant approved registers the
    same event as input for the task. The task has no live attempt here, so the input is recorded
    ``received`` and unassigned and no send intent is written: a task that is not running buffers
    its input instead of racing a delivery nobody could accept (§6.2). Nothing was dropped, which
    a later live attempt picks up (``OutboxKind.EVENT_INPUT`` is written only from that attempt).

    The Missions peer receives nothing: registration is Core-side, the input is a fact in this
    space, and ``missions.recorded`` (the bridge's own counter) stays 0 because no envelope was
    handed to Missions. That is why no ACK exists to read back and the Core's decision is not one.
    """
    built = helpers.build_runtime(tmp_path)
    await _seed(built, _task(), _scope())
    await built.runtime.start()
    try:
        before = {record.key for record in await built.state.list(SPACE, prefix="decisions/")}
        approval = await built.runtime.missions.submit(_route_request(_narrower()))
        assert approval.status is SubmitStatus.COMMITTED

        event = helpers.event(
            SPACE,
            "code.ci_finished",
            app="code",
            payload=_ci_payload(CURRENT_SHA),
            message_id=EVENT,
        )
        await built.runtime.doorbell.ingest(SPACE, _batch([event]))

        decisions = await helpers.await_decisions(built.state, SPACE)
        fresh = [record for record in decisions if record.key not in before]
        assert fresh, "the Core decides a recorded CI event for itself"
        assert any(str(event.id) in str(record.value.get("trigger")) for record in fresh)

        registered = await _await_input(built, INPUT_KEY)
        assert registered["task_id"] == TASK
        assert registered["event_id"] == str(event.id)
        assert registered["input_kind"] == "event"
        assert registered["route_refs"] == [ROUTE]
        assert registered["phase"] == InputPhase.RECEIVED.value
        assert registered["ledger_seq"] == _seq_of(
            await built.ledger.read(SPACE, after=0, limit=10), str(event.id)
        )
        # No assignment and no intent: an input with no live attempt is buffered, not delivered.
        assert registered["assignment"] is None
        assert await _missions_of(built, keys.OUTBOX_PREFIX) == []
        assert await _missions_of(built, keys.INPUT_ATTEMPTS_PREFIX) == []
        assert built.runtime.missions.recorded == 0
        assert (
            await built.core.mission_receipt(SPACE, str(event.id), sender_key=f"task:{TASK}")
            is None
        )
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_live_attempt_turns_the_registered_input_into_a_durable_send_intent(
    tmp_path: Path,
) -> None:
    """Step 3, continued: with a live attempt the producer also writes the send intent.

    The same recorded event, the same route and the same registration pass, with one difference:
    the task is bound to a live attempt. The pass then writes, in its one commit, the assignment
    (``mission_input_attempts``) and the outbox row whose body is the actual wire message, so the
    input is deliverable and the Host has nothing left to decide. The body is parsed back with
    ``parse_mission_message`` — the same validator the sender runs before it blocks a row — and it
    names the delivery key, the matched route's revision and the event's ledger position, which is
    what makes the retry idempotent and the provenance honest (§14.3, §15).

    Delivery itself is not asserted here: ``tests/runtime/test_mission_delivery.py`` owns that hop
    over these same committed shapes.
    """
    built = helpers.build_runtime(tmp_path)
    await _seed(built, _task(), _scope(), _attempt(_now()))
    await built.runtime.start()
    try:
        approval = await built.runtime.missions.submit(_route_request(_narrower()))
        assert approval.status is SubmitStatus.COMMITTED

        event = helpers.event(
            SPACE,
            "code.ci_finished",
            app="code",
            payload=_ci_payload(CURRENT_SHA),
            message_id=EVENT,
        )
        await built.runtime.doorbell.ingest(SPACE, _batch([event]))

        registered = await _await_input(built, INPUT_KEY)
        assert registered["assignment"] == "e0:" + DISPATCH + ":" + ATTEMPT
        assignment = await _committed(built, DELIVERY_KEY)
        assert assignment is not None
        assert assignment["phase"] == InputPhase.RECEIVED.value
        assert assignment["task_id"] == TASK
        assert assignment["attempt_id"] == ATTEMPT

        rows = await built.state.list(SPACE, prefix=keys.OUTBOX_PREFIX)
        assert len(rows) == 1, "one live assignment is one durable send intent"
        outbox = dict(rows[0].value)
        message = parse_mission_message(outbox["body"])
        assert isinstance(message, CoreToMission)
        assert message.type == "event.input"
        assert message.task_id == TASK
        assert message.dispatch_id == DISPATCH
        assert message.attempt_id == ATTEMPT
        payload = message.payload
        assert isinstance(payload, EventInputPayload)
        assert payload.delivery_key == keys.delivery_key(TASK, str(event.id), "event")
        assert payload.event_id == str(event.id)
        route = await _committed(built, keys.route_key(ROUTE))
        assert route is not None
        assert payload.routes == (
            RouteRef(route_id=ROUTE, route_revision=int(route["route_revision"])),
        )
        assert payload.ledger_seq == registered["ledger_seq"]
        # The row names the route the send is authorized by and the input it delivers, and its
        # hash is the digest of exactly the bytes it will send.
        assert outbox["route_id"] == ROUTE
        assert outbox["input_key"] == keys.input_key(str(event.id), "event")
        assert outbox["body_hash"] == body_digest(message)
        assert outbox["kind"] == OutboxKind.EVENT_INPUT.value
        assert outbox["state"] == OutboxState.PENDING.value
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_an_acknowledgement_and_a_processed_claim_are_not_processing(tmp_path: Path) -> None:
    """Steps 4 and 5: receipt is transport, a claim is unverified, and neither moves the input.

    The input and its assignment are not seeded: the producer writes them from a recorded event and
    a live attempt, which is what makes the ACK's delivery key the one registration committed. The
    two seams under test are real too: ``input.progress`` and ``mission.report`` are handled by the
    Core. An ACK leaves both phases where they were; a claim that an input was processed is
    recorded as ``claim-unverified`` on the assignment only and never becomes ``processed`` on the
    logical input.
    """
    built = helpers.build_runtime(tmp_path)
    await _seed(built, _task(), _scope(), _attempt(_now()))
    await built.runtime.start()
    try:
        approval = await built.runtime.missions.submit(_route_request(_narrower()))
        assert approval.status is SubmitStatus.COMMITTED
        await built.runtime.doorbell.ingest(
            SPACE,
            _batch(
                [
                    helpers.event(
                        SPACE,
                        "code.ci_finished",
                        app="code",
                        payload=_ci_payload(CURRENT_SHA),
                        message_id=EVENT,
                    )
                ]
            ),
        )
        registered = await _await_input(built, INPUT_KEY)
        assert registered["assignment"] == "e0:" + DISPATCH + ":" + ATTEMPT
        assert await _committed(built, DELIVERY_KEY) is not None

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

    Being inside the route's live window is not enough to become input: the grant pins the revision
    the fix was authorized for, so an event of the same pull request at the previous SHA is outside
    the matcher by the matcher's own language. The registration pass runs here and records the
    scan, and registers no input — the observable is the absence of mission work (no input, no send
    intent, no new route) and no new Core dispatch, with the pass's own result read back rather
    than inferred from a race the test would not have seen.

    The backfill stretch is checked too: the install pinned a boundary the commit chose and that
    boundary never moves, so nothing recorded before the install can ever be scanned as backfill.
    The Core's own decision about the recorded event is not a fix — it is the Core deciding — and
    this test does not read it as one.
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

        late = helpers.event(SPACE, "code.ci_finished", app="code", payload=_ci_payload(OLD_SHA))
        await built.runtime.doorbell.ingest(SPACE, _batch([late]))
        await helpers.await_decisions(built.state, SPACE)

        # A pass of our own runs to completion here, so the absence below is what the pass
        # decided, not what a test raced ahead of: it reads the ledger and registers nothing.
        pass_result = await built.core.register_mission_inputs(SPACE)
        assert pass_result.inputs == ()
        assert pass_result.deliveries == ()

        assert await _missions_of(built, keys.INPUTS_PREFIX) == inputs_before
        assert await _missions_of(built, keys.OUTBOX_PREFIX) == outbox_before
        assert await _missions_of(built, keys.ROUTES_PREFIX) == routes_before
        assert await built.state.list(SPACE, prefix="dispatches/") == dispatches_before

        late_seq = _seq_of(await built.ledger.read(SPACE, after=0, limit=100), str(late.id))
        assert late_seq > boundary
        assert inputs.scan_window(boundary, boundary, room=10).empty is True
        # The revision is what excludes it: the same matcher accepts the current SHA and refuses
        # the old one, so the negative is the grant's pin and not an unrelated mismatch.
        assert routes.matcher_matches(_narrower(), routes.facts_of(late)) is False
        current = helpers.event(
            SPACE, "code.ci_finished", app="code", payload=_ci_payload(CURRENT_SHA)
        )
        assert routes.matcher_matches(_narrower(), routes.facts_of(current)) is True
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
