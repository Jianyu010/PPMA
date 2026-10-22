"""Tests for ``ppma.core.expiry`` — command deadline policy (ADR-0011)."""

from datetime import UTC, datetime, timedelta

from ppma.core.decisions import CommandDraft
from ppma.core.expiry import ExpiryPolicy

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


def test_lifetime_names_the_ttl_each_type_gets_by_default() -> None:
    """#1043: the Commander's ``ui.ask`` deadline is capped at this lifetime, so it must be
    readable on its own, per type, honouring a deployment's override."""
    policy = ExpiryPolicy(per_type={"ui.notify": timedelta(minutes=5)})
    assert policy.lifetime("ui.notify") == timedelta(minutes=5)
    assert policy.lifetime("ui.ask") == timedelta(hours=24)
    assert policy.lifetime("notes.add_note") == timedelta(hours=24)
    assert ExpiryPolicy(default=timedelta(minutes=30)).lifetime("notes.add_note") == timedelta(
        minutes=30
    )
