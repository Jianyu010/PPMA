"""``asked``: how a ``ui.ask`` ended and which new ask repeats one left unanswered (#690)."""

from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.core.commander.asked import ASKED_LIMIT, past_asks, recent, repeated, similar
from ppma.core.commander.work import WorkRecord
from ppma_contracts.standard import UI_ASK, UI_NOTIFY

NOW = datetime(2026, 10, 18, 12, tzinfo=UTC)


def _ask(work_id: str, status: str, answer: Any = None, **fields: Any) -> WorkRecord:
    return WorkRecord(
        kind="command",
        id=work_id,
        target="inbox",
        type=fields.pop("type", UI_ASK),
        issued_at=fields.pop("issued_at", NOW - timedelta(hours=1)),
        answered_at=fields.pop("answered_at", NOW - timedelta(minutes=10) if answer else None),
        status=status,
        answer=answer,
        question=fields.pop("question", "Which dispatch did issue 685 mean?"),
        **fields,
    )


def test_how_an_ask_ended() -> None:
    answered_at = NOW - timedelta(minutes=10)
    asks = past_asks(
        [
            _ask("a", "open"),
            _ask("b", "silent"),
            _ask("c", "settled"),
            _ask("d", "answered", {"status": "dismissed", "result": None}),
            _ask("e", "settled", {"status": "expired", "result": None}),
            _ask("f", "settled", {"status": "executed", "result": {"answer": "later"}}),
            _ask("g", "settled", type=UI_NOTIFY),
        ]
    )
    assert {ask.id: ask.ended for ask in asks} == {
        "b": "silent",
        "c": "silent",
        "d": "dismissed",
        "e": "expired",
        "f": "answered",
    }
    by_id = {ask.id: ask for ask in asks}
    assert by_id["f"].answered_at == answered_at, "when the answer came in (#1046, rule 17)"
    assert by_id["b"].answered_at is None


def test_recent_keeps_the_window_and_the_limit_newest_first() -> None:
    old = _ask("old", "silent", issued_at=NOW - timedelta(days=15))
    many = [_ask(f"n{i:02d}", "silent", issued_at=NOW - timedelta(minutes=i)) for i in range(12)]
    kept = recent(past_asks([old, *many]), NOW)
    assert [ask.id for ask in kept] == [f"n{i:02d}" for i in range(ASKED_LIMIT)]


def test_a_repeat_asks_nearly_the_same() -> None:
    asks = past_asks(
        [
            _ask("silent", "silent", about=("e1",)),
            _ask("answered", "settled", {"status": "executed"}, about=("e2",), question="Sat?"),
        ]
    )
    found = repeated("Which dispatch does issue 685 refer to, please?", [], asks)
    assert found is not None
    assert found.id == "silent"
    # an answered ask is not withheld by the Core: a follow-up on its answer is fine (#494)
    assert repeated("Sat?", ["e2"], asks) is None
    assert repeated("Shall I book the court for Friday?", [], asks) is None


def test_sharing_an_entry_alone_is_not_a_repeat() -> None:
    # review F1: one dismissal must not close every question about a busy entry
    asks = past_asks([_ask("silent", "silent", about=("e1",), question="Move the run to Friday?")])
    assert repeated("Is the knee still sore?", ["e1"], asks) is None
    on_entry = repeated("Move Friday's swim instead?", ["e1"], asks)
    assert on_entry is not None
    assert on_entry.id == "silent"
    assert repeated("Move Friday's swim instead?", ["e9"], asks) is None


def test_short_different_questions_are_not_repeats() -> None:
    # review F2: two content words in common is not the same question
    assert not similar("Should I book the court?", "Should I book the room?")
    assert similar("Which dispatch did you mean?", "Which dispatch did you mean here?") is False
    assert similar(
        "Issue 685 names a dispatch I have no record of. Which dispatch did you mean?",
        "Which dispatch does issue 685 refer to? I have no record of it.",
    )
    assert not similar("", "anything")
