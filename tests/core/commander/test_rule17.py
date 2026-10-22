"""Rule 17 (#1046): an ask whose answer PPMA could not act on is not asked again."""

import asyncio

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
    shell_manifest,
    woke,
    work_delta,
)

QUESTION = "Who should take the review forward, or can PPMA take it?"


def _at(delta: Delta, issued: float, answered: float, **more: object) -> Delta:
    assert delta.value is not None
    value = {**delta.value, "issued_at": at(issued).isoformat()}
    value["answered_at"] = at(answered).isoformat()
    return Delta(key=delta.key, value={**value, **more})


def _answered_ask() -> Delta:
    ask = work_delta(
        "a1",
        about=("s1",),
        status="settled",
        answer={"status": "executed", "result": {"answer": "PPMA cannot do that now"}},
        type_=UI_ASK,
    )
    return _at(ask, -6, -5, question=QUESTION)


def _failed(type_: str) -> Delta:
    failed = work_delta(
        "f1", about=("s1",), status="settled", answer={"status": "failed"}, type_=type_
    )
    return _at(failed, -4, -3)


async def _wake(failure: Delta, about: tuple[str, ...], *more: Delta) -> CommandProposal:
    state = InMemoryStateStore(clock=clock)
    await seed_system(state, (health_manifest(), shell_manifest()), usage={HEALTH: "Health app."})
    entries = [entry_delta(entry("s1")), entry_delta(entry("s2", "Sleeps badly"))]
    await seed(state, SPACE, [*entries, _answered_ask(), failure, *more])
    ask = command(HEALTH, UI_ASK, {"question": QUESTION}, about=about)
    agent = FakeAgent({"command.decide": decide(commands=[ask])}, clock=clock)
    return await commander(state, agent).wake(SPACE, woke(refs=about))


def _withheld(proposal: CommandProposal) -> bool:
    return any("could not act on" in (ref.note or "") for ref in proposal.basis)


def test_the_same_question_on_another_entry_is_withheld() -> None:
    """#1067 review F3: nearly the same question is a repeat on any entry."""
    proposal = asyncio.run(_wake(_failed(RECORD_ECG), ("s2",)))
    assert proposal.commands == ()
    assert _withheld(proposal)


def test_a_failed_notice_does_not_withhold_an_ask() -> None:
    """#1067 review F4: telling the user is not acting on an answer."""
    proposal = asyncio.run(_wake(_failed(UI_NOTIFY), ("s1",)))
    assert [c.type for c in proposal.commands] == [UI_ASK]
    assert not _withheld(proposal)


def test_newer_asks_never_push_the_answered_one_out() -> None:
    """#1067 review F5: rule 17 reads every ask of the window, not the ``ASKED`` block's ten."""
    newer = [
        _at(
            work_delta(f"n{i:02d}", about=("s2",), status="silent", type_=UI_ASK),
            -2,
            -1,
            question=f"Unrelated question number {i} about sleep?",
        )
        for i in range(12)
    ]
    proposal = asyncio.run(_wake(_failed(RECORD_ECG), ("s1",), *newer))
    assert proposal.commands == ()
    assert _withheld(proposal)


def test_an_older_unanswered_ask_still_stops_a_repeat() -> None:
    """#1067 review F6: the #690 asked-before check reads the whole window too."""
    silent = _at(
        work_delta("old", about=("s1",), status="silent", type_=UI_ASK), -8, -7, question=QUESTION
    )
    newer = [
        _at(
            work_delta(f"n{i:02d}", about=("s2",), status="silent", type_=UI_ASK),
            -2,
            -1,
            question=f"Unrelated question number {i} about sleep?",
        )
        for i in range(12)
    ]
    done = work_delta("f1", about=("s9",), status="settled", answer={"status": "executed"})
    ok = _at(done, -4, -3)
    proposal = asyncio.run(_wake(ok, ("s1",), silent, *newer))
    assert proposal.commands == ()
    assert any("left silent" in (ref.note or "") for ref in proposal.basis)
