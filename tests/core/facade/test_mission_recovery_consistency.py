"""Recovery holds a task whose linked records disagree (#1518).

The #1477 architecture review asked for one model-free consistency check at recovery: a dispatch
status says how scheduling and the staged review went, a Worker record says which checkpoint and
transcript the next turn starts from, a MissionTask owns lifecycle/epoch/binding and a
MissionAttempt owns physical-attempt evidence. When they disagree, recovery must keep unknown
execution and locks, report what to inspect, and never turn "the dispatch is final" into "the
attempt stopped".

These tests seed already-committed records — some straight into a real SQLite file, then reopen
it, so the check runs on exactly what a restart would read — and assert the survey, the single
recovery commit, and the restart's Worker-review hand-over.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.common.mission_protocol import ExecutionCondition, TaskLifecycle
from ppma.core.commit import Committer
from ppma.core.facade import mission_recovery
from ppma.core.facade.mission_recovery import MissionRecovery, MissionSurvey
from ppma.core.facade.recovery import Recovery
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import MissionRecord, OutboxState, key_of
from ppma.core.workers.keys import worker_record_key
from ppma.core.workers.model import Partition, WorkerRecord, WorkerStatus
from ppma.storage.adapters.sqlite import SqliteEventLedger, SqliteStateStore
from ppma.storage.ports.read import CommitProvenance, StateRecord
from ppma.storage.ports.write import StateChange
from ppma_contracts.dispatches import DispatchStatus
from tests.core.facade.test_mission_recovery import (
    NOW,
    SPACE,
    _attempt,
    _binding,
    _control,
    _harness,
    _Ids,
    _lock,
    _outbox,
    _Seam,
    _task,
    _uid,
)

_AN_HOUR_AGO = NOW - timedelta(hours=1)
WORK = "code://repo/A/pull/1"
"""A Worker key is a work URI (or ``entry:<id>``), never a fixture label."""


def _provenance() -> CommitProvenance:
    return CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)


def _worker(running: str) -> WorkerRecord:
    return WorkerRecord(
        key=WORK,
        partition=Partition(space=SPACE, engine="codex"),
        status=WorkerStatus.RUNNING,
        running=running,
        watermark=1,
        created_at=NOW,
        last_input_at=NOW,
    )


async def _seed(
    state: SqliteStateStore,
    records: Sequence[MissionRecord],
    raw: Mapping[str, Mapping[str, Any]] | None = None,
) -> None:
    """Commit mission records and raw dispatch/Worker records as an authorized Core commit would."""
    changes = [
        StateChange(key=key_of(record), value=record.model_dump(mode="json")) for record in records
    ]
    changes.extend(StateChange(key=key, value=dict(value)) for key, value in (raw or {}).items())
    await state.commit(SPACE, changes, _provenance())


async def _restart(
    path: Path,
) -> tuple[MissionRecovery, SqliteStateStore, SqliteEventLedger, _Seam]:
    """Reopen the SQLite file exactly as a process restart would and wire recovery over it."""
    ledger = SqliteEventLedger(path, clock=lambda: NOW)
    state = SqliteStateStore(path, clock=lambda: NOW)
    seam = _Seam(Committer(ledger, state, clock=lambda: NOW))
    recovery = MissionRecovery(seam, state, seam, ids=_Ids(), clock=lambda: NOW)
    return recovery, state, ledger, seam


def _held_reasons(survey: MissionSurvey, task_id: str) -> tuple[str, ...]:
    prefix = f"{task_id}{mission_recovery.HELD_SEPARATOR}"
    return tuple(item[len(prefix) :] for item in survey.held if item.startswith(prefix))


def _inconsistent(survey: MissionSurvey, code: str) -> tuple[str, ...]:
    return tuple(item for item in survey.inconsistent if item.startswith(f"{code}:"))


@pytest.mark.anyio
async def test_a_live_execution_whose_bound_attempt_is_missing_is_held_and_reported() -> None:
    """The binding is the only record that names the attempt; without it recovery must not start."""
    task_id = _uid("task-unbound")
    attempt_id = _uid("attempt-unbound")
    recovery, _state, seam = await _harness(
        _task(
            task_id,
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.RUNNING,
            binding=_binding("attempt-unbound"),
        )
    )

    survey = await recovery.survey(SPACE)

    reasons = _held_reasons(survey, task_id)
    assert any("binding_attempt_missing" in reason for reason in reasons)
    assert any("inspect" in reason for reason in reasons)
    reported = _inconsistent(survey, "binding_attempt_missing")
    assert len(reported) == 1
    assert task_id in reported[0]
    assert attempt_id in reported[0]
    assert survey.resume == ()

    await recovery.resume(SPACE)
    assert seam.plans == [], "nothing may be committed from disagreeing records alone"


@pytest.mark.anyio
async def test_an_expired_task_whose_records_disagree_is_not_ended_and_keeps_its_lock() -> None:
    """The differential: the agreeing twin ends and releases, the disagreeing task holds."""
    agreeing = _uid("task-expiring-agreeing")
    disagreeing = _uid("task-expiring-disagreeing")
    recovery, state, seam = await _harness(
        _task(
            agreeing,
            lifecycle=TaskLifecycle.READY,
            execution=ExecutionCondition.STOPPED,
            binding=_binding("attempt-expiring-agreeing", status=ExecutionCondition.STOPPED),
        ),
        _attempt("attempt-expiring-agreeing", agreeing, ExecutionCondition.STOPPED),
        _task(
            disagreeing,
            lifecycle=TaskLifecycle.READY,
            execution=ExecutionCondition.STOPPED,
            binding=_binding("attempt-expiring-disagreeing", status=ExecutionCondition.STOPPED),
        ),
        _lock("code://repo/A/pull/agreeing", agreeing),
        _lock("code://repo/A/pull/disagreeing", disagreeing),
    )
    # The deadline is the only thing that separates the twins: both ran out an hour ago.
    for task_id in (agreeing, disagreeing):
        stored = await state.get(SPACE, keys.task_key(task_id))
        assert stored is not None
        expired = dict(stored.value)
        expired.update(deadline_at=_AN_HOUR_AGO.isoformat(), created_at=_AN_HOUR_AGO.isoformat())
        await state.commit(
            SPACE, [StateChange(key=keys.task_key(task_id), value=expired)], _provenance()
        )

    survey = await recovery.survey(SPACE)

    assert survey.ended == (agreeing,)
    assert disagreeing not in survey.ended
    assert any("binding_attempt_missing" in reason for reason in _held_reasons(survey, disagreeing))
    await recovery.resume(SPACE)

    assert seam.plans, "the agreeing twin still ends in the one recovery commit"
    survivor = await state.get(SPACE, keys.task_key(disagreeing))
    assert survivor is not None, "the disagreeing task is not ended"
    assert survivor.value["lifecycle"] == TaskLifecycle.READY.value
    assert (
        await state.get(SPACE, key_of(_lock("code://repo/A/pull/disagreeing", disagreeing)))
        is not None
    )
    assert await state.get(SPACE, key_of(_lock("code://repo/A/pull/agreeing", agreeing))) is None


@pytest.mark.anyio
async def test_a_restart_reports_a_binding_whose_attempt_never_reached_sqlite(
    tmp_path: Path,
) -> None:
    """Offline restart: a task committed without its attempt is held, not silently resumed."""
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-restart-missing")
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.RUNNING,
                execution=ExecutionCondition.RUNNING,
                binding=_binding("attempt-restart-missing"),
            )
        ],
    )
    await writer.close()

    recovery, state, ledger, seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        assert _inconsistent(survey, "binding_attempt_missing")
        assert any("binding_attempt_missing" in reason for reason in _held_reasons(survey, task_id))
        await recovery.resume(SPACE)
        assert seam.plans == []
        stored = await state.get(SPACE, keys.task_key(task_id))
        assert stored is not None
        assert stored.value["execution"] == ExecutionCondition.RUNNING.value, (
            "recovery invented no stop"
        )
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_restart_reports_a_binding_that_disagrees_with_its_attempt(
    tmp_path: Path,
) -> None:
    """Offline restart: both records exist, so the disagreement is reported as a mismatch."""
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-restart-mismatch")
    attempt = _attempt("attempt-restart-mismatch", task_id, ExecutionCondition.RUNNING)
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.RUNNING,
                execution=ExecutionCondition.RUNNING,
                binding=_binding("attempt-restart-mismatch").model_copy(
                    update={"dispatch_id": _uid("another-dispatch")}
                ),
            ),
            attempt,
        ],
        {
            "dispatches/" + attempt.dispatch_id: {
                "status": DispatchStatus.RUNNING.value,
                "mission_task_id": task_id,
            }
        },
    )
    await writer.close()

    recovery, state, ledger, seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        reported = _inconsistent(survey, "binding_mismatch")
        assert len(reported) == 1
        assert "dispatch" in reported[0]
        assert any("binding_mismatch" in reason for reason in _held_reasons(survey, task_id))
        await recovery.resume(SPACE)
        assert seam.plans == []
        stored = await state.get(SPACE, keys.task_key(task_id))
        assert stored is not None
        assert stored.value["execution"] == ExecutionCondition.RUNNING.value
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_restart_neither_ends_nor_settles_a_final_dispatch_whose_attempt_may_be_live(
    tmp_path: Path,
) -> None:
    """Offline restart: a final dispatch plus a running Worker is not evidence of a stop."""
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-restart-final")
    attempt = _attempt("attempt-restart-final", task_id, ExecutionCondition.RUNNING)
    worker = _worker(attempt.dispatch_id)
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.RUNNING,
                execution=ExecutionCondition.RUNNING,
                binding=_binding("attempt-restart-final"),
                deadline_at=_AN_HOUR_AGO,
            ).model_copy(update={"worker_key": WORK}),
            attempt,
        ],
        {
            "dispatches/" + attempt.dispatch_id: {
                "status": DispatchStatus.COMPLETED.value,
                "mission_task_id": task_id,
            },
            worker_record_key(worker.key): worker.model_dump(mode="json"),
        },
    )
    await writer.close()

    recovery, state, ledger, seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        assert _inconsistent(survey, "dispatch_final_attempt_live"), (
            "a final dispatch is not a stop"
        )
        assert _inconsistent(survey, "stale_worker"), "the Worker's review is still owed"
        assert any(
            "dispatch_final_attempt_live" in reason for reason in _held_reasons(survey, task_id)
        )

        owed = await Recovery(
            Committer(ledger, state, clock=lambda: NOW), state, ledger
        ).owed_worker_reviews(SPACE)
        assert owed == [], "a possibly live attempt keeps its Worker review for mission recovery"

        await recovery.resume(SPACE)
        assert seam.plans == [], "no stop is invented from the dispatch or the Worker"
        stored = await state.get(SPACE, keys.task_key(task_id))
        assert stored is not None
        assert stored.value["execution"] == ExecutionCondition.RUNNING.value
        assert stored.value["lifecycle"] == TaskLifecycle.RUNNING.value
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_settled_task_beside_a_live_attempt_keeps_its_worker_review(
    tmp_path: Path,
) -> None:
    """#2226 F1: the task's columns may say settled while its attempt is not; the attempt wins."""
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-restart-settled-columns")
    attempt = _attempt("attempt-restart-settled-columns", task_id, ExecutionCondition.RUNNING)
    worker = _worker(attempt.dispatch_id)
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.PAUSED,
                execution=ExecutionCondition.STOPPED,
                binding=_binding(
                    "attempt-restart-settled-columns", status=ExecutionCondition.STOPPED
                ),
            ).model_copy(update={"worker_key": WORK}),
            attempt,
        ],
        {
            "dispatches/" + attempt.dispatch_id: {
                "status": DispatchStatus.COMPLETED.value,
                "mission_task_id": task_id,
            },
            worker_record_key(worker.key): worker.model_dump(mode="json"),
        },
    )
    await writer.close()

    recovery, state, ledger, _seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        assert _inconsistent(survey, "dispatch_final_attempt_live"), (
            "a final dispatch beside a live attempt is a disagreement"
        )

        owed = await Recovery(
            Committer(ledger, state, clock=lambda: NOW), state, ledger
        ).owed_worker_reviews(SPACE)
        assert owed == [], "the attempt, not the task's settled columns, keeps its Worker review"
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_held_task_does_not_have_its_owed_start_delivered(tmp_path: Path) -> None:
    """#2226 F2: a disagreeing task's owed START is withheld, not only its resume."""
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-held-start")
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.READY,
                execution=ExecutionCondition.RUNNING,
                binding=_binding("attempt-held-start"),
                checkpoint_ref="cp-held-start",
            ),
            _control("control-held-start", "message-held-start", task_id=task_id),
            _outbox(
                "message-held-start",
                task_id=task_id,
                control_id="control-held-start",
                state=OutboxState.SENT,
                sent_at=NOW - timedelta(seconds=5),
            ),
        ],
    )
    await writer.close()

    recovery, state, ledger, seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        assert _inconsistent(survey, "binding_attempt_missing")
        assert survey.owed == (), "a start is never delivered for a task whose records disagree"

        await recovery.resume(SPACE)

        stored = await state.get(SPACE, keys.outbox_key("message-held-start"))
        assert stored is not None
        assert stored.value["state"] == OutboxState.BLOCKED.value
        assert "disagree" in stored.value["blocked_cause"]
        assert seam.plans, "the block is still one recovery commit"
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_restart_reports_an_attempt_whose_task_record_is_gone(tmp_path: Path) -> None:
    """#2226 F3: an orphan live attempt is surfaced instead of stalling its Worker silently."""
    path = tmp_path / "ppma.sqlite"
    orphan = _attempt(
        "attempt-restart-orphan", _uid("task-restart-orphan"), ExecutionCondition.RUNNING
    )
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [orphan],
        {
            "dispatches/" + orphan.dispatch_id: {
                "status": DispatchStatus.COMPLETED.value,
                "mission_task_id": orphan.task_id,
            }
        },
    )
    await writer.close()

    recovery, state, ledger, seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        reported = _inconsistent(survey, "attempt_task_missing")
        assert len(reported) == 1
        assert orphan.task_id in reported[0]
        assert orphan.attempt_id in reported[0]

        await recovery.resume(SPACE)
        assert seam.plans == [], "an orphan attempt names no task to resume or end"
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_settled_task_whose_bound_attempt_is_gone_keeps_its_worker_review(
    tmp_path: Path,
) -> None:
    """#2226 F1: the binding names an attempt nothing records; absence is not a stop."""
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-restart-bound-missing")
    dispatch_id = _uid("dispatch-attempt-restart-bound-missing")
    worker = _worker(dispatch_id)
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.PAUSED,
                execution=ExecutionCondition.STOPPED,
                binding=_binding(
                    "attempt-restart-bound-missing", status=ExecutionCondition.STOPPED
                ),
            ).model_copy(update={"worker_key": WORK}),
        ],
        {
            "dispatches/" + dispatch_id: {
                "status": DispatchStatus.COMPLETED.value,
                "mission_task_id": task_id,
            },
            worker_record_key(worker.key): worker.model_dump(mode="json"),
        },
    )
    await writer.close()

    recovery, state, ledger, _seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        assert _inconsistent(survey, "binding_attempt_missing")

        owed = await Recovery(
            Committer(ledger, state, clock=lambda: NOW), state, ledger
        ).owed_worker_reviews(SPACE)
        assert owed == [], "the missing attempt keeps the Worker's review for inspection"
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_revoked_task_whose_execution_may_still_run_keeps_its_worker_review(
    tmp_path: Path,
) -> None:
    """#2226 F4: revocation ends authorization, not execution; the review waits for the stop."""
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-restart-revoked-running")
    attempt = _attempt("attempt-restart-revoked-running", task_id, ExecutionCondition.RUNNING)
    worker = _worker(attempt.dispatch_id)
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.REVOKED,
                execution=ExecutionCondition.RUNNING,
                binding=_binding("attempt-restart-revoked-running"),
            ).model_copy(update={"worker_key": WORK}),
            attempt,
        ],
        {
            "dispatches/" + attempt.dispatch_id: {
                "status": DispatchStatus.COMPLETED.value,
                "mission_task_id": task_id,
            },
            worker_record_key(worker.key): worker.model_dump(mode="json"),
        },
    )
    await writer.close()

    recovery, state, ledger, _seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        assert _inconsistent(survey, "stale_worker"), "the survey reports the disagreement"

        owed = await Recovery(
            Committer(ledger, state, clock=lambda: NOW), state, ledger
        ).owed_worker_reviews(SPACE)
        assert owed == [], "a revoked task whose execution still runs keeps its Worker review"
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_an_orphan_live_attempt_withholds_its_owed_start(tmp_path: Path) -> None:
    """#2226 F5: a start is never delivered for a task whose readable record is gone."""
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-orphan-start")
    orphan = _attempt("attempt-orphan-start", task_id, ExecutionCondition.RUNNING)
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            orphan,
            _control("control-orphan-start", "message-orphan-start", task_id=task_id),
            _outbox(
                "message-orphan-start",
                task_id=task_id,
                control_id="control-orphan-start",
                state=OutboxState.SENT,
                sent_at=NOW - timedelta(seconds=5),
            ),
        ],
        {
            "dispatches/" + orphan.dispatch_id: {
                "status": DispatchStatus.COMPLETED.value,
                "mission_task_id": task_id,
            }
        },
    )
    await writer.close()

    recovery, state, ledger, _seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        assert _inconsistent(survey, "attempt_task_missing")
        assert survey.owed == (), "no start is delivered for a task only an orphan attempt names"

        await recovery.resume(SPACE)

        stored = await state.get(SPACE, keys.outbox_key("message-orphan-start"))
        assert stored is not None
        assert stored.value["state"] == OutboxState.BLOCKED.value
        assert stored.value["blocked_cause"] == mission_recovery.DISAGREEMENT_REASON
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_revoked_task_whose_bound_attempt_is_gone_keeps_its_worker_review(
    tmp_path: Path,
) -> None:
    """#2226 F6: revocation is exempt only for a *confirmed* stop, never for an unread record."""
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-restart-revoked-bound-missing")
    dispatch_id = _uid("dispatch-attempt-restart-revoked-bound-missing")
    worker = _worker(dispatch_id)
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.REVOKED,
                execution=ExecutionCondition.UNKNOWN,
                binding=_binding(
                    "attempt-restart-revoked-bound-missing",
                    status=ExecutionCondition.UNKNOWN,
                ),
            ).model_copy(update={"worker_key": WORK}),
        ],
        {
            "dispatches/" + dispatch_id: {
                "status": DispatchStatus.COMPLETED.value,
                "mission_task_id": task_id,
            },
            worker_record_key(worker.key): worker.model_dump(mode="json"),
        },
    )
    await writer.close()

    recovery, state, ledger, _seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        assert _inconsistent(survey, "binding_attempt_missing")

        owed = await Recovery(
            Committer(ledger, state, clock=lambda: NOW), state, ledger
        ).owed_worker_reviews(SPACE)
        assert owed == [], "a revoked task's unreadable attempt keeps the review for inspection"
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_task_whose_dispatch_record_is_gone_withholds_its_owed_start(
    tmp_path: Path,
) -> None:
    """#2226 F7: a start is not re-delivered while the attempt's dispatch cannot be read.

    The owed intent names another dispatch, so nothing explains the absence: the attempt may be
    running and the start that would run beside it is blocked with the reason instead.
    """
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-dispatch-gone-start")
    attempt = _attempt("attempt-dispatch-gone-start", task_id, ExecutionCondition.UNKNOWN)
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.RUNNING,
                execution=ExecutionCondition.UNKNOWN,
                binding=_binding("attempt-dispatch-gone-start", status=ExecutionCondition.UNKNOWN),
            ),
            attempt,
            _control("control-dispatch-gone-start", "message-dispatch-gone-start", task_id=task_id),
            _outbox(
                "message-dispatch-gone-start",
                task_id=task_id,
                control_id="control-dispatch-gone-start",
                dispatch_id=_uid("dispatch-attempt-older"),
                attempt_id=_uid("attempt-older"),
                state=OutboxState.SENT,
                sent_at=NOW - timedelta(seconds=5),
            ),
        ],
        {},
    )
    await writer.close()

    recovery, state, ledger, _seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        assert _inconsistent(survey, "dispatch_missing_attempt_live")
        assert survey.owed == (), "no start is delivered while the attempt's dispatch is unreadable"

        await recovery.resume(SPACE)

        stored = await state.get(SPACE, keys.outbox_key("message-dispatch-gone-start"))
        assert stored is not None
        assert stored.value["state"] == OutboxState.BLOCKED.value
        assert stored.value["blocked_cause"] == mission_recovery.DISAGREEMENT_REASON
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_start_whose_dispatch_record_does_not_exist_yet_is_still_delivered(
    tmp_path: Path,
) -> None:
    """#2226 F7: a start is only missing its dispatch record until its own intent goes out."""
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-starting-undelivered")
    attempt = _attempt("attempt-starting-undelivered", task_id, ExecutionCondition.STARTING)
    message_id = "message-starting-undelivered"
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.RUNNING,
                execution=ExecutionCondition.STARTING,
                binding=_binding(
                    "attempt-starting-undelivered", status=ExecutionCondition.STARTING
                ),
            ),
            attempt,
            _control("control-starting-undelivered", message_id, task_id=task_id),
            _outbox(
                message_id,
                task_id=task_id,
                control_id="control-starting-undelivered",
                dispatch_id=attempt.dispatch_id,
                attempt_id=attempt.attempt_id,
            ),
        ],
        {},
    )
    await writer.close()

    recovery, state, ledger, _seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        assert _inconsistent(survey, "dispatch_missing_attempt_live")
        assert survey.owed == (message_id,), "the start that creates the dispatch record still goes"

        await recovery.resume(SPACE)

        stored = await state.get(SPACE, keys.outbox_key(message_id))
        assert stored is not None
        assert stored.value["state"] == OutboxState.PENDING.value
        assert stored.value["blocked_cause"] is None
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_only_the_start_the_missing_dispatch_explains_is_delivered(tmp_path: Path) -> None:
    """#2226 F8: the exemption is the intent that creates the record, never the whole task."""
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-partly-explained")
    attempt = _attempt("attempt-partly-explained", task_id, ExecutionCondition.STARTING)
    explained = "message-a-explained"
    withheld = "message-b-other"
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.RUNNING,
                execution=ExecutionCondition.STARTING,
                binding=_binding("attempt-partly-explained", status=ExecutionCondition.STARTING),
            ),
            attempt,
            _control("control-partly-explained", explained, task_id=task_id),
            _outbox(
                explained,
                task_id=task_id,
                control_id="control-partly-explained",
                dispatch_id=attempt.dispatch_id,
                attempt_id=attempt.attempt_id,
            ),
            _control("control-partly-other", withheld, task_id=task_id),
            _outbox(
                withheld,
                task_id=task_id,
                control_id="control-partly-other",
                dispatch_id=_uid("dispatch-attempt-partly-other"),
                attempt_id=_uid("attempt-partly-other"),
            ),
        ],
        {},
    )
    await writer.close()

    recovery, state, ledger, _seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        assert _inconsistent(survey, "dispatch_missing_attempt_live")
        assert survey.owed == (explained,), "only the start the absence explains goes out"

        await recovery.resume(SPACE)

        other = await state.get(SPACE, keys.outbox_key(withheld))
        assert other is not None
        assert other.value["state"] == OutboxState.BLOCKED.value
        assert other.value["blocked_cause"] == mission_recovery.DISAGREEMENT_REASON
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_task_that_holds_withholds_the_start_its_missing_dispatch_explains(
    tmp_path: Path,
) -> None:
    """#2226 F11: the F8 exemption repairs a record set; it never starts a task that still holds.

    The same task also has a live attempt beside a final dispatch, so its records name a process
    the survey refuses to start anything for. Missing *that* dispatch is the absence the owed start
    explains; the task's own hold is not, and it must keep the start where it is.
    """
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-explained-but-held")
    explained = _attempt("attempt-explained-but-held", task_id, ExecutionCondition.STARTING)
    final = _attempt("attempt-explained-but-held-final", task_id, ExecutionCondition.RUNNING)
    message_id = "message-explained-but-held"
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.RUNNING,
                execution=ExecutionCondition.STARTING,
                binding=_binding("attempt-explained-but-held", status=ExecutionCondition.STARTING),
            ),
            explained,
            final,
            _control("control-explained-but-held", message_id, task_id=task_id),
            _outbox(
                message_id,
                task_id=task_id,
                control_id="control-explained-but-held",
                dispatch_id=explained.dispatch_id,
                attempt_id=explained.attempt_id,
            ),
        ],
        {
            "dispatches/" + final.dispatch_id: {
                "status": DispatchStatus.COMPLETED.value,
                "mission_task_id": task_id,
            }
        },
    )
    await writer.close()

    recovery, state, ledger, _seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        assert _inconsistent(survey, "dispatch_final_attempt_live"), "the task still holds"
        assert survey.owed == (), "a start is never delivered for a task that still holds"

        await recovery.resume(SPACE)

        stored = await state.get(SPACE, keys.outbox_key(message_id))
        assert stored is not None
        assert stored.value["state"] == OutboxState.BLOCKED.value
        assert stored.value["blocked_cause"] == mission_recovery.DISAGREEMENT_REASON
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_disagreement_blocked_start_is_re_armed_once_its_records_agree(
    tmp_path: Path,
) -> None:
    """#2226 F12: the hold a restart recorded is lifted when the records no longer disagree.

    ``blocked`` is not retryable in general, but this cause says only "inspect first": once the
    task's records agree again, leaving its start blocked would strand a mission nothing is
    inspecting. The deadline cause is untouched — that refusal outlives any repair.
    """
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-blocked-disagreement")
    message_id = "message-blocked-disagreement"
    deadline_task = _uid("task-blocked-deadline")
    deadline_message = "message-blocked-deadline"
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.PAUSED,
                execution=ExecutionCondition.STOPPED,
                binding=_binding("attempt-blocked-disagreement", status=ExecutionCondition.STOPPED),
                checkpoint_ref="cp-blocked-disagreement",
            ),
            _attempt("attempt-blocked-disagreement", task_id, ExecutionCondition.STOPPED),
            _control("control-blocked-disagreement", message_id, task_id=task_id),
            _outbox(
                message_id,
                task_id=task_id,
                control_id="control-blocked-disagreement",
                state=OutboxState.BLOCKED,
                blocked_cause=mission_recovery.DISAGREEMENT_REASON,
            ),
            _task(
                deadline_task,
                lifecycle=TaskLifecycle.PAUSED,
                execution=ExecutionCondition.STOPPED,
                binding=_binding("attempt-blocked-deadline", status=ExecutionCondition.STOPPED),
                checkpoint_ref="cp-blocked-deadline",
            ),
            _attempt("attempt-blocked-deadline", deadline_task, ExecutionCondition.STOPPED),
            _control("control-blocked-deadline", deadline_message, task_id=deadline_task),
            _outbox(
                deadline_message,
                task_id=deadline_task,
                control_id="control-blocked-deadline",
                state=OutboxState.BLOCKED,
                blocked_cause=mission_recovery.DEADLINE_REASON,
            ),
        ],
    )
    await writer.close()

    recovery, state, ledger, _seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        assert survey.inconsistent == (), "the records were repaired; nothing disagrees now"

        await recovery.resume(SPACE)

        stored = await state.get(SPACE, keys.outbox_key(message_id))
        assert stored is not None
        assert stored.value["state"] == OutboxState.PENDING.value, "the liftable hold is lifted"
        assert stored.value["next_due_at"] is not None, "and the start is due now"
        assert stored.value["blocked_cause"] is None

        still = await state.get(SPACE, keys.outbox_key(deadline_message))
        assert still is not None
        assert still.value["state"] == OutboxState.BLOCKED.value, (
            "a deadline refusal is not retried"
        )
        assert still.value["blocked_cause"] == mission_recovery.DEADLINE_REASON
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_retained_evidence_costs_no_dispatch_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """#2226 F15: a fenced attempt and a binding-only dispatch are never consulted, so never read.

    Recovery's cost must not grow with retained history: a revoked task's fenced attempt keeps its
    old evidence for reconciliation (ADR-0044), and a binding whose attempt record is gone is
    reported by the binding rule alone. Neither dispatch status can change a finding.
    """
    path = tmp_path / "ppma.sqlite"
    revoked = _uid("task-retained-read")
    binding_only = _uid("task-binding-only-read")
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                revoked,
                lifecycle=TaskLifecycle.REVOKED,
                execution=ExecutionCondition.UNKNOWN,
                binding=_binding("attempt-retained-read", status=ExecutionCondition.UNKNOWN),
            ),
            _attempt(
                "attempt-retained-read",
                revoked,
                ExecutionCondition.UNKNOWN,
                fenced=True,
            ),
            _task(
                binding_only,
                lifecycle=TaskLifecycle.RUNNING,
                execution=ExecutionCondition.RUNNING,
                binding=_binding("attempt-binding-only-read"),
            ),
        ],
    )
    await writer.close()

    reads: list[str] = []
    original = SqliteStateStore.get

    async def counting(self: SqliteStateStore, space: str, key: str) -> StateRecord | None:
        reads.append(key)
        return await original(self, space, key)

    monkeypatch.setattr(SqliteStateStore, "get", counting)

    recovery, state, ledger, _seam = await _restart(path)
    try:
        await recovery.survey(SPACE)
        assert [key for key in reads if key.startswith("dispatches/")] == [], (
            "no dispatch the check cannot consult is read"
        )
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_worker_running_a_final_dispatch_for_a_missing_task_is_reported(
    tmp_path: Path,
) -> None:
    """#2226 F16: no task record is left to keep a lock for, but the stalled review is surfaced."""
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-worker-orphan-read")
    dispatch_id = _uid("dispatch-worker-orphan-read")
    worker = _worker(dispatch_id)
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [],
        {
            "dispatches/" + dispatch_id: {
                "status": DispatchStatus.COMPLETED.value,
                "mission_task_id": task_id,
            },
            worker_record_key(worker.key): worker.model_dump(mode="json"),
        },
    )
    await writer.close()

    recovery, state, ledger, _seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        stale = _inconsistent(survey, "stale_worker")
        assert len(stale) == 1, "the review is reported even though its task record is gone"
        assert worker.key in stale[0]
        assert survey.held == (), "a missing task record already holds everything that names it"

        owed = await Recovery(
            Committer(ledger, state, clock=lambda: NOW), state, ledger
        ).owed_worker_reviews(SPACE)
        assert owed == [], "and recovery still refuses to settle that Worker"
    finally:
        await state.close()
        await ledger.close()


