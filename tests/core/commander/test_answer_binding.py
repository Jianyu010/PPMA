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
SAM = "sam@example.com"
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


def _ask_delta(
    said: str = "Alex",
    *,
    option: int | None = None,
    options: tuple[str, ...] = (),
    about: tuple[str, ...] = (TENNIS,),
    question: str = QUESTION,
) -> Any:
    result: dict[str, Any] = {"answer": said}
    if option is not None:
        result["option_index"] = option
    return work_delta(
        ASK,
        about=list(about),
        status="answered",
        answer={"status": "executed", "result": result},
        target="inbox",
        type_=UI_ASK,
        question=question,
        options=options,
    )


def _mission_delta(*, about: tuple[str, ...] = (TENNIS,), status: str = "answered") -> Any:
    return work_delta(
        MISSION,
        about=list(about),
        kind="dispatch",
        status=status,
        answer=(
            {"outcome": "completed", "report": "Alex is free on Saturday."}
            if status == "answered"
            else None
        ),
        answers_to=[ASK],
    )


async def _proposal(
    answer: dict[str, Any],
    *,
    said: str = "Alex",
    option: int | None = None,
    options: tuple[str, ...] = (),
    kinds: tuple[str, ...] = ("mission_report",),
    refs: tuple[str, ...] = (MISSION,),
    contacts: tuple[tuple[str, str, str], ...] = (
        ("alex", "Alex", ALEX),
        ("jordan", "Jordan", JORDAN),
    ),
    mission_about: tuple[str, ...] = (TENNIS,),
    mission_status: str = "answered",
    ask_about: tuple[str, ...] = (TENNIS,),
    question: str = QUESTION,
) -> CommandProposal:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (mail_manifest(),))
    await seed(
        state,
        SPACE,
        [
            entry_delta(entry(TENNIS, "Tennis on Saturday")),
            *(entry_delta(contact(*person)) for person in contacts),
            _ask_delta(said, option=option, options=options, about=ask_about, question=question),
            _mission_delta(about=mission_about, status=mission_status),
            *cleared(MAIL),
        ],
    )
    agent = FakeAgent({"command.decide": answer}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke(kinds, refs))


def _unmet(proposal: CommandProposal) -> list[tuple[str, str | None]]:
    return [(ref.ref, ref.note) for ref in proposal.basis if ref.kind == "unmet"]


def _send(to: str) -> dict[str, Any]:
    """One ``mail.send`` command about the tennis entry."""
    return command(MAIL, SEND, {"to": to, "body": "Tennis Saturday?"}, about=[TENNIS])


def _plan(to: str) -> dict[str, Any]:
    """A one-step plan that sends the invitation to ``to``."""
    return {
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
                    "args": {"to": to, "body": "Tennis Saturday?"},
                },
            }
        ],
    }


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
    proposal = asyncio.run(_proposal(decide(plans=[_plan(JORDAN)])))

    assert proposal.plans == ()
    [(ref, note)] = _unmet(proposal)
    assert ref == "plan p1"
    assert note is not None
    assert "step invite: withheld by core rule 22" in note


def test_a_short_name_in_the_answer_is_enough() -> None:
    """A name is not required to be four letters long (#111 review F1: "Sam")."""
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send(SAM)]),
            said="Sam",
            contacts=(("alex", "Alex", ALEX), ("sam", "Sam", SAM)),
        )
    )

    (issued,) = proposal.commands
    assert issued.args["to"] == SAM


def test_a_name_the_answer_rules_out_is_not_authorized() -> None:
    """A clause that refuses what it names is no consent (#111 review F1: "not Jordan")."""
    proposal = asyncio.run(_proposal(decide(commands=[_send(JORDAN)]), said="Alex, not Jordan"))

    assert proposal.commands == ()
    [(ref, note)] = _unmet(proposal)
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert "core rule 22" in note
    assert JORDAN in note


def test_the_option_the_user_did_not_pick_is_no_authority() -> None:
    """The option the user picked is what they chose; the other one is the model's wording."""
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send(ALEX)]),
            said="Jordan",
            option=1,
            options=("Alex", "Jordan"),
        )
    )

    assert proposal.commands == ()
    [(ref, note)] = _unmet(proposal)
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert ALEX in note


