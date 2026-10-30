"""Copied facts supplement model bindings, with existing clearance and UI exceptions (#448)."""

from dataclasses import replace
from datetime import timedelta
from typing import Any

import pytest

from ppma.core.asking import Cost
from ppma.core.commander.answers import CommandAnswer, CommanderAnswer, DispatchAnswer
from ppma.core.commander.asked import PastAsk
from ppma.core.commander.assemble import Settings, assemble
from ppma.core.commander.call import SpaceView
from ppma.core.commander.plans import PlanOp
from ppma.core.commander.wakes import WokeBy
from ppma.core.flow.check import holds
from ppma.core.flow.content import ContentIndex, normalize, work_parts
from ppma.core.flow.labels import Labeller
from ppma.core.flow.state import FlowState
from ppma.core.surface.entry import Claim, EventSource, Hold, Unplaced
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
        space="space1",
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
    about: list[str] | None = None,
) -> Any:
    command = CommandAnswer(
        target="calendar",
        type="ui.notify" if ui else "calendar.add",
        args=args,
        about=about or ["public"],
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
                        "about": about or ["public"],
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
    """The waking app's exemption covers the binding it already has, never another app's facts:
    a ``ui.*`` to the app the event came in still may not carry copied content."""
    args = {"title": "Reading", "body": "120/80 mmHg", "severity": "info"}
    assert not proposal(args, ui=True).commands
    assert not proposal(args, ui=True, event_app=True).commands
    # Echoing the waking entry's own content is not copied third-party content: still issued.
    echo = {"title": "Appointment", "body": "An upcoming appointment", "severity": "info"}
    assert proposal(echo, ui=True, event_app=True).commands


def test_copied_entries_are_dependencies_even_when_the_binding_is_held() -> None:
    """A held declared binding does not excuse the dependency record: the copied entry still
    shaped the command, and revocation reads it (``relied_on``)."""
    held = proposal({"title": "An upcoming appointment"}, about=["private"])
    assert not held.commands
    assert any(ref.kind == "flow_hold" for ref in held.basis)
    assert "surface/entries/public" in held.relied_on


def test_plan_copied_entries_are_dependencies_even_when_the_plan_is_held() -> None:
    """A withheld plan still names the entries its effect steps copied: the checks that hold it
    come after the dependency is recorded, as they do for a command."""
    held = proposal({"title": "An upcoming appointment"}, plan=True, about=["private"])
    assert not held.plans
    assert any(ref.kind == "flow_hold" for ref in held.basis)
    assert "surface/entries/public" in held.relied_on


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


def test_dispatch_records_copied_entries_even_when_the_dispatch_is_held() -> None:
    """A withheld dispatch names the entries its goal copied, as a withheld command and plan do:
    the checks that hold it come after the dependency is recorded (review F9)."""
    space = view()
    space.entries["private"] = space.entries["private"].model_copy(
        update={"unplaced": Unplaced(presupposes="a booking PPMA has no record of", app="health")}
    )
    result = assemble(
        space,
        WokeBy(kinds=("surface",), refs=("public",)),
        CommanderAnswer(
            dispatch=DispatchAnswer(goal="Follow up on 120/80 mmHg", about=["private"])
        ),
        cost=Cost(),
        settings=Settings(
            now=NOW, ids=ids(), default_deadline=timedelta(hours=1), mission_seconds=60
        ),
    )
    assert result.dispatch is None
    assert "surface/entries/private" in result.relied_on


@pytest.mark.parametrize("field", ["goal", "context"])
@pytest.mark.parametrize("about", [[], ["public"]])
def test_dispatch_copied_content_carries_sources_and_dependencies(
    field: str, about: list[str]
) -> None:
    fields = {"goal": "Prepare a follow-up", "context": "Use the appointment"}
    fields[field] = "Follow up on 120/80 mmHg"
    result = assemble(
        view(),
        WokeBy(kinds=("surface",), refs=("public",)),
        CommanderAnswer(dispatch=DispatchAnswer(**fields, about=about)),
        cost=Cost(),
        settings=Settings(
            now=NOW, ids=ids(), default_deadline=timedelta(hours=1), mission_seconds=60
        ),
    )
    assert result.dispatch is not None
    assert result.dispatch.sensitivity is not None
    assert "health" in result.dispatch.sensitivity
    assert any(source.app == "health" for source in result.dispatch.flow_sources)
    assert any(source.app == "calendar" for source in result.dispatch.flow_sources)
    assert "private" in result.dispatch.sources
    assert "surface/entries/private" in result.relied_on


@pytest.mark.parametrize(
    ("text", "outgoing", "matched"),
    [
        ("John's and Mary's readings", "s and mary", False),
        ("Patient said 'private diagnosis' today", "private diagnosis", True),
        (
            "The confidential appointment is tomorrow.",
            "The confidential appointment is tomorrow",
            True,
        ),
        ("Appointment is in Room 12.", "Appointment is in Room12", True),
        ("Appointment is in Room12.", "Appointment is in Room 12", True),
        ("Appointment is in Room 12.", "Appointment is in Room12 today", True),
    ],
)
def test_quote_and_format_variations(text: str, outgoing: str, matched: bool) -> None:
    index = ContentIndex.build((entry("s1", text),))
    assert bool(index.copied_from({"body": outgoing})) is matched


@pytest.mark.parametrize("value", ["info", "high", "busy", "text"])
def test_short_generic_values_do_not_match_outgoing_keys_or_values(value: str) -> None:
    private = entry("s1", "A private clinical observation").model_copy(
        update={"claim": Claim(text="A private clinical observation", data={"status": value})}
    )
    index = ContentIndex.build((private,))
    assert not index.copied_from({value: value})


# ---------------------------------------------------------------- own work URIs (#1764)

HANDLE = "Jianyu010"
OWN_WORK = f"code://github/{HANDLE}/GameSwarm/issues/627"


def _code_tool(name: str, holding: str | None = None) -> ToolDecl:
    return ToolDecl(
        name=name,
        description=name,
        input_schema={"type": "object"},
        effect="update",
        reversible=True,
        holding=holding,
    )


def code_view() -> SpaceView:
    """A health entry whose data holds the owner's handle, and work the ``code`` app reported
    in one of the owner's repositories; health is denied to ``code``."""
    space = view()
    private = space.entries["private"].model_copy(
        update={
            "claim": Claim(
                text="Blood pressure is 120/80 mmHg",
                data={"patient": "Alice Brown", "account": HANDLE},
            )
        }
    )
    work = entry("work", "GameSwarm crashes on start").model_copy(
        update={
            "source_app": "code",
            "claim": Claim(text="GameSwarm crashes on start", data={"owner": HANDLE}),
            "shaped_by": (EventSource(app="code", type="app.holder", owner_label="general"),),
            # held by PPMA already, so rule 15 adds no claim of its own to the answer
            "hold": Hold(
                work=OWN_WORK,
                holder="ppma",
                event_id="e1",
                held_since=NOW,
                claim="c1",
                claim_state="won",
            ),
        }
    )
    manifest = AppManifest(
        app="code",
        version="1",
        display_name="Code",
        tools=(
            _code_tool("code.fix_issue"),
            _code_tool("code.claim_issue", holding="claim"),
        ),
    )
    return replace(
        space,
        entries={**space.entries, "private": private, "work": work},
        external=(private, space.entries["public"], work),
        manifests={**space.manifests, "code": manifest},
        flow=FlowState(
            clearances={
                ("health", "code"): {"level": "deny"},
                ("health", "calendar"): {"level": "deny"},
            }
        ),
    )


def code_command(type_: str, args: dict[str, Any], reason: str, target: str = "code") -> Any:
    view = code_view()
    if type_ == "code.claim_issue":
        # Claims must start from unclaimed work. Already-won claims are deliberately
        # withheld by rule 15 (#2109), before content-copy validation is needed.
        work = view.entries["work"]
        assert work.hold is not None
        unclaimed = work.model_copy(
            update={
                "hold": work.hold.model_copy(
                    update={"holder": "none", "claim": None, "claim_state": None}
                )
            }
        )
        view = replace(
            view,
            entries={**view.entries, "work": unclaimed},
            external=tuple(
                unclaimed if entry.entry_id == "work" else entry for entry in view.external
            ),
        )
    return assemble(
        view,
        WokeBy(kinds=("surface",), refs=("work",)),
        CommanderAnswer(
            commands=[
                CommandAnswer(target=target, type=type_, args=args, about=["work"], reason=reason)
            ]
        ),
        cost=Cost(),
        settings=Settings(
            now=NOW, ids=ids(), default_deadline=timedelta(hours=1), mission_seconds=60
        ),
    )


def test_a_claim_of_own_work_in_the_owners_repo_is_issued() -> None:
    """#1764: the handle inside the work URI is on a health entry too; the claim goes back to
    the app that reported the URI, so it copies nothing and is issued."""
    result = code_command(
        "code.claim_issue",
        {"work": OWN_WORK},
        f"Taking on {HANDLE}/GameSwarm#627 before fixing it",
    )
    assert [c.type for c in result.commands] == ["code.claim_issue"]
    assert not any(ref.kind == "flow_content" for ref in result.basis)


def test_any_command_to_the_reporting_app_may_name_its_own_work() -> None:
    result = code_command("code.fix_issue", {"issue": OWN_WORK}, f"fix {HANDLE}'s crash")
    assert [c.type for c in result.commands] == ["code.fix_issue"]


def test_a_claim_whose_rationale_copies_health_content_is_still_withheld() -> None:
    """#448 holds for real content: the own-work exemption covers the args, not the reason."""
    result = code_command(
        "code.claim_issue", {"work": OWN_WORK}, "Blood pressure is 120/80 mmHg, take it slow"
    )
    assert not result.commands
    assert any(ref.kind == "flow_content" and ref.ref == "private" for ref in result.basis)


def test_a_claim_arg_beyond_the_work_still_copies() -> None:
    result = code_command(
        "code.claim_issue", {"work": OWN_WORK, "note": "patient Alice Brown"}, "claim"
    )
    assert not result.commands


def test_the_handle_still_copies_to_an_app_that_did_not_report_the_work() -> None:
    """The handle is ``code``'s own information, not every app's."""
    result = code_command("calendar.add", {"title": f"Review {HANDLE}"}, "", target="calendar")
    assert not result.commands
    assert any(ref.kind == "flow_content" and ref.ref == "private" for ref in result.basis)


def test_work_parts_are_the_reporting_apps_uris_and_their_parts() -> None:
    parts = work_parts(code_view().entries.values(), "code")
    assert {"jianyu010", "gameswarm", normalize(OWN_WORK)} <= parts
    assert work_parts(code_view().entries.values(), "calendar") == frozenset()


WHO_FIXES = "Who should fix the GameSwarm crash?"


@pytest.mark.parametrize(
    ("past_answer", "offered"),
    [(f"{HANDLE}/GameSwarm#627, me", True), ("Alice Brown", False)],
)
def test_a_past_answer_naming_the_owners_work_is_offered_to_the_reporting_app(
    past_answer: str, offered: bool
) -> None:
    """#1782: the suggested-answer filter reads the same own-work exemption as the args (#1764).
    The handle in the user's earlier answer is ``code``'s own information; a real health fact in
    one is still not offered."""
    past = PastAsk(
        id="a0",
        target="code",
        question=WHO_FIXES,
        about=("work",),
        asked_at=NOW - timedelta(days=1),
        ended="answered",
        answer=past_answer,
        answered_at=NOW - timedelta(days=1),
    )
    result = assemble(
        replace(code_view(), asked=(past,)),
        WokeBy(kinds=("surface",), refs=("work",)),
        CommanderAnswer(
            commands=[
                CommandAnswer(
                    target="code", type="ui.ask", args={"question": WHO_FIXES}, about=["work"]
                )
            ]
        ),
        cost=Cost(),
        settings=Settings(
            now=NOW, ids=ids(), default_deadline=timedelta(hours=1), mission_seconds=60
        ),
    )
    (ask,) = result.commands
    assert (past_answer in ask.args.get("options", [])) is offered


@pytest.mark.parametrize(("space", "target"), [("me", "inbox"), ("space1", "code")])
def test_a_notice_naming_the_claimed_work_is_not_health_copy(space: str, target: str) -> None:
    """#1773 review F1: rule 21 reads the same index. A notice about the claimed work that names
    its repository by the handle copies no health fact, wherever the notice goes."""
    base = code_view()
    inbox = AppManifest(app="inbox", version="1", display_name="PPMA")
    result = assemble(
        replace(base, space=space, manifests={**base.manifests, "inbox": inbox}),
        WokeBy(kinds=("surface",), refs=("work",)),
        CommanderAnswer(
            commands=[
                CommandAnswer(
                    target=target,
                    type="ui.notify",
                    args={
                        "title": "Taking on a GameSwarm fix",
                        "body": f"Claimed {HANDLE}/GameSwarm#627",
                        "severity": "info",
                    },
                    about=["work"],
                    reason="tell the owner",
                )
            ]
        ),
        cost=Cost(),
        settings=Settings(
            now=NOW, ids=ids(), default_deadline=timedelta(hours=1), mission_seconds=60
        ),
    )
    assert [c.type for c in result.commands] == ["ui.notify"], result.basis
