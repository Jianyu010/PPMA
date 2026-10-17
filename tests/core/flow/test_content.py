"""Copied facts supplement model bindings, with existing clearance and UI exceptions (#448)."""

from datetime import timedelta
from typing import Any

import pytest

from ppma.core.asking import Cost
from ppma.core.commander.answers import CommandAnswer, CommanderAnswer
from ppma.core.commander.assemble import Settings, assemble
from ppma.core.commander.call import SpaceView
from ppma.core.commander.plans import PlanOp
from ppma.core.commander.wakes import WokeBy
from ppma.core.flow.check import holds
from ppma.core.flow.content import ContentIndex
from ppma.core.flow.labels import Labeller
from ppma.core.flow.state import FlowState
from ppma.core.surface.entry import Claim, EventSource
from ppma_contracts.manifest import AppManifest, ToolDecl
from tests.core.commander.helpers import NOW, entry, ids


def view(*, level: str = "ask", visible: bool = True) -> SpaceView:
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
    return SpaceView(
        entries={e.entry_id: e for e in (private, public)},
        external=(private, public) if visible else (public,),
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
                        name="calendar.add",
                        description="Add",
                        input_schema={"type": "object"},
                        effect="create",
                        reversible=True,
                    ),
                ),
            )
        },
        flow=FlowState(clearances={("health", "calendar"): {"level": level}}),
    )


def proposal(
    args: dict[str, Any],
    *,
    reason: str = "",
    level: str = "ask",
    visible: bool = True,
    ui: bool = False,
    event_app: bool = False,
    plan: bool = False,
) -> Any:
    command = CommandAnswer(
        target="calendar",
        type="ui.notify" if ui else "calendar.add",
        args=args,
        about=["public"],
        reason=reason,
    )
    answer = CommanderAnswer(commands=[command])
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
                                "command": {
                                    "target": "calendar",
                                    "type": "calendar.add",
                                    "args": args,
                                },
                            }
                        ],
                    }
                ]
            }
        )
    return assemble(
        view(level=level, visible=visible),
        WokeBy(kinds=("surface",), refs=("public", "from:calendar") if event_app else ("public",)),
        answer,
        cost=Cost(),
        settings=Settings(
            now=NOW, ids=ids(), default_deadline=timedelta(hours=1), mission_seconds=60
        ),
    )


@pytest.mark.parametrize(
    ("args", "reason"),
    [
        ({"title": "Follow up: 120/80 mmHg"}, ""),
        ({"nested": [{"text": "120/80 MMHG"}]}, ""),
        ({"title": "Follow up"}, "Reading was 120/80 mmHg"),
        ({"Alice Brown": True}, ""),
        ({"title": "Call Alice Brown"}, ""),
        ({"title": "Reading \uff11\uff12\uff10/\uff18\uff10\u3000\uff4d\uff4d\uff28\uff47"}, ""),
    ],
)
def test_misbound_sensitive_content_is_held(args: dict[str, Any], reason: str) -> None:
    result = proposal(args, reason=reason)
    assert not result.commands
    assert result.flow_pending == (("health", "calendar", "calendar.add"),)
    assert any(ref.kind == "flow_content" and ref.ref == "private" for ref in result.basis)
    assert any(ref.kind == "flow_hold" and ref.ref == "health/calendar" for ref in result.basis)
    assert "120/80" not in str(result.basis)
    assert "Alice Brown" not in str(result.basis)


@pytest.mark.parametrize("level", ["full", "deny"])
def test_owner_clearance_still_controls_copied_content(level: str) -> None:
    result = proposal({"title": "120/80 mmHg"}, level=level)
    assert bool(result.commands) == (level == "full")
    assert "surface/entries/private" in result.relied_on
    assert not result.flow_pending


@pytest.mark.parametrize("title", ["Appointment", "Reading 1120/80 mmHg", "Call Alice Brownstone"])
def test_unrelated_content_and_substrings_are_not_held(title: str) -> None:
    assert proposal({"title": title}).commands


def test_internal_entries_not_seen_by_the_commander_are_not_matched() -> None:
    assert proposal({"title": "120/80 mmHg"}, visible=False).commands


def test_ui_exception_is_only_for_the_waking_event_app() -> None:
    args = {"title": "Reading", "body": "120/80 mmHg", "severity": "info"}
    assert not proposal(args, ui=True).commands
    assert proposal(args, ui=True, event_app=True).commands


def test_plan_install_checks_content_and_keeps_sources_when_cleared() -> None:
    assert not proposal({"title": "120/80 mmHg"}, plan=True).plans
    approved = proposal({"title": "120/80 mmHg"}, plan=True, level="full")
    assert approved.plans
    assert any(source.app == "health" for source in approved.plans[0].flow_sources)
    restored = PlanOp.model_validate_json(approved.plans[0].model_dump_json())
    flow = Labeller({}, {}).pairs(restored.flow_sources)
    assert holds("calendar", flow, FlowState())


@pytest.mark.parametrize(
    ("text", "outgoing"),
    [
        ('Patient said "private diagnosis" today', "private diagnosis"),
        ("Balance increased by $2500", "$2500"),
        ("Weight increased by 2 kg", "2kg"),
        ("The confidential appointment is tomorrow", "The confidential appointment is tomorrow"),
    ],
)
def test_domain_free_content_fingerprints(text: str, outgoing: str) -> None:
    index = ContentIndex.build((entry("s1", text),))
    assert index.copied_from({"body": outgoing}) == ("s1",)


def test_retired_entries_and_common_data_keys_are_not_fingerprints() -> None:
    private = entry("s1", "A private clinical observation").model_copy(
        update={
            "claim": Claim(
                text="A private clinical observation", data={"patient": {"name": "Alice"}}
            )
        }
    )
    index = ContentIndex.build((private, entry("old", "150 bpm", retired=True)))
    assert not index.copied_from({"body": "name patient 150 bpm"})
