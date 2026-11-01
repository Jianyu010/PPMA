"""Rule 18 (#1091): a notice does not claim an effect before its outcome says it ran.

In the same decision PPMA issued ``eventkit.move_block`` and a model-written ``ui.notify`` saying
the tennis match was cleared; the command then failed. The Core now withholds a model notice
about the work an effect command changes, and on a failed outcome of a command the user chose
through an answer it sends one plain-words failure notice — even when ``RECENT_FAILURES`` keeps
the model from asking again.
"""

import asyncio
from typing import Any

import pytest

from ppma.core.commander import assemble
from ppma.core.commander.assemble import (
    FAILED_EFFECT_TITLE,
    WAITING_FOR_EFFECT,
    WITHHELD_EFFECT_NOTE,
    WITHHELD_EFFECT_TITLE,
    withheld_body,
)
from ppma.core.commander.proposal import CommandProposal
from ppma.core.decisions import Delta
from ppma.core.flow.check import RULE as FLOW_RULE
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect
from ppma_contracts.standard import UI_ASK, UI_NOTIFY
from tests.core.commander.helpers import (
    HEALTH,
    RECORD_ECG,
    SPACE,
    at,
    clock,
    command,
    commander,
    decide,
    entry,
    entry_delta,
    health_manifest,
    seed,
    seed_system,
    woke,
    work_delta,
)

QUESTION = "Should I clear the tennis match from Saturday?"


def _timed(delta: Delta, issued: float, answered: float) -> Delta:
    assert delta.value is not None
    value = {
        **delta.value,
        "issued_at": at(issued).isoformat(),
        "answered_at": at(answered).isoformat(),
    }
    return Delta(key=delta.key, value=value)


def _answered_ask(answered: float = -5, work_id: str = "a1") -> Delta:
    ask = work_delta(
        work_id,
        about=("s1",),
        status="settled",
        answer={"status": "executed", "result": {"answer": "yes, clear it"}},
        type_=UI_ASK,
        question=QUESTION,
    )
    return _timed(ask, answered - 1, answered)


def _failed(
    work_id: str = "f1",
    *,
    issued: float = -4,
    answered: float = -3,
    answers_to: tuple[str, ...] = ("a1",),
) -> Delta:
    delta = _timed(
        work_delta(
            work_id,
            about=("s1",),
            status="answered",
            answer={"status": "failed", "result": {"error": "the calendar refused it"}},
            type_=RECORD_ECG,
        ),
        issued,
        answered,
    )
    assert delta.value is not None
    return Delta(key=delta.key, value={**delta.value, "answers_to": list(answers_to)})


async def _assemble(answer: dict[str, object] | Exception, *records: Delta) -> CommandProposal:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (health_manifest(),))
    await seed(state, SPACE, [entry_delta(entry("s1")), *records])
    agent = FakeAgent({"command.decide": answer}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke(("outcome",), ("f1",)))


def test_a_notice_cannot_claim_an_effect_in_the_same_decision() -> None:
    claim = command(
        HEALTH,
        UI_NOTIFY,
        {"title": "Tennis cleared", "body": "Tennis cleared. I removed the tennis match."},
        about=("s1",),
    )
    proposal = asyncio.run(
        _assemble(
            decide(commands=[command(HEALTH, RECORD_ECG, {"lead": "I"}, about=("s1",)), claim])
        )
    )
    assert [draft.type for draft in proposal.commands] == [RECORD_ECG]
    assert any(
        ref.ref == f"{HEALTH}.{UI_NOTIFY}" and ref.note == WAITING_FOR_EFFECT
        for ref in proposal.basis
        if ref.kind == "unmet"
    )


def test_a_notice_about_other_work_still_goes_out() -> None:
    telling = command(
        HEALTH,
        UI_NOTIFY,
        {"title": "Sleep", "body": "Your sleep was short too."},
        about=("s2",),
    )
    state = InMemoryStateStore(clock=clock)

    async def run() -> CommandProposal:
        await seed_system(state, (health_manifest(),))
        await seed(
            state,
            SPACE,
            [entry_delta(entry("s1")), entry_delta(entry("s2", "Sleeps badly"))],
        )
        agent = FakeAgent(
            {
                "command.decide": decide(
                    commands=[command(HEALTH, RECORD_ECG, {"lead": "I"}, about=("s1",)), telling]
                )
            },
            clock=clock,
        )
        return await commander(state, agent).wake(SPACE, woke())

    proposal = asyncio.run(run())
    assert [draft.type for draft in proposal.commands] == [RECORD_ECG, UI_NOTIFY]