@pytest.mark.anyio
async def test_a_settled_dispatch_still_hands_its_worker_review_over(tmp_path: Path) -> None:
    """The guard is the attempt's liveness, not its dispatch: an ended attempt still settles."""
    path = tmp_path / "ppma.sqlite"
    task_id = _uid("task-restart-settled")
    attempt = _attempt("attempt-restart-settled", task_id, ExecutionCondition.STOPPED)
    worker = _worker(attempt.dispatch_id)
    writer = SqliteStateStore(path, clock=lambda: NOW)
    await _seed(
        writer,
        [
            _task(
                task_id,
                lifecycle=TaskLifecycle.PAUSED,
                execution=ExecutionCondition.STOPPED,
                binding=_binding("attempt-restart-settled", status=ExecutionCondition.STOPPED),
            ).model_copy(update={"worker_key": WORK}),
            attempt,
        ],
        {
            "dispatches/" + attempt.dispatch_id: {
                "status": DispatchStatus.COMPLETED.value,
                "mission_task_id": task_id,
            },
            worker_record_key(worker.key): worker.model_dump(mode="json"),
        },
    )
    await writer.close()

    recovery, state, ledger, _seam = await _restart(path)
    try:
        survey = await recovery.survey(SPACE)
        stale = _inconsistent(survey, "stale_worker")
        assert len(stale) == 1, "the owed review is still reported"
        assert not any("disagree" in reason for reason in _held_reasons(survey, task_id)), (
            "an ended attempt adds no consistency hold"
        )

        owed = await Recovery(
            Committer(ledger, state, clock=lambda: NOW), state, ledger
        ).owed_worker_reviews(SPACE)
        assert owed == [(WORK, attempt.dispatch_id)]
    finally:
        await state.close()
        await ledger.close()
