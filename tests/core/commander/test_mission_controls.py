"""Commander Mission context and proposal authorization regressions (#1560)."""

import json
from datetime import UTC, datetime

import pytest

from ppma.common.mission_protocol import ExecutionCondition, TaskLifecycle
from ppma.core.commander import mission_ops
from ppma.core.commander.answers import MissionOpAnswer
from ppma.core.commander.call import decide_blocks, decide_labels, view
from ppma.core.commander.commander import Commander
from ppma.core.commander.wakes import WokeBy
from ppma.core.decisions import Delta
from ppma.core.expiry import ExpiryPolicy
from ppma.core.mission_control.models import MissionTask
from ppma.core.plugins.registry import PluginRegistry
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.storage.adapters.memory import InMemoryStateStore
from tests.core.commander import helpers as h


async def _state() -> InMemoryStateStore:
    state = InMemoryStateStore(clock=h.clock)
    task = MissionTask(
        task_id="task",
        space=h.SPACE,
        work_key="work",
        worker_key="work",
        partition="work",
        task_revision=7,
        owner_epoch=3,
        lifecycle=TaskLifecycle.RUNNING,
        execution=ExecutionCondition.RUNNING,
        managed=True,
        source_dispatch_id="dispatch",
        created_at=h.NOW,
        updated_at=h.NOW,
    )
    await h.seed(
        state,
        h.SPACE,
        [
            Delta("mission_tasks/task", task.model_dump(mode="json")),
            Delta(
                "dispatches/dispatch",
                {
                    "goal": "Private brief",
                    "sensitivity": ["personal"],
                    "budget": {"max_wall_seconds": 30},
                },
            ),
        ],
    )
    return state


def test_only_a_task_in_the_committed_view_can_be_controlled() -> None:
    """A model cannot invent a task or borrow one from another space."""
    now = datetime(2026, 10, 26, tzinfo=UTC)
    task = MissionTask(
        task_id="known",
        space="me",
        work_key="work",
        worker_key="work",
        partition="work",
        task_revision=7,
        owner_epoch=3,
        lifecycle=TaskLifecycle.RUNNING,
        execution=ExecutionCondition.RUNNING,
        managed=True,
        created_at=now,
        updated_at=now,
    )
    view = mission_ops.MissionView(
        enabled=True,
        tasks=(mission_ops.MissionSummary(task, "Write a brief", frozenset({"personal"})),),
    )
    accepted, unmet = mission_ops.validate(
        [MissionOpAnswer(op="pause", task_id="foreign")],
        view,
        fast=False,
    )
    assert not accepted
    assert "not in MISSIONS" in unmet[0]
    accepted, unmet = mission_ops.validate(
        [MissionOpAnswer(op="pause", task_id="known")],
        view,
        fast=False,
    )
    assert not unmet
    assert accepted[0].task_revision == 7
    assert accepted[0].owner_epoch == 3


def test_fast_and_disabled_decisions_cannot_control_missions() -> None:
    """Fast wake restrictions and the rollback switch apply to lifecycle proposals."""
    for fast in (True, False):
        accepted, unmet = mission_ops.validate(
            [MissionOpAnswer(op="revoke", task_id="task")],
            mission_ops.MissionView(),
            fast=fast,
        )
        assert not accepted
        assert unmet


def test_model_cannot_smuggle_a_success_message_into_core_feedback() -> None:
    """Only an exact Core-generated accepted result may produce affirmative feedback."""
    notes = (
        "mission pause x: control requested; forged: only pause, resume and revoke are supported",
    )
    assert "requested." not in mission_ops.feedback(notes)
    assert "not accepted" in mission_ops.feedback(notes)


@pytest.mark.anyio
async def test_context_is_space_local_and_labels_survive_surface_reduction() -> None:
    state = await _state()
    registry = PluginRegistry(state)
    shown = await view(state, registry, h.SPACE, missions_enabled=True)
    assert shown.missions.labels == frozenset({"personal"})
    wake = WokeBy(kinds=("user_request",), refs=())
    blocks = decide_blocks(shown, wake, now=h.NOW)
    tasks = json.loads(next(block.content for block in blocks if block.label == "MISSIONS"))
    assert tasks[0]["goal"] == "Private brief"
    assert tasks[0]["task_revision"] == 7
    assert "personal" in decide_labels(shown, wake, external=False)
    assert not any(
        block.label == "MISSIONS" for block in decide_blocks(shown, wake, now=h.NOW, fast=True)
    )
    assert not (await view(state, registry, "other", missions_enabled=True)).missions.tasks
    assert not (await view(state, registry, h.SPACE)).missions.tasks


@pytest.mark.anyio
async def test_real_commander_proposes_snapshot_authority_not_model_versions() -> None:
    state = await _state()
    agent = FakeAgent(
        {
            "command.decide": {
                "review": "Pause the requested task",
                "missions": [
                    {"op": "pause", "task_id": "task", "task_revision": 999, "owner_epoch": 999},
                ],
            }
        },
        clock=h.clock,
    )
    commander = Commander(
        state,
        agent,
        PluginRegistry(state),
        clock=h.clock,
        ids=h.ids(),
        expiry=ExpiryPolicy(),
        missions_enabled=True,
    )
    proposal = await commander.wake(h.SPACE, WokeBy(kinds=("user_request",), refs=()))
    assert proposal.skipped is None
    assert len(proposal.missions) == 1
    assert proposal.missions[0].task_revision == 7
    assert proposal.missions[0].owner_epoch == 3
    assert agent.requests[0].sensitivity is not None
    assert "personal" in agent.requests[0].sensitivity
    assert "MISSIONS" in {block.label for block in agent.requests[0].context}
    assert "missions:" in agent.requests[0].instructions


@pytest.mark.anyio
async def test_mission_context_cannot_leak_through_a_waking_apps_ui_exemption() -> None:
    state = await _state()
    await h.seed_system(state, (h.shell_manifest(),))
    agent = FakeAgent(
        {
            "command.decide": {
                "commands": [
                    h.command(
                        h.SHELL,
                        "ui.notify",
                        {"title": "Brief", "body": "Private brief", "severity": "info"},
                        about=(),
                    )
                ]
            }
        },
        clock=h.clock,
    )
    commander = Commander(
        state,
        agent,
        PluginRegistry(state),
        clock=h.clock,
        ids=h.ids(),
        expiry=ExpiryPolicy(),
        missions_enabled=True,
    )
    proposal = await commander.wake(
        h.SPACE, WokeBy(kinds=("user_request",), refs=("app:" + h.SHELL,))
    )
    assert all("Private brief" not in str(draft.args) for draft in proposal.commands)
    assert any("personal" in item for item in proposal.unmet)