def test_a_failed_command_the_user_chose_gets_one_plain_notice() -> None:
    proposal = asyncio.run(
        _assemble(decide(silence="the model stays quiet"), _answered_ask(), _failed())
    )
    (draft,) = [c for c in proposal.commands if c.type == UI_NOTIFY]
    assert draft.target == HEALTH
    assert draft.args["title"] == FAILED_EFFECT_TITLE
    assert draft.args["body"] == (
        "Health did not confirm the change you chose (\u201cyes, clear it\u201d). "
        "Ask me to try again, or make the change yourself."
    )
    assert "refused" not in str(draft.args["body"])
    assert "Nothing was changed" not in str(draft.args["body"])
    assert draft.args["severity"] == "warning"
    assert draft.about == ("s1",)


def test_a_failed_decide_on_the_outcome_wake_still_delivers_failure_notice() -> None:
    proposal = asyncio.run(
        _assemble(RuntimeError("time budget exceeded"), _answered_ask(), _failed())
    )
    (draft,) = [c for c in proposal.commands if c.type == UI_NOTIFY]
    assert draft.target == HEALTH
    assert draft.args["title"] == FAILED_EFFECT_TITLE
    assert draft.args["body"] == (
        "Health did not confirm the change you chose (\u201cyes, clear it\u201d). "
        "Ask me to try again, or make the change yourself."
    )
    assert draft.args["severity"] == "warning"
    assert draft.about == ("s1",)
    assert proposal.skipped is None
    assert any(
        ref.kind == "failure" and "time budget exceeded" in (ref.note or "")
        for ref in proposal.basis
    )


def test_failed_outcome_assembly_exception_falls_back_to_skipped_proposal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _raise(*args: Any, **kwargs: Any) -> None:
        raise ValueError("broken assembly")

    monkeypatch.setattr(assemble, "assemble_failed_outcome", _raise)
    proposal = asyncio.run(_assemble(RuntimeError("decide crashed"), _answered_ask(), _failed()))
    assert proposal.skipped is not None
    assert "decide crashed" in proposal.skipped
    assert proposal.commands == ()


def test_the_second_failure_is_told_too() -> None:
    state = InMemoryStateStore(clock=clock)

    async def run() -> tuple[CommandProposal, CommandProposal]:
        await seed_system(state, (health_manifest(),))
        await seed(
            state,
            SPACE,
            [
                entry_delta(entry("s1")),
                _answered_ask(),
                _answered_ask(-2.5, "a2"),
                _failed("f1", issued=-4, answered=-3),
                _failed("f2", issued=-2, answered=-1, answers_to=("a2",)),
            ],
        )
        agent = FakeAgent({"command.decide": decide(silence="do not ask again")}, clock=clock)
        first = await commander(state, agent).wake(SPACE, woke(("outcome",), ("f1",)))
        second = await commander(state, agent).wake(SPACE, woke(("outcome",), ("f2",)))
        return first, second

    first, second = asyncio.run(run())
    for proposal in (first, second):
        (notice,) = proposal.commands
        assert notice.type == UI_NOTIFY
        assert notice.args["title"] == FAILED_EFFECT_TITLE


def test_a_failure_of_a_command_issued_before_the_answer_is_not_told() -> None:
    proposal = asyncio.run(
        _assemble(
            decide(silence="nothing to add"),
            _answered_ask(answered=-2),
            _failed(issued=-5, answered=-1, answers_to=()),
        )
    )
    assert proposal.commands == ()


def test_a_later_command_on_the_same_work_is_not_told_as_the_users_choice() -> None:
    """#1099 review F2: issued on another trigger, not on the answer, it is no choice of theirs."""
    proposal = asyncio.run(
        _assemble(
            decide(silence="nothing to add"),
            _answered_ask(),
            _failed(issued=-2, answered=-1, answers_to=()),
        )
    )
    assert proposal.commands == ()


