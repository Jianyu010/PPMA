"""Rule 18 (#1091): a notice does not claim an effect before its outcome says it ran.

In the same decision PPMA issued ``eventkit.move_block`` and a model-written ``ui.notify`` saying
the tennis match was cleared; the command then failed. The Core now withholds a model notice
about the work an effect command changes, and on a failed outcome of a command the user chose
through an answer it sends one plain-words failure notice — even when ``RECENT_FAILURES`` keeps
the model from asking again.
"""

import asyncio

from ppma.core.commander.assemble import FAILED_EFFECT_TITLE, WAITING_FOR_EFFECT
from ppma.core.commander.proposal import CommandProposal
from ppma.core.decisions import Delta
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.storage.adapters.memory import InMemoryStateStore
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


def _answered_ask(answered: float = -5) -> Delta:
    ask = work_delta(
        "a1",
        about=("s1",),
        status="settled",
        answer={"status": "executed", "result": {"answer": "yes, clear it"}},
        type_=UI_ASK,
        question=QUESTION,
    )
    return _timed(ask, answered - 1, answered)


def _failed(work_id: str = "f1", *, issued: float = -4, answered: float = -3) -> Delta:
    return _timed(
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


async def _assemble(answer: dict[str, object], *records: Delta) -> CommandProposal:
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
    assert draft.args["body"] == "PPMA could not do what you chose: the calendar refused it"
    assert draft.args["severity"] == "warning"
    assert draft.about == ("s1",)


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
                _failed("f1", issued=-4, answered=-3),
                _failed("f2", issued=-2, answered=-1),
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
            _failed(issued=-5, answered=-1),
        )
    )
    assert proposal.commands == ()
