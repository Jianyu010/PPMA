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
        status=status,
        answer=answer,
        question=fields.pop("question", "Which dispatch did issue 685 mean?"),
        **fields,
    )


def test_how_an_ask_ended() -> None:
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


def test_recent_keeps_the_window_and_the_limit_newest_first() -> None:
    old = _ask("old", "silent", issued_at=NOW - timedelta(days=15))
    many = [_ask(f"n{i:02d}", "silent", issued_at=NOW - timedelta(minutes=i)) for i in range(12)]
    kept = recent(past_asks([old, *many]), NOW)
    assert [ask.id for ask in kept] == [f"n{i:02d}" for i in range(ASKED_LIMIT)]


def test_a_repeat_is_the_same_entry_or_nearly_the_same_question() -> None:
    asks = past_asks(
        [
            _ask("silent", "silent", about=("e1",)),
            _ask("answered", "settled", {"status": "executed"}, about=("e2",), question="Sat?"),
        ]
    )
    by_entry = repeated("Something else entirely?", ["e1"], asks)
    assert by_entry is not None
    assert by_entry.id == "silent"
    found = repeated("Which dispatch does issue 685 mean, please?", [], asks)
    assert found is not None
    assert found.id == "silent"
    # an answered ask is not withheld by the Core: a follow-up on its answer is fine (#494)
    assert repeated("Sat?", ["e2"], asks) is None
    assert repeated("Shall I book the court for Friday?", [], asks) is None


def test_similar_needs_half_the_words() -> None:
    assert similar("Which dispatch did you mean?", "Which dispatch did you mean here?")
    assert not similar("Which dispatch did you mean?", "Shall I move the run to Friday?")
    assert not similar("", "anything")
