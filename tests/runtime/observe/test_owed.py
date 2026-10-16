"""Unit tests for ``ppma.runtime.observe.owed`` — the answers apps owe for issued commands."""

from datetime import UTC, datetime, timedelta

import pytest

from ppma.core.observations import LedgerObserved
from ppma.runtime.observe.owed import OwedAnswers
from ppma.storage.ports.read import LedgerEntry
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

_AT = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)


def _command(type_: str = "ui.notify", *, target: str = "notes") -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=type_,
        space="demo",
        source=Source(app="ppma", app_version="0.0.0"),
        target=target,
        occurred_at=_AT,
        expires_at=_AT + timedelta(hours=1),
        payload={"title": "t", "body": "b"},
        confidence=0.5,
        rationale="why",
        decision_id=new_ulid(),
    )


def _observe(owed: OwedAnswers, message: Message) -> None:
    entry = LedgerEntry(space=message.space, seq=1, message=message, recorded_at=_AT)
    owed.observe(LedgerObserved(entry=entry))


def test_a_command_is_owed_until_its_outcome_is_admitted() -> None:
    now = [_AT]
    owed = OwedAnswers(lambda: now[0], lambda: {("demo", "notes")})
    command = _command()
    _observe(owed, command)
    assert owed.count() == 1
    owed.answered(command.id)
    assert owed.count() == 0


def test_silence_is_legitimate_for_an_app_not_listening_or_past_the_deadline() -> None:
    now = [_AT]
    listening: set[tuple[str, str]] = set()
    owed = OwedAnswers(lambda: now[0], lambda: listening)
    _observe(owed, _command())
    assert owed.count() == 0  # the target holds no stream
    listening.add(("demo", "notes"))
    assert owed.count() == 1
    now[0] = _AT + timedelta(hours=2)
    assert owed.count() == 0  # expiry has its own timer


def test_a_ui_ask_is_never_owed_it_waits_for_a_person() -> None:
    owed = OwedAnswers(lambda: _AT, lambda: {("demo", "notes")})
    _observe(owed, _command("ui.ask"))
    assert owed.count() == 0


def test_a_listener_in_another_space_does_not_owe_this_spaces_command() -> None:
    owed = OwedAnswers(lambda: _AT, lambda: {("other", "notes")})
    _observe(owed, _command())
    assert owed.count() == 0


def test_expired_commands_are_dropped_on_write_and_the_map_is_capped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from ppma.runtime.observe import owed as module

    monkeypatch.setattr(module, "OWED_LIMIT", 3)
    now = [_AT]
    owed = OwedAnswers(lambda: now[0], lambda: set())
    first = _command().model_copy(update={"expires_at": _AT + timedelta(minutes=1)})
    _observe(owed, first)
    now[0] = _AT + timedelta(minutes=2)
    _observe(owed, _command())
    assert first.id not in owed._owed, "an expired command is dropped without a settle"
    later = [_command() for _ in range(4)]
    for message in later:
        _observe(owed, message)
    assert list(owed._owed) == [message.id for message in later[-3:]]


def test_commands_from_before_a_restart_are_owed_again() -> None:
    owed = OwedAnswers(lambda: _AT, lambda: {("demo", "notes")})
    later = (_AT + timedelta(hours=1)).isoformat()
    owed.restore(
        "demo",
        [
            ("c1", {"type": "ui.notify", "target": "notes", "expires_at": later}),
            ("c2", {"type": "ui.ask", "target": "notes", "expires_at": later}),
            ("c3", {"type": "ui.notify", "target": "notes", "expires_at": later}),
        ],
        {"c3"},
    )
    assert owed.count() == 1, "c1 only: c2 is a question, c3 was answered"