def test_a_wake_after_the_answer_is_bound_too() -> None:
    """The mission's work is still on record, so its answer holds a later wake (#111 review F2)."""
    proposal = asyncio.run(
        _proposal(decide(commands=[_send(JORDAN)]), kinds=("user_request",), refs=(TENNIS,))
    )

    assert proposal.commands == ()
    notes = [(ref, note) for ref, note in _unmet(proposal) if note and "core rule 22" in note]
    [(ref, note)] = notes
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert JORDAN in note


def test_a_plan_installed_before_the_report_is_bound_too() -> None:
    """A plan installed while the mission's work is open is held to the same answer (F2)."""
    proposal = asyncio.run(
        _proposal(decide(plans=[_plan(JORDAN)]), kinds=("user_request",), refs=(TENNIS,))
    )

    assert proposal.plans == ()
    notes = [(ref, note) for ref, note in _unmet(proposal) if note and "core rule 22" in note]
    [(ref, note)] = notes
    assert ref == "plan p1"
    assert note is not None
    assert "step invite: withheld by core rule 22" in note


def test_a_send_on_the_answer_wake_is_bound_to_what_it_showed() -> None:
    """An effect decided on the answer itself acts on the answer, not on a wider plan (F2)."""
    proposal = asyncio.run(
        _proposal(decide(commands=[_send(JORDAN)]), kinds=("answer",), refs=(ASK,))
    )

    assert proposal.commands == ()
    [(ref, note)] = _unmet(proposal)
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert JORDAN in note


def test_a_recipient_named_by_display_name_is_recognized() -> None:
    """A tool that takes the display name still names the entry the answer did not (F3)."""
    proposal = asyncio.run(_proposal(decide(commands=[_send("Jordan")])))

    assert proposal.commands == ()
    [(ref, note)] = _unmet(proposal)
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert "'Jordan'" in note


def test_a_recipient_by_display_name_the_answer_named_goes_out() -> None:
    """The other half of F3: a display name is not refused for being a name."""
    proposal = asyncio.run(_proposal(decide(commands=[_send("Alex")])))

    (issued,) = proposal.commands
    assert issued.args["to"] == "Alex"


def test_a_recipient_in_the_dispatch_about_is_not_authorized() -> None:
    """The dispatch's about is the model's plan, not the user's consent (#111 review F4)."""
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send(JORDAN)]),
            mission_about=(TENNIS, "jordan"),
        )
    )

    assert proposal.commands == ()
    [(ref, note)] = _unmet(proposal)
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert "core rule 22" in note
    assert JORDAN in note


def test_a_running_mission_is_bound_before_it_reports() -> None:
    """An open dispatch is on record too: a widening while it runs is caught (#111 review F5)."""
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send(JORDAN)]),
            kinds=("user_request",),
            refs=(TENNIS,),
            mission_status="open",
        )
    )

    assert proposal.commands == ()
    notes = [(ref, note) for ref, note in _unmet(proposal) if note and "core rule 22" in note]
    [(ref, note)] = notes
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert JORDAN in note


def test_an_effect_that_names_no_entry_is_bound_too() -> None:
    """An effect cannot opt out of rule 22 by leaving ``about`` empty (#111 review F6)."""
    proposal = asyncio.run(
        _proposal(
            decide(
                commands=[command(MAIL, SEND, {"to": JORDAN, "body": "Tennis Saturday?"}, about=[])]
            ),
            kinds=("user_request",),
            refs=(TENNIS,),
        )
    )

    assert proposal.commands == ()
    notes = [(ref, note) for ref, note in _unmet(proposal) if note and "core rule 22" in note]
    [(ref, note)] = notes
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert JORDAN in note


def test_a_name_that_is_a_prefix_of_another_does_not_reach_it() -> None:
    """A word that names one entry is not a prefix of another's name (#111 review F7)."""
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send("alexandra@example.com")]),
            contacts=(
                ("alex", "Alex", ALEX),
                ("alexandra", "Alexandra", "alexandra@example.com"),
            ),
        )
    )

    assert proposal.commands == ()
    [(ref, note)] = _unmet(proposal)
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert "alexandra@example.com" in note


