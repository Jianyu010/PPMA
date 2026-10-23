"""Revocation targets an old epoch without restoring that epoch's authorization (#1152)."""

import asyncio
from pathlib import Path

import pytest

from ppma.missions.execution import (
    ExecutionState,
    StopAcknowledgement,
    StopDisposition,
    StopRequest,
)
from ppma.missions.task_manager import (
    ControlOperation,
    ControlResultKind,
    InputDisposition,
    TaskControl,
    TaskControlResult,
    TaskInput,
    TaskLifecycle,
    TaskManager,
    TaskSnapshot,
)
from tests.missions.test_task_manager import FakeExecution, _binding


async def _report(_: TaskControlResult) -> None:
    pass


def _manager(execution: FakeExecution) -> TaskManager:
    manager = TaskManager(execution, report=_report, stop_max_inspections=1)
    manager.apply_snapshot(TaskSnapshot("me", "T", 1, 5, TaskLifecycle.RUNNING, "D1", "A1"))
    return manager


def _revoke(revision: int = 2, epoch: int = 5) -> TaskControl:
    return TaskControl(
        "revoke-5",
        ControlOperation.REVOKE,
        "me",
        "T",
        revision,
        epoch,
        commit_ref="commit:revoke-5",
    )


def test_revoke_after_epoch_advance_stops_old_attempt_and_reports_fenced_epoch() -> None:
    async def scenario() -> None:
        execution = FakeExecution((ExecutionState.STOPPED,))
        manager = _manager(execution)
        manager.apply_snapshot(TaskSnapshot("me", "T", 2, 6, TaskLifecycle.REVOKED))
        result = await manager.handle(_revoke())
        assert result.kind is ControlResultKind.STOPPED
        assert result.owner_epoch == 5
        assert result.dispatch_id is None
        assert result.attempt_id is None
        assert [request.attempt_id for request in execution.stops] == ["A1"]
        assert result.attempt_dispositions[0].owner_epoch == 5
        assert result.attempt_dispositions[0].confirmation.confirmed
        snapshot = manager.snapshot("me", "T")
        assert snapshot is not None
        assert snapshot.owner_epoch == 6

    asyncio.run(scenario())


def test_delayed_revoke_does_not_stop_a_new_epoch_attempt() -> None:
    async def scenario() -> None:
        execution = FakeExecution((ExecutionState.STOPPED,))
        manager = _manager(execution)
        manager.apply_snapshot(TaskSnapshot("me", "T", 3, 6, TaskLifecycle.RUNNING, "D2", "A2"))
        result = await manager.handle(_revoke(revision=2))
        assert result.kind is ControlResultKind.STOPPED
        assert [request.attempt_id for request in execution.stops] == ["A1"]
        assert [item.attempt_id for item in result.attempt_dispositions] == ["A1"]

    asyncio.run(scenario())


def test_late_old_epoch_control_and_input_stay_rejected() -> None:
    async def scenario() -> None:
        execution = FakeExecution((ExecutionState.STOPPED,))
        manager = _manager(execution)
        current = TaskSnapshot("me", "T", 2, 6, TaskLifecycle.REVOKED)
        manager.apply_snapshot(current)
        await manager.handle(_revoke())
        before = len(execution.stops)
        stale = TaskControl(
            "old-pause",
            ControlOperation.PAUSE,
            "me",
            "T",
            2,
            5,
            target_dispatch_id="D1",
            target_attempt_id="A1",
        )
        assert (await manager.handle(stale)).kind is ControlResultKind.STALE
        old_input = TaskInput("T", 5, "E1", 20, "observation", "ref:E1", "D1", "A1")
        assert (
            await manager.deliver_input("me", old_input)
        ).disposition is InputDisposition.REJECTED
        assert not manager.apply_snapshot(
            TaskSnapshot("me", "T", 3, 5, TaskLifecycle.RUNNING, "D1", "A1")
        )
        assert manager.snapshot("me", "T") is current
        assert len(execution.stops) == before
        assert not execution.inputs

    asyncio.run(scenario())


@pytest.mark.parametrize("disposition", [StopDisposition.UNKNOWN, StopDisposition.UNSUPPORTED])
def test_unconfirmed_old_epoch_stop_is_not_reported_as_stopped(
    disposition: StopDisposition,
) -> None:
    async def scenario() -> None:
        execution = FakeExecution()
        execution.stop_disposition = disposition
        manager = _manager(execution)
        manager.apply_snapshot(TaskSnapshot("me", "T", 2, 6, TaskLifecycle.REVOKED))
        result = await manager.handle(_revoke())
        expected = (
            ControlResultKind.UNSUPPORTED
            if disposition is StopDisposition.UNSUPPORTED
            else ControlResultKind.UNKNOWN
        )
        assert result.kind is expected
        assert result.owner_epoch == 5
        assert not result.attempt_dispositions[0].confirmation.confirmed

    asyncio.run(scenario())


