"""Rule 22 (#111): a mission's effects are bound to the answer that authorized it.

A dispatch that follows the user's answer is recorded with that answer (``answers_to``), and the
effects the Commander issues on the mission's report may only act on what the answer showed: a
plan that adds someone the user never named — a recipient — is withheld, with the reason in the
basis the ledger keeps.
"""

import asyncio
from typing import Any

from ppma.core.commander.proposal import CommandProposal
from ppma.core.surface.entry import Entry, Handle
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect
from ppma_contracts.standard import UI_ASK
from tests.core.commander.helpers import (
    NOW,
    SPACE,
    at,
    cleared,
    clock,
    command,
    commander,
    decide,
    entry,
    entry_delta,
    seed,
    seed_system,
    woke,
    work_delta,
)

MAIL = "mail"
SEND = "mail.send"
ALEX = "alex@example.com"
JORDAN = "jordan@example.com"
TENNIS = "s1"
ASK = "ask1"
MISSION = "d1"
QUESTION = "Who should I invite?"


def mail_manifest() -> AppManifest:
    return AppManifest(
        app=MAIL,
        version="1.0.0",
        display_name="Mail",
        tools=[
            ToolDecl(
                name=SEND,
                description="Send a message to someone.",
                input_schema={
                    "type": "object",
                    "properties": {"to": {"type": "string"}, "body": {"type": "string"}},
                },
                effect=ToolEffect.CREATE,
                reversible=False,
            )
        ],
    )


def contact(entry_id: str, name: str, address: str) -> Entry:
    """A person entry the mail app reports, addressed by its handle."""
    handle = Handle(app=MAIL, item_id=address, event_id="ev1", seen_at=at(-1))
    return entry(entry_id, name).model_copy(update={"handles": (handle,)})


def _ask_delta() -> Any:
    return work_delta(
        ASK,
        about=[TENNIS],
        status="answered",
        answer={"status": "executed", "result": {"answer": "Alex"}},
        target="inbox",
        type_=UI_ASK,
        question=QUESTION,
    )


def _mission_delta() -> Any:
    return work_delta(
        MISSION,
        about=[TENNIS],
        kind="dispatch",
        status="answered",
        answer={"outcome": "completed", "report": "Alex is free on Saturday."},
        answers_to=[ASK],
    )


async def _proposal(answer: dict[str, Any]) -> CommandProposal:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (mail_manifest(),))
    await seed(
        state,
        SPACE,
        [
            entry_delta(entry(TENNIS, "Tennis on Saturday")),
            entry_delta(contact("alex", "Alex", ALEX)),
            entry_delta(contact("jordan", "Jordan", JORDAN)),
            _ask_delta(),
            _mission_delta(),
            *cleared(MAIL),
        ],
    )
    agent = FakeAgent({"command.decide": answer}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke(("mission_report",), (MISSION,)))


def _unmet(proposal: CommandProposal) -> list[tuple[str, str | None]]:
    return [(ref.ref, ref.note) for ref in proposal.basis if ref.kind == "unmet"]


def test_a_recipient_the_user_never_named_is_withheld() -> None:
    """Done when (#111): the plan adds Jordan, the user said Alex: nothing is sent."""
    proposal = asyncio.run(
        _proposal(
            decide(
                commands=[
                    command(MAIL, SEND, {"to": JORDAN, "body": "Tennis Saturday?"}, about=[TENNIS])
                ]
            )
        )
    )

    assert proposal.commands == ()
    [(ref, note)] = _unmet(proposal)
    assert ref == f"{MAIL}.{SEND}"  # a command's basis ref spells target.type
    assert note is not None
    assert "core rule 22" in note
    assert JORDAN in note
    assert "jordan" in note
    assert ASK in note


def test_the_person_the_user_named_is_written_to() -> None:
    """The other half: what the answer showed may be acted on (Alex is in it)."""
    proposal = asyncio.run(
        _proposal(
            decide(
                commands=[
                    command(MAIL, SEND, {"to": ALEX, "body": "Tennis Saturday?"}, about=[TENNIS])
                ]
            )
        )
    )

    (issued,) = proposal.commands
    assert issued.args["to"] == ALEX


def test_a_plan_whose_step_adds_a_recipient_is_not_installed() -> None:
    """A plan's steps run later with no model call: the widening is refused at install."""
    proposal = asyncio.run(
        _proposal(
            decide(
                plans=[
                    {
                        "op": "install",
                        "plan_id": "p1",
                        "about": [TENNIS],
                        "steps": [
                            {
                                "step_id": "invite",
                                "kind": "effect",
                                "at": (NOW.replace(hour=10)).isoformat(),
                                "command": {
                                    "target": MAIL,
                                    "type": SEND,
                                    "args": {"to": JORDAN, "body": "Tennis Saturday?"},
                                },
                            }
                        ],
                    }
                ]
            )
        )
    )

    assert proposal.plans == ()
    [(ref, note)] = _unmet(proposal)
    assert ref == "plan p1"
    assert note is not None
    assert "step invite: withheld by core rule 22" in note


async def _dispatch_proposal() -> CommandProposal:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (mail_manifest(),))
    await seed(
        state,
        SPACE,
        [
            entry_delta(entry(TENNIS, "Tennis on Saturday")),
            _ask_delta(),
            *cleared(MAIL),
        ],
    )
    agent = FakeAgent(
        {
            "command.decide": decide(
                dispatch={"goal": "Draft the invitations", "about": [TENNIS]},
                review="Alex is in; draft the invitations.",
            )
        },
        clock=clock,
    )
    return await commander(state, agent).wake(SPACE, woke(("answer",), (ASK,)))


def test_a_dispatch_that_follows_an_answer_keeps_the_answer_it_serves() -> None:
    """The dispatch names the answer (#111), so its effects can be bound to it later."""
    proposal = asyncio.run(_dispatch_proposal())

    assert proposal.dispatch is not None
    assert proposal.dispatch.answers_to == (ASK,)
    assert ("answer", ASK) in [(ref.kind, ref.ref) for ref in proposal.basis]