def test_a_common_word_of_a_claim_is_no_authority() -> None:
    """A lowercase word of the answer does not name a claim by its start (#111 review F7)."""
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send("daniel@example.com")]),
            said="dan",
            contacts=(
                ("dan", "Dan", "dan@example.com"),
                ("daniel", "Daniel", "daniel@example.com"),
            ),
        )
    )

    assert proposal.commands == ()
    [(ref, note)] = _unmet(proposal)
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert "daniel@example.com" in note


def test_a_phrase_that_refuses_a_name_is_no_consent() -> None:
    """'instead of', 'rather than', 'other than' refuse as plainly as 'not' (#111 review F1)."""
    for said in ("Alex instead of Jordan", "Alex rather than Jordan", "Alex, other than Jordan"):
        proposal = asyncio.run(_proposal(decide(commands=[_send(JORDAN)]), said=said))

        assert proposal.commands == (), said
        [(ref, note)] = _unmet(proposal)
        assert ref == f"{MAIL}.{SEND}"
        assert note is not None
        assert JORDAN in note
        assert proposal.commands == ()


def test_a_refusal_that_does_not_govern_the_name_leaves_it_authorized() -> None:
    """'Alex isn't busy' refuses nothing about Alex, so the invitation goes (F1)."""
    proposal = asyncio.run(
        _proposal(decide(commands=[_send(ALEX)]), said="Alex isn't busy, invite him")
    )

    (issued,) = proposal.commands
    assert issued.args["to"] == ALEX


async def _two_answer_proposal(answer: dict[str, Any]) -> CommandProposal:
    """Two missions on record, each with its own answered ask (the first is the choir one)."""
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (mail_manifest(),))
    await seed(
        state,
        SPACE,
        [
            entry_delta(entry(TENNIS, "Tennis on Saturday")),
            entry_delta(entry("s2", "Choir on Sunday")),
            entry_delta(contact("alex", "Alex", ALEX)),
            entry_delta(contact("jordan", "Jordan", JORDAN)),
            work_delta(
                "ask2",
                about=["s2"],
                status="answered",
                answer={"status": "executed", "result": {"answer": "Alex"}},
                target="inbox",
                type_=UI_ASK,
                question="Who sings?",
            ),
            work_delta(
                "d2",
                about=["s2"],
                kind="dispatch",
                status="answered",
                answer={"outcome": "completed", "report": "Alex sings."},
                answers_to=["ask2"],
            ),
            _ask_delta(),
            _mission_delta(),
            *cleared(MAIL),
        ],
    )
    agent = FakeAgent({"command.decide": answer}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke(("user_request",), (TENNIS,)))


def test_the_refusal_names_the_ask_of_the_mission_it_serves() -> None:
    """The note names the answer to the tennis mission, not another mission's (#111 review F8)."""
    proposal = asyncio.run(_two_answer_proposal(decide(commands=[_send(JORDAN)])))

    assert proposal.commands == ()
    notes = [(ref, note) for ref, note in _unmet(proposal) if note and "core rule 22" in note]
    [(ref, note)] = notes
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert f"ask {ASK}" in note
    assert "ask2" not in note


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


def test_an_address_in_the_answer_names_the_person_it_belongs_to() -> None:
    """An answer written as an address is one word, not two split at the dot (#111 review F11)."""
    proposal = asyncio.run(_proposal(decide(commands=[_send(ALEX)]), said=ALEX))

    (issued,) = proposal.commands
    assert issued.args["to"] == ALEX


def test_an_answer_option_that_is_an_address_names_its_person() -> None:
    """An address offered as an option is the address the user picked (#111 review F11)."""
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send(ALEX)]),
            said=ALEX,
            option=0,
            options=(ALEX, JORDAN),
        )
    )

    (issued,) = proposal.commands
    assert issued.args["to"] == ALEX


