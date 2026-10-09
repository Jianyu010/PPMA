"""Tests for ``ppma_contracts.standard.check_inbound`` (docs/contract.md §8 ingress rules)."""

from datetime import UTC, datetime, timedelta
from typing import Any

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.standard import COMMAND_OUTCOME, USER_REQUEST, check_inbound


def _event(
    type_: str,
    *,
    app: str = "notes",
    payload: dict[str, Any] | None = None,
    causation_id: str | None = None,
) -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space="space1",
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=datetime.now(UTC),
        causation_id=causation_id,
        payload=dict(payload or {}),
    )


def _command(type_: str) -> Message:
    now = datetime.now(UTC)
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=type_,
        space="space1",
        source=Source(app="notes", app_version="0.1.0"),
        target="notes",
        occurred_at=now,
        expires_at=now + timedelta(hours=1),
        confidence=0.8,
        rationale="r",
        decision_id=new_ulid(),
        payload={},
    )


def test_app_event_is_accepted() -> None:
    assert check_inbound(_event("notes.page_saved")) == []


def test_unknown_app_namespace_type_is_accepted() -> None:
    assert check_inbound(_event("notes.something_new", payload={"x": 1})) == []


def test_command_kind_is_rejected() -> None:
    problems = check_inbound(_command("notes.touch"))
    assert any("kind must be 'event'" in problem for problem in problems)


def test_ppma_source_is_rejected() -> None:
    message = _event("notes.page_saved", app="ppma")
    assert any("source.app must not be 'ppma'" in problem for problem in check_inbound(message))


def test_reserved_namespace_with_ppma_to_app_type_is_rejected() -> None:
    message = _event("ppma.memory_updated", payload={"view": "about_me", "version": 1})
    problems = check_inbound(message)
    assert any("apps cannot send it" in problem for problem in problems)


def test_reserved_namespace_with_unknown_type_is_rejected() -> None:
    problems = check_inbound(_event("ppma.teleport"))
    assert any("not a registered standard type" in problem for problem in problems)


def test_registered_type_payload_must_validate() -> None:
    problems = check_inbound(_event(USER_REQUEST, payload={"text": ""}))
    assert any(f"invalid payload for '{USER_REQUEST}'" in problem for problem in problems)


def test_registered_type_with_valid_payload_is_accepted() -> None:
    assert check_inbound(_event(USER_REQUEST, payload={"text": "hello"})) == []


def test_command_outcome_requires_causation_id() -> None:
    message = _event(COMMAND_OUTCOME, payload={"status": "executed", "path": "auto"})
    problems = check_inbound(message)
    assert any("command.outcome requires causation_id" in problem for problem in problems)


def test_command_outcome_with_causation_id_is_accepted() -> None:
    message = _event(
        COMMAND_OUTCOME,
        payload={"status": "executed", "path": "auto"},
        causation_id=new_ulid(),
    )
    assert check_inbound(message) == []


def test_command_outcome_with_bad_payload_is_reported() -> None:
    message = _event(COMMAND_OUTCOME, payload={"status": "nope", "path": "auto"})
    problems = check_inbound(message)
    assert any(f"invalid payload for '{COMMAND_OUTCOME}'" in problem for problem in problems)
    assert any("command.outcome requires causation_id" in problem for problem in problems)