def test_committed_revoke_id_does_not_prove_the_execution_stopped() -> None:
    async def scenario() -> None:
        execution = FakeExecution((ExecutionState.STOPPED,))
        manager = _manager(execution)
        manager.apply_snapshot(
            TaskSnapshot("me", "T", 2, 6, TaskLifecycle.REVOKED, last_applied_control_id="revoke-5")
        )
        result = await manager.handle(_revoke())
        assert result.kind is ControlResultKind.STOPPED
        assert len(execution.stops) == 1
        duplicate = await manager.handle(_revoke())
        assert duplicate == result
        assert len(execution.stops) == 1

    asyncio.run(scenario())


def test_revoke_uses_a_pause_stop_confirmation_and_clears_unresolved_state() -> None:
    async def scenario() -> None:
        execution = FakeExecution()
        execution.stop_disposition = StopDisposition.CONFIRMED_STOPPED
        manager = _manager(execution)
        pause = TaskControl(
            "pause-5",
            ControlOperation.PAUSE,
            "me",
            "T",
            1,
            5,
            target_dispatch_id="D1",
            target_attempt_id="A1",
        )
        assert (await manager.handle(pause)).kind is ControlResultKind.STOPPED
        manager.apply_snapshot(TaskSnapshot("me", "T", 2, 6, TaskLifecycle.REVOKED))
        revoked = await manager.handle(_revoke())
        assert revoked.kind is ControlResultKind.STOPPED
        assert len(revoked.attempt_dispositions) == 1
        assert revoked.attempt_dispositions[0].confirmation.confirmed
        assert len(execution.stops) == 1

    asyncio.run(scenario())


def test_same_revoke_id_is_retried_after_unknown_snapshot_reconciliation() -> None:
    async def scenario() -> None:
        execution = FakeExecution((ExecutionState.STOPPED,))
        manager = TaskManager(execution, report=_report, stop_max_inspections=1)
        manager.apply_snapshot(TaskSnapshot("me", "T", 2, 6, TaskLifecycle.REVOKED))
        control = _revoke()
        assert (await manager.handle(control)).kind is ControlResultKind.UNKNOWN
        manager.apply_snapshot(
            TaskSnapshot("me", "T", 3, 6, TaskLifecycle.RUNNING, "D1", "A1", attempt_owner_epoch=5)
        )
        retried = await manager.handle(control)
        assert retried.kind is ControlResultKind.STOPPED
        assert [request.attempt_id for request in execution.stops] == ["A1"]

    asyncio.run(scenario())


def test_revoke_reconciles_attempts_discovered_while_stop_is_in_flight() -> None:
    async def scenario() -> None:
        class SlowStop(FakeExecution):
            def __init__(self) -> None:
                super().__init__()
                self.stop_started = asyncio.Event()
                self.allow_stop = asyncio.Event()

            async def stop(self, request: StopRequest) -> StopAcknowledgement:
                self.stops.append(request)
                self.stop_started.set()
                await self.allow_stop.wait()
                return StopAcknowledgement(
                    request.control_id,
                    request.dispatch_id,
                    request.attempt_id,
                    StopDisposition.CONFIRMED_STOPPED,
                )

        execution = SlowStop()
        manager = _manager(execution)
        manager.apply_snapshot(TaskSnapshot("me", "T", 2, 6, TaskLifecycle.REVOKED))
        control = _revoke()
        running = asyncio.create_task(manager.handle(control))
        await execution.stop_started.wait()
        newer = TaskSnapshot(
            "me", "T", 3, 6, TaskLifecycle.RUNNING, "D2", "A2", attempt_owner_epoch=5
        )
        assert manager.apply_snapshot(newer)
        assert manager.snapshot("me", "T") is not newer
        execution.allow_stop.set()
        result = await running
        assert result.kind is ControlResultKind.STOPPED
        assert {request.attempt_id for request in execution.stops} == {"A1", "A2"}
        assert {item.attempt_id for item in result.attempt_dispositions} == {"A1", "A2"}

    asyncio.run(scenario())


def test_revoke_retries_when_epoch_advance_snapshot_has_not_arrived() -> None:
    async def scenario() -> None:
        execution = FakeExecution((ExecutionState.STOPPED,))
        manager = _manager(execution)
        control = _revoke()
        first = await manager.handle(control)
        assert first.kind is ControlResultKind.STALE
        manager.apply_snapshot(TaskSnapshot("me", "T", 2, 6, TaskLifecycle.REVOKED))
        second = await manager.handle(control)
        assert second.kind is ControlResultKind.STOPPED
        assert [request.attempt_id for request in execution.stops] == ["A1"]

    asyncio.run(scenario())


