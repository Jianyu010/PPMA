"""The ``limited`` clearance at the assembly level (ADR-0033 decision 9, #446).

A reduction the owner's ``limited`` answer allows must not be undone by a later check, a command
that is withheld must not claim in its basis that values left PPMA, and the plan-install check
reads the form the step will actually fire with.
"""

from datetime import timedelta
from typing import Any

import pytest

from ppma.common.mission_protocol import ExecutionCondition, TaskLifecycle
from ppma.core.asking import Cost
from ppma.core.commander import mission_ops
from ppma.core.commander.answers import CommandAnswer, CommanderAnswer
from ppma.core.commander.assemble import Settings, assemble
from ppma.core.commander.call import SpaceView
from ppma.core.commander.wakes import WokeBy
from ppma.core.flow.state import FlowState
from ppma.core.mission_control.models import MissionTask
from ppma.core.surface.entry import Claim, EventSource
from ppma_contracts.manifest import AppManifest, ToolDecl
from tests.core.commander.helpers import NOW, entry, ids

ADD = "calendar.add"


def view(*, level: str = "limited", mission_label: str | None = None) -> SpaceView:
    """A health entry, a general one, and a calendar whose tool says what each argument is."""
    private = entry("private", "Blood pressure is 120/80 mmHg").model_copy(
        update={
            "claim": Claim(text="Blood pressure is 120/80 mmHg", data={"patient": "Alice Brown"}),
            "shaped_by": (EventSource(app="health", type="health.reading", owner_label="health"),),
        }
    )
    public = entry("public", "An upcoming appointment").model_copy(
        update={
            "shaped_by": (
                EventSource(app="calendar", type="calendar.added", owner_label="general"),
            ),
        }
    )
    missions = mission_ops.MissionView()
    if mission_label is not None:
        task = MissionTask(
            task_id="task",
            space="space1",
            work_key="work",
            worker_key="work",
            partition="work",
            task_revision=1,
            owner_epoch=1,
            lifecycle=TaskLifecycle.RUNNING,
            execution=ExecutionCondition.RUNNING,
            managed=True,
            created_at=NOW,
            updated_at=NOW,
        )
        missions = mission_ops.MissionView(
            enabled=True,
            tasks=(
                mission_ops.MissionSummary(task, "A private brief", frozenset({mission_label})),
            ),
        )
    return SpaceView(
        space="space1",
        entries={e.entry_id: e for e in (private, public)},
        external=(private, public),
        open_work={},
        work={},
        plans={},
        usage={},
        guide="",
        plugin_refs=(),
        manifests={
            "calendar": AppManifest(
                app="calendar",
                version="1",
                display_name="Calendar",
                tools=(
                    ToolDecl(
                        name=ADD,
                        description="Add a block.",
                        input_schema={
                            "type": "object",
                            "properties": {
                                "title": {"type": "string", "x-ppma-carries": "title"},
                                "start": {"type": "string", "x-ppma-carries": "time"},
                                "notes": {"type": "string", "x-ppma-carries": "value"},
                            },
                        },
                        effect="create",
                        reversible=True,
                    ),
                ),
            )
        },
        flow=FlowState(clearances={("health", "calendar"): {"level": level}}),
        missions=missions,
    )


def proposal(
    args: dict[str, Any],
    *,
    reason: str = "",
    level: str = "limited",
    mission_label: str | None = None,
    plan: bool = False,
) -> Any:
    answer = CommanderAnswer(
        commands=[
            CommandAnswer(target="calendar", type=ADD, args=args, about=["public"], reason=reason)
        ]
    )
    if plan:
        answer = CommanderAnswer.model_validate(
            {
                "plans": [
                    {
                        "op": "install",
                        "plan_id": "p1",
                        "about": ["public"],
                        "steps": [
                            {
                                "step_id": "s1",
                                "kind": "effect",
                                "at": (NOW + timedelta(hours=1)).isoformat(),
                                "command": {"target": "calendar", "type": ADD, "args": args},
                            }
                        ],
                    }
                ]
            }
        )
    return assemble(
        view(level=level, mission_label=mission_label),
        WokeBy(kinds=("surface",), refs=("public",)),
        answer,
        cost=Cost(),
        settings=Settings(
            now=NOW, ids=ids(), default_deadline=timedelta(hours=1), mission_seconds=60
        ),
    )


def test_a_mission_label_at_limited_does_not_hold_the_reduced_command() -> None:
    """#446 F3: the mission label is already part of the command's flow, which reduced; a second
    mission check must not override that reduction with a hold."""
    result = proposal(
        {"title": "Run", "start": "18:00", "notes": "over target"}, mission_label="health"
    )

    (command,) = result.commands
    assert command.args == {"title": "Run", "start": "18:00"}
    assert not result.flow_pending
    assert not [ref for ref in result.basis if ref.kind == "flow_hold"]
    assert ("flow_reduced", "health/calendar", "removed notes") in [
        (ref.kind, ref.ref, ref.note) for ref in result.basis
    ]


def test_a_withheld_command_does_not_record_a_reduction() -> None:
    """#446 F6: the reduction is real only once every check passed; a rationale that copies the
    health entry withholds the command, and its basis says it was held, not reduced."""
    result = proposal(
        {"title": "Follow up", "start": "18:00", "notes": "over target"},
        reason="Blood pressure was 120/80 mmHg",
    )

    assert not result.commands
    assert not [ref for ref in result.basis if ref.kind == "flow_reduced"]
    assert any(ref.kind == "flow_hold" and ref.ref == "health/calendar" for ref in result.basis)


def test_a_plan_installs_when_the_value_it_would_drop_copies_content() -> None:
    """#446 F8: at fire the step sends the reduced form, so the install check must read that
    form: a value argument that copies health must not withhold the plan."""
    result = proposal({"title": "Follow up", "notes": "Blood pressure is 120/80 mmHg"}, plan=True)

    (op,) = result.plans
    (step,) = op.steps
    assert step.command is not None
    assert step.command.args == {"title": "Follow up", "notes": "Blood pressure is 120/80 mmHg"}


def test_a_plan_step_records_the_copied_argument_the_fire_must_drop() -> None:
    """#446 F1: the source entry may have left the surface when the step fires, so the argument
    that copied it is recorded on the step at install and dropped by the reduction then."""
    result = proposal({"title": "120/80 mmHg", "start": "18:00"}, plan=True)

    (op,) = result.plans
    (step,) = op.steps
    assert step.copied_args == ("title",)
    assert step.command is not None
    assert step.command.args == {"title": "120/80 mmHg", "start": "18:00"}, (
        "the stored step stays as approved; the fire reduces it"
    )


def test_a_plan_is_held_when_the_only_kept_argument_copies_content() -> None:
    """Dropping the copied title would leave nothing to send, so the plan is withheld (#446)."""
    result = proposal({"title": "120/80 mmHg"}, plan=True)

    assert not result.plans
    assert any(ref.kind == "flow_hold" for ref in result.basis)


@pytest.mark.parametrize("level", ["full", "deny"])
def test_other_levels_keep_their_answer_for_copied_args(level: str) -> None:
    """The copied-argument record only decides what a ``limited`` fire drops: ``full`` sends the
    approved arguments, ``deny`` holds the plan whatever it recorded."""
    result = proposal({"title": "120/80 mmHg", "start": "18:00"}, level=level, plan=True)
    assert bool(result.plans) is (level == "full")
