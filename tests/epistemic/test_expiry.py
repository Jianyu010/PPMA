"""Tests for ``ppma.epistemic.expiry`` — command deadline policy (ADR-0011)."""

from datetime import UTC, datetime, timedelta

from ppma.epistemic.decisions import CommandDraft
from ppma.epistemic.expiry import ExpiryPolicy

_NOW = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)


def _draft(type_: str) -> CommandDraft:
    return CommandDraft(
        target="notes",
        type=type_,
        args={},
        confidence=0.8,
        calibrated=False,
        rationale="why",
    )


def test_default_deadline_is_twenty_four_hours() -> None:
    policy = ExpiryPolicy()
    assert policy.deadline(_draft("notes.add_note"), _NOW) == _NOW + timedelta(hours=24)


def test_ui_notify_defaults_to_one_hour() -> None:
    assert ExpiryPolicy().deadline(_draft("ui.notify"), _NOW) == _NOW + timedelta(hours=1)


def test_ui_ask_defaults_to_twenty_four_hours() -> None:
    assert ExpiryPolicy().deadline(_draft("ui.ask"), _NOW) == _NOW + timedelta(hours=24)


def test_per_type_override_wins_over_defaults() -> None:
    policy = ExpiryPolicy(per_type={"ui.notify": timedelta(minutes=5)})
    assert policy.deadline(_draft("ui.notify"), _NOW) == _NOW + timedelta(minutes=5)


def test_custom_default_applies_to_unknown_types() -> None:
    policy = ExpiryPolicy(default=timedelta(minutes=30))
    assert policy.deadline(_draft("notes.add_note"), _NOW) == _NOW + timedelta(minutes=30)