def test_an_ask_about_the_recipient_is_no_authority() -> None:
    """The ask's ``about`` is the model's writing: the user never sees it (#111 review F9)."""
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send(JORDAN)]),
            ask_about=(TENNIS, "jordan"),
        )
    )

    assert proposal.commands == ()
    [(ref, note)] = _unmet(proposal)
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert "core rule 22" in note
    assert JORDAN in note


def test_a_refusal_to_the_question_names_no_one() -> None:
    """'No' to 'Should I email Jordan?' consents to nothing the question named (F13)."""
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send(JORDAN)]),
            said="No",
            question="Should I email Jordan?",
        )
    )

    assert proposal.commands == ()
    notes = [(ref, note) for ref, note in _unmet(proposal) if note and "core rule 22" in note]
    [(ref, note)] = notes
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert JORDAN in note


def test_a_partial_refusal_withholds_the_person_it_names() -> None:
    """'Yes, but not Jordan' agrees and refuses him in one breath: he is no consent (F13)."""
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send(JORDAN)]),
            said="Yes, but not Jordan",
            question="Should I email Jordan?",
        )
    )

    assert proposal.commands == ()
    notes = [(ref, note) for ref, note in _unmet(proposal) if note and "core rule 22" in note]
    [(ref, note)] = notes
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert JORDAN in note


def test_yes_to_a_question_that_names_the_recipient_consents_to_him() -> None:
    """The other half of F13: an answer that names nobody still consents to what it read."""
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send(JORDAN)]),
            said="Yes",
            question="Should I email Jordan?",
        )
    )

    (issued,) = proposal.commands
    assert issued.args["to"] == JORDAN


def test_one_missions_answer_does_not_authorize_another_missions_recipient() -> None:
    """Two missions, two answers: each effect is held to its own mission's (#111 review F10)."""
    proposal = asyncio.run(_two_report_proposal(decide(commands=[_send(JORDAN)])))

    assert proposal.commands == ()
    notes = [(ref, note) for ref, note in _unmet(proposal) if note and "core rule 22" in note]
    [(ref, note)] = notes
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert f"ask {ASK}" in note
    assert "ask2" not in note


def test_a_name_that_is_a_prefix_of_another_does_not_hold_its_own() -> None:
    """``Alex`` names Alex exactly, so Alexandra's name starting that way is nothing (F12)."""
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send("Alex")]),
            contacts=(
                ("alex", "Alex", ALEX),
                ("alexandra", "Alexandra", "alexandra@example.com"),
            ),
        )
    )

    (issued,) = proposal.commands
    assert issued.args["to"] == "Alex"


def test_an_effect_that_binds_about_away_is_bound_too() -> None:
    """``about`` is model-written: binding it off the mission is no escape (#111 review F6)."""
    proposal = asyncio.run(
        _proposal(
            decide(
                commands=[
                    command(
                        MAIL,
                        SEND,
                        {"to": JORDAN, "body": "Tennis Saturday?"},
                        about=["jordan"],
                    )
                ]
            ),
            kinds=("user_request",),
            refs=(TENNIS,),
        )
    )

    assert proposal.commands == ()
    notes = [(ref, note) for ref, note in _unmet(proposal) if note and "core rule 22" in note]
    [(ref, note)] = notes
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert JORDAN in note


async def _two_report_proposal(
    answer: dict[str, Any],
    *,
    kinds: tuple[str, ...] = ("mission_report",),
    refs: tuple[str, ...] = (MISSION,),
) -> CommandProposal:
    """The tennis mission reports while the choir mission's answer, naming Jordan, is on record."""
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (mail_manifest(),))
    await seed(
        state,
        SPACE,
        [
            entry_delta(entry(TENNIS, "Tennis on Saturday")),
            entry_delta(entry("s2", "Choir on Sunday")),
            entry_delta(contact("alex", "Alex", ALEX)),
            entry_delta(contact("jordan", "Jordan", JORDAN)),
            work_delta(
                "ask2",
                about=["s2"],
                status="answered",
                answer={"status": "executed", "result": {"answer": "Jordan"}},
                target="inbox",
                type_=UI_ASK,
                question="Who sings?",
            ),
            work_delta(
                "d2",
                about=["s2"],
                kind="dispatch",
                status="answered",
                answer={"outcome": "completed", "report": "Jordan sings."},
                answers_to=["ask2"],
            ),
            _ask_delta(),
            _mission_delta(),
            *cleared(MAIL),
        ],
    )
    agent = FakeAgent({"command.decide": answer}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke(kinds, refs))