def test_an_inbox_notice_with_no_entry_cannot_claim_an_effect_either() -> None:
    """#1099 review F4: the model left ``about`` out; the inbox notice is held like the rest."""
    claim = command(
        "inbox", UI_NOTIFY, {"title": "Done", "body": "I removed the tennis match."}, about=()
    )
    proposal = asyncio.run(
        _assemble(
            decide(commands=[command(HEALTH, RECORD_ECG, {"lead": "I"}, about=("s1",)), claim])
        )
    )
    assert [draft.type for draft in proposal.commands] == [RECORD_ECG]


def test_a_bare_tool_name_is_an_effect_too() -> None:
    """#1099 review F5: ``record_ecg`` is read as ``health.record_ecg`` and issued as an effect."""
    claim = command(HEALTH, UI_NOTIFY, {"title": "Done", "body": "ECG recorded."}, about=("s1",))
    proposal = asyncio.run(
        _assemble(
            decide(commands=[command(HEALTH, "record_ecg", {"lead": "I"}, about=("s1",)), claim])
        )
    )
    assert [draft.type for draft in proposal.commands] == [RECORD_ECG]


def test_a_notice_is_replaced_when_the_effect_beside_it_is_withheld() -> None:
    """#1099 review F7, #1765: an effect the Core withholds (here: its premise is not on the
    surface) must not leave the user with neither, nor with a model notice that may announce it:
    the Core tells them in plain words that it did not go ahead."""
    bad = {**command(HEALTH, RECORD_ECG, {"lead": "I"}, about=("s1",)), "premises": ["gone"]}
    notice = command(
        HEALTH, UI_NOTIFY, {"title": "Heads up", "body": "Recording now."}, about=("s1",)
    )
    proposal = asyncio.run(_assemble(decide(commands=[bad, notice])))
    (draft,) = proposal.commands
    assert draft.type == UI_NOTIFY
    assert draft.args["title"] == WITHHELD_EFFECT_TITLE
    assert "\u201crecord ecg\u201d" in str(draft.args["body"])


def test_the_core_does_not_repeat_a_failure_the_model_already_tells() -> None:
    """#1099 review F8: one notice about the failed work, not two."""
    telling = command(
        HEALTH,
        UI_NOTIFY,
        {"title": "Did not work", "body": "The ECG did not record."},
        about=("s1",),
    )
    proposal = asyncio.run(_assemble(decide(commands=[telling]), _answered_ask(), _failed()))
    assert [draft.type for draft in proposal.commands] == [UI_NOTIFY]
    assert proposal.commands[0].args["title"] == "Did not work"


def test_a_notice_naming_no_surface_entry_is_held_like_an_unbound_one() -> None:
    """#1099 review F12: an `about` that keeps nothing counts as unbound, not as other work."""
    claim = command(HEALTH, UI_NOTIFY, {"title": "Done", "body": "ECG recorded."}, about=("nope",))
    proposal = asyncio.run(
        _assemble(
            decide(commands=[command(HEALTH, RECORD_ECG, {"lead": "I"}, about=("s1",)), claim])
        )
    )
    assert [draft.type for draft in proposal.commands] == [RECORD_ECG]


def test_an_unrelated_unbound_notice_does_not_silence_the_failure_notice() -> None:
    """#1099 review F14: only a notice about the failed work spares the Core's own."""
    unrelated = command(
        HEALTH, UI_NOTIFY, {"title": "Heads up", "body": "Sleep was short."}, about=()
    )
    proposal = asyncio.run(_assemble(decide(commands=[unrelated]), _answered_ask(), _failed()))
    titles = [draft.args["title"] for draft in proposal.commands]
    assert FAILED_EFFECT_TITLE in titles


CLAIM_READING = "health.claim_reading"


def _claiming_manifest() -> AppManifest:
    """Health with a claim tool: a hold change, which ``_is_effect`` does not count (#1765)."""
    manifest = health_manifest()
    claim = ToolDecl(
        name=CLAIM_READING,
        description="Take the reading for PPMA.",
        input_schema={"type": "object"},
        effect=ToolEffect.UPDATE,
        reversible=True,
        holding="claim",
    )
    return manifest.model_copy(update={"tools": (*manifest.tools, claim)})