def test_replayed_start_result_keeps_the_authorized_attempt_binding(tmp_path: Path) -> None:
    async def scenario() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_report)
        binding = _binding(tmp_path)
        manager.apply_snapshot(
            TaskSnapshot(
                "me",
                "T",
                2,
                5,
                TaskLifecycle.RUNNING,
                binding.dispatch_id,
                binding.attempt_id,
                "start-5",
            )
        )
        control = TaskControl("start-5", ControlOperation.START, "me", "T", 2, 5, binding=binding)
        result = await manager.handle(control)
        assert result.kind is ControlResultKind.APPLIED
        assert (result.dispatch_id, result.attempt_id) == (
            binding.dispatch_id,
            binding.attempt_id,
        )
        assert not execution.starts

    asyncio.run(scenario())


def test_restarted_manager_does_not_invent_absence_of_old_attempts() -> None:
    async def scenario() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_report)
        manager.apply_snapshot(TaskSnapshot("me", "T", 2, 6, TaskLifecycle.REVOKED))
        result = await manager.handle(_revoke())
        assert result.kind is ControlResultKind.UNKNOWN
        assert not execution.stops

    asyncio.run(scenario())


@pytest.mark.parametrize("epoch", [6, 7])
def test_revoke_cannot_target_current_or_future_epoch(epoch: int) -> None:
    async def scenario() -> None:
        execution = FakeExecution()
        manager = _manager(execution)
        manager.apply_snapshot(TaskSnapshot("me", "T", 2, 6, TaskLifecycle.RUNNING, "D2", "A2"))
        result = await manager.handle(_revoke(epoch=epoch))
        assert result.kind is ControlResultKind.STALE
        assert not execution.stops

    asyncio.run(scenario())


def test_cross_epoch_revoke_requires_a_host_verified_commit_reference() -> None:
    async def scenario() -> None:
        execution = FakeExecution()
        manager = _manager(execution)
        manager.apply_snapshot(TaskSnapshot("me", "T", 2, 6, TaskLifecycle.REVOKED))
        result = await manager.handle(
            TaskControl("no-proof", ControlOperation.REVOKE, "me", "T", 2, 5)
        )
        assert result.kind is ControlResultKind.FAILED
        assert result.reason == "committed revocation reference missing"
        assert not execution.stops

    asyncio.run(scenario())


def test_restart_uses_retained_attempt_epoch_instead_of_current_snapshot_epoch() -> None:
    async def scenario() -> None:
        execution = FakeExecution((ExecutionState.STOPPED,))
        manager = TaskManager(execution, report=_report, stop_max_inspections=1)
        manager.apply_snapshot(
            TaskSnapshot("me", "T", 2, 6, TaskLifecycle.REVOKED, "D1", "A1", attempt_owner_epoch=5)
        )
        result = await manager.handle(_revoke())
        assert result.kind is ControlResultKind.STOPPED
        assert result.attempt_dispositions[0].owner_epoch == 5
        assert [request.attempt_id for request in execution.stops] == ["A1"]

    asyncio.run(scenario())


def test_unknown_revocation_without_attempt_refs_blocks_replacement(tmp_path: Path) -> None:
    async def scenario() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_report)
        manager.apply_snapshot(TaskSnapshot("me", "T", 2, 6, TaskLifecycle.REVOKED))
        assert (await manager.handle(_revoke())).kind is ControlResultKind.UNKNOWN
        manager.apply_snapshot(TaskSnapshot("me", "T", 3, 7, TaskLifecycle.READY))
        result = await manager.handle(
            TaskControl(
                "replacement", ControlOperation.START, "me", "T", 3, 7, binding=_binding(tmp_path)
            )
        )
        assert result.kind is ControlResultKind.UNKNOWN
        assert not execution.starts

    asyncio.run(scenario())


def test_current_epoch_input_cannot_be_injected_into_an_old_epoch_attempt() -> None:
    async def scenario() -> None:
        execution = FakeExecution()
        manager = TaskManager(execution, report=_report, input_injector=execution)
        manager.apply_snapshot(
            TaskSnapshot(
                "me",
                "T",
                2,
                6,
                TaskLifecycle.RUNNING,
                "D1",
                "A1",
                can_inject=True,
                attempt_owner_epoch=5,
            )
        )
        message = TaskInput("T", 6, "E2", 21, "observation", "ref:E2", "D1", "A1")
        assert (await manager.deliver_input("me", message)).disposition is InputDisposition.REJECTED
        assert not execution.inputs

    asyncio.run(scenario())