def test_a_refusal_by_short_name_withholds_the_person_the_question_names() -> None:
    """The answer's refusal is resolved like its consent: "not Sam" is not consent to Samantha.

    "Yes, but not Sam" is no denial, so ``asked.refuses`` leaves the question standing as what
    the user consented to; the person it names must still be withheld when the answer refused
    them by another form (#111 review F14).
    """
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send(SAM)]),
            said="Yes, but not Sam",
            question="Should I invite Samantha?",
            contacts=(("samantha", "Samantha", SAM),),
        )
    )

    assert proposal.commands == ()
    notes = [(ref, note) for ref, note in _unmet(proposal) if note and "core rule 22" in note]
    [(ref, note)] = notes
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert SAM in note


def test_a_refusal_of_one_name_does_not_withhold_the_one_it_prefixes() -> None:
    """With both Sam and Samantha active, "not Sam" refuses Sam alone (#111 review F16).

    The question named both, so the answer consents to Samantha — and refusing one name must not
    reach a differently named person by its prefix, exactly as consent does not.
    """
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send("samantha@example.com")]),
            said="Yes, but not Sam",
            question="Should I invite Sam or Samantha?",
            contacts=(
                ("sam", "Sam", SAM),
                ("samantha", "Samantha", "samantha@example.com"),
            ),
        )
    )

    (issued,) = proposal.commands
    assert issued.args["to"] == "samantha@example.com"


def test_a_refusal_of_a_short_name_withholds_the_one_the_question_names() -> None:
    """A different exact namesake does not capture the refusal (#111 review F18).

    With both Sam and Samantha active, "Yes, but not Sam" to "Should I invite Samantha?" refuses
    the person the question named: the exact "Sam" is not someone that question named, so the
    refusal still resolves to Samantha by her prefix.
    """
    proposal = asyncio.run(
        _proposal(
            decide(commands=[_send("samantha@example.com")]),
            said="Yes, but not Sam",
            question="Should I invite Samantha?",
            contacts=(
                ("sam", "Sam", SAM),
                ("samantha", "Samantha", "samantha@example.com"),
            ),
        )
    )

    assert proposal.commands == ()
    notes = [(ref, note) for ref, note in _unmet(proposal) if note and "core rule 22" in note]
    [(ref, note)] = notes
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert "samantha@example.com" in note


def test_a_coalesced_wake_keeps_the_recipient_its_own_mission_named() -> None:
    """Two missions report on one wake: an effect bound to one of them keeps its recipient (F15).

    The tennis mission's answer named Alex and the choir mission's named Jordan. An effect about
    the choir's work is the choir answer's to authorize, so a send to Jordan does not become
    withheld merely because the tennis report arrived in the same wake.
    """
    proposal = asyncio.run(
        _two_report_proposal(
            decide(
                commands=[
                    command(MAIL, SEND, {"to": JORDAN, "body": "Choir Sunday?"}, about=["s2"])
                ]
            ),
            kinds=("mission_report", "answer"),
            refs=(MISSION, "d2"),
        )
    )

    (issued,) = proposal.commands
    assert issued.args["to"] == JORDAN


def test_a_coalesced_wake_keeps_each_missions_consent_apart() -> None:
    """Two missions' answers on one wake authorize only what both named (#111 review F10)."""
    proposal = asyncio.run(
        _two_report_proposal(
            decide(commands=[_send(JORDAN)]),
            kinds=("mission_report", "answer"),
            refs=(MISSION, "d2"),
        )
    )

    assert proposal.commands == ()
    notes = [(ref, note) for ref, note in _unmet(proposal) if note and "core rule 22" in note]
    [(ref, note)] = notes
    assert ref == f"{MAIL}.{SEND}"
    assert note is not None
    assert JORDAN in note
