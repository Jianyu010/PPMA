"""Missions rollout is opt-in; switching it off never replays managed execution."""

from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.bootstrap import _wire
from ppma.common.mission_protocol import (
    CoreToMission,
    DeliveryReceipt,
    DeliveryStatus,
    ExecutionCondition,
    TaskLifecycle,
)
from ppma.core.decisions import ActivationDecision, DecisionKind, Delta
from ppma.core.facade import EpistemicCore
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import MissionTask
from ppma.core.mission_control.plan import MissionCommit
from ppma.hyper_agent.ports.harness import DispatchEnvelope, DispatchResult
from ppma_contracts.ids import new_ulid


class Inbox:
    """Explicitly injected transport, without execution or external I/O."""

    async def deliver(self, message: CoreToMission) -> DeliveryReceipt:
        return DeliveryReceipt(message_id=message.message_id, status=DeliveryStatus.RECEIVED)


class NoReplayHarness:
    """An unknown managed execution must never be relaunched as a legacy dispatch."""

    name = "no-managed-replay"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        raise AssertionError(f"managed execution replayed: {envelope.dispatch_id}")


@pytest.mark.parametrize("setting", [None, "off"])
def test_missions_are_off_unless_the_owner_opts_in(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: str | None
) -> None:
    if setting is None:
        monkeypatch.delenv("PPMA_MISSIONS", raising=False)
    else:
        monkeypatch.setenv("PPMA_MISSIONS", setting)
    wired = _wire(tmp_path)
    assert wired.runtime.mission_host is None
    assert wired.runtime.mission_delivery is None


def test_on_installs_the_managed_host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PPMA_MISSIONS", "on")
    wired = _wire(tmp_path)
    assert wired.runtime.mission_host is not None
    assert wired.runtime.mission_delivery is not None


@pytest.mark.parametrize(("setting", "enabled"), [(None, True), ("on", True), ("off", False)])
def test_injected_peer_opts_in_unless_the_owner_explicitly_disables_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    setting: str | None,
    enabled: bool,
) -> None:
    if setting is None:
        monkeypatch.delenv("PPMA_MISSIONS", raising=False)
    else:
        monkeypatch.setenv("PPMA_MISSIONS", setting)
    wired = _wire(tmp_path, missions_inbox=Inbox())
    assert wired.runtime.mission_host is None
    assert (wired.runtime.mission_delivery is not None) is enabled


def test_invalid_rollout_setting_fails_before_starting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_MISSIONS", "sometimes")
    with pytest.raises(ValueError, match="PPMA_MISSIONS"):
        _wire(tmp_path)


@pytest.mark.anyio
@pytest.mark.parametrize(
    ("lifecycle", "execution"),
    [
        (TaskLifecycle.READY, ExecutionCondition.STOPPED),
        (TaskLifecycle.RUNNING, ExecutionCondition.UNKNOWN),
    ],
)
async def test_off_keeps_managed_state_without_recovering_or_replaying_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    lifecycle: TaskLifecycle,
    execution: ExecutionCondition,
) -> None:
    monkeypatch.setenv("PPMA_MISSIONS", "off")
    wired = _wire(tmp_path)
    assert isinstance(wired.core, EpistemicCore)
    core = wired.core
    now = datetime.now(UTC)
    task = MissionTask(
        task_id=new_ulid(),
        space="me",
        work_key="work",
        worker_key="worker",
        partition="partition",
        task_revision=0,
        owner_epoch=1,
        lifecycle=lifecycle,
        execution=execution,
        checkpoint_ref="checkpoint",
        managed=True,
        created_at=now,
        updated_at=now,
    )
    await core._committer.commit_mission("me", MissionCommit(records=(task,)), trigger="test.seed")
    before = await core._state.get("me", keys.task_key(task.task_id))
    surveyed: list[str] = []

    async def forbidden_survey(space: str) -> None:
        surveyed.append(space)
        raise AssertionError("managed recovery is disabled")

    monkeypatch.setattr(core, "resume_missions", forbidden_survey)
    await wired.runtime.start()
    try:
        assert wired.runtime.mission_host is None
        assert wired.runtime.mission_delivery is None
        assert wired.runtime._mission_drain is None
        assert surveyed == []
        assert await core._state.list("me", prefix=keys.CONTROLS_PREFIX) == []
        assert await core._state.list("me", prefix=keys.OUTBOX_PREFIX) == []
        assert await core._state.get("me", keys.task_key(task.task_id)) == before
    finally:
        await wired.runtime.stop()


@pytest.mark.anyio
async def test_sqlite_rollback_preserves_unknown_managed_execution_and_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PPMA_MISSIONS", "off")
    database = tmp_path / "state.sqlite"
    workspace_root = tmp_path / "workspaces"
    first = _wire(workspace_root, store=database, harness=NoReplayHarness())
    assert isinstance(first.core, EpistemicCore)
    core = first.core
    now = datetime.now(UTC)
    dispatch_id = new_ulid()
    task = MissionTask(
        task_id=new_ulid(),
        space="me",
        work_key="work",
        worker_key="worker",
        partition="partition",
        task_revision=0,
        owner_epoch=1,
        lifecycle=TaskLifecycle.RUNNING,
        execution=ExecutionCondition.UNKNOWN,
        checkpoint_ref="checkpoint",
        managed=True,
        source_dispatch_id=dispatch_id,
        created_at=now,
        updated_at=now,
    )
    workspace = workspace_root / dispatch_id
    retained = workspace / "partial.txt"
    await first.runtime.start()
    try:
        await core._committer.commit_mission(
            "me", MissionCommit(records=(task,)), trigger="test.seed"
        )
        await core._committer.apply(
            "me",
            ActivationDecision(
                decision_id=new_ulid(),
                kind=DecisionKind.UPDATE_STATE,
                rationale="Retain an unknown managed execution across a rollback",
                deltas=(
                    Delta(
                        "dispatches/" + dispatch_id,
                        {
                            "status": "running",
                            "mission_task_id": task.task_id,
                            "attempt": 1,
                        },
                    ),
                ),
            ),
            trigger="test.seed",
        )
        workspace.mkdir(parents=True)
        retained.write_text("retained checkpoint", encoding="utf8")
    finally:
        await first.runtime.stop()

    restarted = _wire(workspace_root, store=database, harness=NoReplayHarness())
    assert isinstance(restarted.core, EpistemicCore)
    await restarted.runtime.start()
    try:
        stored = await restarted.core._state.get("me", keys.task_key(task.task_id))
        assert stored is not None
        assert stored.value["execution"] == "unknown"
        dispatch = await restarted.core._state.get("me", "dispatches/" + dispatch_id)
        assert dispatch is not None
        assert dispatch.value["status"] == "running"
        assert dispatch.value["attempt"] == 1
        assert await restarted.core._state.list("me", prefix=keys.CONTROLS_PREFIX) == []
        assert await restarted.core._state.list("me", prefix=keys.OUTBOX_PREFIX) == []
        assert retained.read_text(encoding="utf8") == "retained checkpoint"
        assert not restarted.runtime._tasks
    finally:
        await restarted.runtime.stop()
