"""``work.closed``: which finished records a Commander decision closes (#377, #252)."""

from datetime import UTC, datetime

from ppma.core.commander.work import WorkRecord, answer_sources, closed
from ppma.core.surface.entry import EventSource

NOW = datetime(2026, 10, 17, 12, 0, tzinfo=UTC)


def _record(work_id: str, status: str, decision_id: str = "d1") -> WorkRecord:
    return WorkRecord.model_validate(
        {
            "kind": "command",
            "id": work_id,
            "issued_at": NOW.isoformat(),
            "status": status,
            "decision_id": decision_id,
        }
    )


def _by_id(*records: WorkRecord) -> dict[str, WorkRecord]:
    return {record.id: record for record in records}


def test_answered_and_silent_records_are_settled() -> None:
    answered, silent = _record("c1", "answered"), _record("c2", "silent")
    result = closed([answered, silent], _by_id(answered, silent), at=NOW)
    assert [(record.id, record.status, record.settled_at) for record in result] == [
        ("c1", "settled", NOW),
        ("c2", "settled", NOW),
    ]


def test_open_work_is_never_closed() -> None:
    pending = _record("c1", "open")
    assert closed([pending], _by_id(pending), at=NOW) == []


def test_an_answer_waits_while_its_decision_still_has_open_work() -> None:
    # #252: a mission held for two queries is dispatched on the wake that shows both answers.
    first, second = _record("q1", "answered"), _record("q2", "open")
    assert closed([first], _by_id(first, second), at=NOW) == []
    other = _record("c9", "answered", decision_id="d2")
    assert [
        record.id for record in closed([first, other], _by_id(first, second, other), at=NOW)
    ] == ["c9"]


def test_a_record_without_a_decision_closes_alone() -> None:
    answered, pending = _record("c1", "answered", decision_id=""), _record("c2", "open", "")
    assert [record.id for record in closed([answered], _by_id(answered, pending), at=NOW)] == ["c1"]


def _open_query(work_id: str, *sources: EventSource) -> WorkRecord:
    return WorkRecord.model_validate(
        {
            "kind": "command",
            "id": work_id,
            "issued_at": NOW.isoformat(),
            "status": "open",
            "target": "notes",
            "type": "ui.ask",
            "decision_id": "d1",
            "event_sources": [source.model_dump() for source in sources],
        }
    )


def test_answer_sources_counts_events_only_of_the_work_the_wake_is_about() -> None:
    """#405 F2: an open record's event sources widen the flow of *its* wake alone. Counting every
    open record's events would make rule 13 withhold commands on unrelated wakes whose flow is
    fine — the answer an early query's record carries is the thing that must persist, not every
    open record's."""
    source = EventSource(app="notes", type="notes.logged")
    query = _open_query("q1", source)
    assert answer_sources([query]) == (), "an unrelated wake never inherits an open record's events"
    assert answer_sources([query], about=("other",)) == ()
    assert answer_sources([query], about=("q1",)) == (source,)


def test_answer_sources_still_counts_an_answered_command() -> None:
    """The base meaning is unchanged: an answered command's target replied, so it counts."""
    answered = WorkRecord.model_validate(
        {
            "kind": "command",
            "id": "c1",
            "issued_at": NOW.isoformat(),
            "status": "open",
            "target": "notes",
            "type": "ui.ask",
            "answer": "yes",
            "decision_id": "d1",
            "event_sources": [{"app": "notes", "type": "notes.logged"}],
        }
    )
    sources = answer_sources([answered], about=("c1",))
    assert EventSource(app="notes", type="command.outcome") in sources
    assert EventSource(app="notes", type="notes.logged") in sources