async def _assemble_with_claim(commands: list[dict[str, object]]) -> CommandProposal:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (_claiming_manifest(),))
    await seed(state, SPACE, [entry_delta(entry("s1")), entry_delta(entry("s2", "Sleeps badly"))])
    agent = FakeAgent({"command.decide": decide(commands=commands)}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke())


TAKING_IT_ON = {"title": "Taking it on", "body": "I'm taking it on and will come back."}


def test_a_notice_about_a_withheld_claim_is_replaced_by_the_cores_own() -> None:
    """#1765: the claim was withheld, so "I'm taking it on" is not true and does not go out; the
    Core says in plain words that PPMA did not go ahead, never the model's text."""
    claim = {**command(HEALTH, CLAIM_READING, {}, about=("s1",)), "premises": ["gone"]}
    notice = command(HEALTH, UI_NOTIFY, TAKING_IT_ON, about=("s1",))
    proposal = asyncio.run(_assemble_with_claim([claim, notice]))
    (draft,) = proposal.commands
    assert draft.type == UI_NOTIFY
    assert draft.args["title"] == WITHHELD_EFFECT_TITLE
    assert draft.args["body"] == (
        "I meant to use Health's \u201cclaim reading\u201d for this, but did not: "
        "it did not pass PPMA's checks. Why? shows which one."
    )
    assert "taking it on" not in str(draft.args).lower()
    assert draft.about == ("s1",)
    assert any(
        ref.ref == f"{HEALTH}.{UI_NOTIFY}" and ref.note == WITHHELD_EFFECT_NOTE
        for ref in proposal.basis
        if ref.kind == "unmet"
    )


def test_two_notices_about_one_withheld_claim_get_one_core_notice() -> None:
    claim = {**command(HEALTH, CLAIM_READING, {}, about=("s1",)), "premises": ["gone"]}
    first = command(HEALTH, UI_NOTIFY, TAKING_IT_ON, about=("s1",))
    second = command(HEALTH, UI_NOTIFY, {"title": "More", "body": "Starting now."}, about=())
    proposal = asyncio.run(_assemble_with_claim([claim, first, second]))
    assert [draft.args["title"] for draft in proposal.commands] == [WITHHELD_EFFECT_TITLE]


def test_a_claim_that_goes_out_leaves_its_notice_alone() -> None:
    """A claim is a hold change, not an effect: the model's notice beside it is unchanged."""
    claim = command(HEALTH, CLAIM_READING, {}, about=("s1",))
    notice = command(HEALTH, UI_NOTIFY, TAKING_IT_ON, about=("s1",))
    proposal = asyncio.run(_assemble_with_claim([claim, notice]))
    assert [draft.type for draft in proposal.commands] == [CLAIM_READING, UI_NOTIFY]
    assert proposal.commands[1].args == TAKING_IT_ON


def test_a_notice_about_other_work_than_a_withheld_claim_goes_out_unchanged() -> None:
    claim = {**command(HEALTH, CLAIM_READING, {}, about=("s1",)), "premises": ["gone"]}
    other = {"title": "Sleep", "body": "Your sleep was short too."}
    proposal = asyncio.run(
        _assemble_with_claim([claim, command(HEALTH, UI_NOTIFY, other, about=("s2",))])
    )
    (draft,) = proposal.commands
    assert draft.args == other


def test_a_notice_with_no_effect_beside_it_goes_out_unchanged() -> None:
    proposal = asyncio.run(
        _assemble_with_claim([command(HEALTH, UI_NOTIFY, TAKING_IT_ON, about=("s1",))])
    )
    (draft,) = proposal.commands
    assert draft.args == TAKING_IT_ON


@pytest.mark.parametrize(
    ("reason", "why"),
    [
        (
            f"{FLOW_RULE}: health from health is not cleared for code: the owner denied it",
            "your privacy settings do not let Code see what this needs",
        ),
        (
            "withheld by core rule 15: the issue is held by someone else; it is theirs to do",
            "someone else is already on this work",
        ),
        ("withheld: premise 'gone' names no live entry", "it did not pass PPMA's checks"),
    ],
)
def test_the_withheld_notice_names_the_reason_in_plain_words(reason: str, why: str) -> None:
    body = withheld_body(reason, "Code", "code.claim_issue")
    assert why in body
    assert "health from health" not in body
