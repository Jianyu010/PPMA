"""Interruption boundaries, pins and explicit owner proposals (ADR-0045)."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import pytest

from ppma.core.interruptions import (
    OwnerSetting,
    QuietHours,
    is_quiet,
    next_allowed,
    proposal,
    resolve,
)


@pytest.mark.parametrize(("hour", "quiet"), [(6, True), (7, False), (21, False), (22, True)])
def test_overnight_interval_is_half_open(hour: int, quiet: bool) -> None:
    assert (
        is_quiet(datetime(2026, 10, 22, hour, tzinfo=UTC), UTC, QuietHours().model_dump()) is quiet
    )


def test_daytime_and_disabled_intervals() -> None:
    at = datetime(2026, 10, 22, 12, tzinfo=UTC)
    assert is_quiet(at, UTC, {"start": "11:00", "end": "13:00"})
    assert not is_quiet(at, UTC, {"start": "12:00", "end": "12:00"})


def test_pins_override_detection_and_dial_independently() -> None:
    detected = {"start": "23:00", "end": "08:00"}
    pin = {"start": "21:00", "end": "09:00"}
    record = {"detected_quiet_hours": detected, "pinned_quiet_hours": pin, "pinned_cap": 2}
    assert resolve(record, "eager")["quiet_hours"] == pin
    assert resolve(record, "eager")["cap"] == 2
    assert resolve({**record, "pinned_quiet_hours": None, "pinned_cap": None}, "quiet")["cap"] == 3
    assert resolve({"detected_quiet_hours": detected}, "balanced")["quiet_hours"] == detected


@pytest.mark.parametrize("bad", ["7:00", "24:00", "07:60", "noon", ""])
def test_invalid_wall_times_are_rejected(bad: str) -> None:
    with pytest.raises(ValueError, match="validation error"):
        QuietHours(start=bad)


@pytest.mark.parametrize("bad", [True, -1, 1.5, "10", 1001])
def test_cap_is_a_bounded_integer(bad: object) -> None:
    with pytest.raises(ValueError, match="validation error"):
        OwnerSetting.model_validate({"pinned_cap": bad})


@pytest.mark.parametrize(
    ("at", "end", "expected"),
    [
        # Spring gap: 02:30 never exists, so release at the first non-quiet instant (03:00).
        ("2026-03-08T06:30:00+00:00", "02:30", "2026-03-08T07:00:00+00:00"),
        # Repeated 01:30: use the actual first allowed instant after now, not an arbitrary fold.
        ("2026-11-01T05:20:00+00:00", "01:30", "2026-11-01T05:30:00+00:00"),
        ("2026-11-01T06:20:00+00:00", "01:30", "2026-11-01T06:30:00+00:00"),
    ],
)
def test_dst_boundaries_follow_real_instants(at: str, end: str, expected: str) -> None:
    assert (
        next_allowed(
            datetime.fromisoformat(at),
            ZoneInfo("America/New_York"),
            {"start": "22:00", "end": end},
            capped=False,
        ).isoformat()
        == expected
    )


def test_cap_waits_for_the_next_local_day_outside_quiet_hours() -> None:
    # 23:30 in Shanghai; midnight itself is quiet.
    now = datetime(2026, 10, 22, 15, 30, tzinfo=UTC)
    assert next_allowed(
        now, ZoneInfo("Asia/Shanghai"), QuietHours().model_dump(), capped=True
    ) == datetime(2026, 10, 22, 23, tzinfo=UTC)


def test_request_wording_proposes_without_mutating_a_setting() -> None:
    hours = QuietHours().model_dump()
    for text in ("Don't bother me before 7", "早上7点前不要打扰我", "7:30前别打扰我"):
        assert proposal(text, hours) is not None
    assert proposal("Don't bother me before 7", hours) == {"start": "22:00", "end": "07:00"}
    assert proposal('He wrote "don\'t bother me before 7"', hours) is None
    assert proposal("Don't bother me before 24:60", hours) is None
    assert hours == QuietHours().model_dump()


def test_a_before_time_request_reuses_only_an_overnight_start() -> None:
    # OpenCode F5: a daytime or disabled interval's start would make the proposal quiet for
    # most of the day instead of only before the requested time.
    assert proposal("Don't bother me before 7", {"start": "22:00", "end": "07:00"}) == {
        "start": "22:00",
        "end": "07:00",
    }
    assert proposal("Don't bother me before 7", {"start": "12:00", "end": "13:00"}) == {
        "start": "22:00",
        "end": "07:00",
    }
    assert proposal("Don't bother me before 9", {"start": "09:00", "end": "09:00"}) == {
        "start": "22:00",
        "end": "09:00",
    }


def test_a_before_time_at_the_quiet_start_proposes_nothing() -> None:
    # OpenCode F8: equal endpoints switch quiet hours off, so a proposal must never collapse to
    # them and silently do the opposite of the request.
    assert proposal("Don't bother me before 22:00", QuietHours().model_dump()) is None
    assert proposal("Don't bother me before 22:00", {"start": "22:00", "end": "07:00"}) is None
    # A request for a later end is still the ordinary overnight interval extended.
    assert proposal("Don't bother me before 8", {"start": "22:00", "end": "07:00"}) == {
        "start": "22:00",
        "end": "08:00",
    }


def test_a_before_time_after_noon_never_proposes_an_all_day_window() -> None:
    # OpenCode F11: reusing the evening start for a noon-or-later end would quiet 20-23 hours a
    # day (22:00-20:00), so the text stays an ordinary request.
    assert proposal("Don't bother me before 20:00", QuietHours().model_dump()) is None
    assert proposal("Don't bother me before 21:00", {"start": "22:00", "end": "07:00"}) is None
    assert proposal("Don't bother me before 12:00", {"start": "22:00", "end": "07:00"}) is None
    # A morning end still extends the overnight interval.
    assert proposal("Don't bother me before 11:30", QuietHours().model_dump()) == {
        "start": "22:00",
        "end": "11:30",
    }
