"""``core.proactivity``: the dial's stops, the wake kinds each lets through, and its counts."""

from datetime import UTC, datetime, timedelta

import pytest

from ppma.core import proactivity
from ppma.core.commander.prompts import DECIDE_FRAMING, decide_framing
from ppma.core.ingestor.progress import FAST_WAKE

NOW = datetime(2026, 10, 19, 12, tzinfo=UTC)


@pytest.mark.parametrize(
    ("value", "name"),
    [(0, "off"), (0.12, "off"), (0.13, "quiet"), (0.5, "balanced"), (0.8, "active"), (1, "eager")],
)
def test_a_value_snaps_to_the_nearest_stop(value: float, name: str) -> None:
    assert proactivity.level(value).name == name


def test_a_tie_snaps_down() -> None:
    assert proactivity.level(0.125).name == "off"


@pytest.mark.parametrize("value", [-0.01, 1.01, True, "0.5", None, float("nan")])
def test_a_value_outside_the_dial_is_refused(value: object) -> None:
    with pytest.raises(ValueError, match="proactivity must be a number"):
        proactivity.level(value)


def test_an_unreadable_record_is_balanced() -> None:
    assert proactivity.read(None) == (proactivity.DEFAULT, None)
    assert proactivity.read({"value": 7})[0] is proactivity.DEFAULT
    assert proactivity.read({"value": 0.0, "set_at": "t"}) == (proactivity.LEVELS[0], "t")


def test_each_level_lets_through_its_kinds() -> None:
    off, quiet, balanced, *_ = proactivity.LEVELS
    new_matter = ("surface_change", "until")
    assert proactivity.allowed(off, new_matter) == ()
    assert proactivity.allowed(quiet, new_matter) == ()
    assert proactivity.allowed(balanced, new_matter) == new_matter
    assert proactivity.allowed(off, ("surface_change", "user_request")) == ("user_request",)
    assert proactivity.allowed(quiet, ("answer",)) == ("answer",)


def test_an_early_wake_follows_its_reason() -> None:
    assert proactivity.FAST_WAKE == FAST_WAKE
    off = proactivity.LEVELS[0]
    assert proactivity.allowed(off, ("surface_change", FAST_WAKE)) == ()
    assert proactivity.allowed(off, ("user_request", FAST_WAKE)) == ("user_request", FAST_WAKE)


def test_a_watch_review_continues_work_already_authorized() -> None:
    """Quiet finishes a watch the owner approved; Off answers only a user request (#170 F12)."""
    off, quiet, *_ = proactivity.LEVELS
    assert proactivity.allowed(quiet, ("mission_watch",)) == ("mission_watch",)
    assert proactivity.allowed(off, ("mission_watch",)) == ()


def test_the_cap_on_asks_grows_with_the_level() -> None:
    caps = [stop.asks_in_row for stop in proactivity.LEVELS]
    assert caps == sorted(caps)
    assert caps[2] == 3  # Balanced keeps #494's cap


def test_balanced_keeps_the_framing_and_the_others_add_a_line() -> None:
    assert decide_framing(proactivity.DEFAULT.framing) is DECIDE_FRAMING
    for stop in proactivity.LEVELS:
        if stop is not proactivity.DEFAULT:
            framing = decide_framing(stop.framing)
            assert framing.startswith(DECIDE_FRAMING)
            assert framing.endswith(f"{stop.framing}\n")


def test_counts_read_the_last_week() -> None:
    recent = (NOW - timedelta(days=1)).isoformat()
    old = (NOW - timedelta(days=8)).isoformat()
    commands = [
        {"type": "ui.ask", "issued_at": recent},
        {"type": "ui.notify", "issued_at": recent},
        {"type": "ui.deliver_brief", "issued_at": recent},
        {"type": "notes.add_page", "issued_at": recent},
        {"type": "ui.ask", "issued_at": old},
        {"type": "ui.ask"},
    ]
    found = proactivity.counts(
        commands, [{"created_at": recent}, {"created_at": old}], [{"at": recent}], NOW
    )
    assert found == {"asks": 1, "notifications": 2, "actions": 1, "missions": 1, "held": 1}


def test_held_records_older_than_the_week_are_pruned() -> None:
    held = [
        ("proactivity/held/a", {"at": (NOW - timedelta(days=8)).isoformat()}),
        ("proactivity/held/b", {"at": NOW.isoformat()}),
        ("proactivity/held/c", {}),
    ]
    pruned = proactivity.expired_held(held, NOW)
    assert [delta.key for delta in pruned] == ["proactivity/held/a", "proactivity/held/c"]
    assert all(delta.value is None for delta in pruned)
