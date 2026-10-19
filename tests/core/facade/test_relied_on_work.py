"""Which changes to a work record the Commander saw keep its decision (#834)."""

from datetime import UTC, datetime

import pytest

from ppma.core.commander.work import WorkRecord
from ppma.core.facade.wake import still_holds

AT = datetime(2026, 10, 19, 9, 0, tzinfo=UTC)
LATER = datetime(2026, 10, 19, 9, 1, tzinfo=UTC)


def _work(type_: str = "ui.notify", **update: object) -> WorkRecord:
    record = WorkRecord(kind="command", id="c1", target="inbox", type=type_, issued_at=AT)
    return record.model_copy(update=update)


def _answered(status: str, type_: str = "ui.notify") -> WorkRecord:
    return _work(
        type_, status="answered", answer={"status": status, "result": None}, answered_at=LATER
    )


@pytest.mark.parametrize("type_", ["ui.notify", "ui.deliver_brief"])
def test_a_notice_seen_open_and_since_shown_still_holds(type_: str) -> None:
    assert still_holds(_work(type_), _answered("executed", type_))


def test_a_notice_the_commander_already_read_as_shown_still_holds() -> None:
    """Answered between the pre-ask version read and the Commander's own read (review F1)."""
    assert still_holds(_answered("executed"), _answered("executed"))


@pytest.mark.parametrize("status", ["failed", "expired"])
def test_a_notice_that_failed_meanwhile_does_not_hold(status: str) -> None:
    assert not still_holds(_work(), _answered(status))


def test_another_command_answered_meanwhile_does_not_hold() -> None:
    assert not still_holds(_work("notes.add_block"), _answered("executed", "notes.add_block"))


def test_another_field_changed_meanwhile_does_not_hold() -> None:
    now = _answered("executed").model_copy(update={"title": "changed"})
    assert not still_holds(_work(), now)


def test_a_record_gone_meanwhile_does_not_hold() -> None:
    assert not still_holds(_work(), None)
