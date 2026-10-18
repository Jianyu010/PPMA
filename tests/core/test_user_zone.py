"""The user's timezone (#668): the setting, its precedence, and local times for the model."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

import pytest

from ppma.core import user_zone
from ppma.core.user_zone import TIMEZONE_KEY, detected_delta, localise, pinned_delta, read

SHANGHAI = ZoneInfo("Asia/Shanghai")
AT = datetime(2026, 10, 18, 11, 56, tzinfo=UTC)


def test_localise_writes_every_instant_in_the_zone_and_keeps_the_rest() -> None:
    text = (
        '{"now": "2026-10-18T11:56:00+00:00", "z": "2026-10-18T08:27:00.123456Z", '
        '"naive": "2026-10-18T08:27:00", "day": "2026-10-18", "n": 3}'
    )
    assert localise(text, SHANGHAI) == (
        '{"now": "2026-10-18T19:56:00+08:00", "z": "2026-10-18T16:27:00.123456+08:00", '
        '"naive": "2026-10-18T08:27:00", "day": "2026-10-18", "n": 3}'
    )


def test_localise_reads_plain_text_and_other_offsets() -> None:
    assert localise("due 2026-10-18T12:00:00+02:00 sharp", SHANGHAI) == (
        "due 2026-10-18T18:00:00+08:00 sharp"
    )


def test_pinned_wins_over_detected_which_wins_over_the_default() -> None:
    assert read(None, "Europe/Berlin").zone == "Europe/Berlin"
    assert read(None, "Europe/Berlin").source == "default"
    detected = {"detected": "Asia/Shanghai", "detected_at": AT.isoformat()}
    assert (read(detected, "UTC").zone, read(detected, "UTC").source) == (
        "Asia/Shanghai",
        "detected",
    )
    both = detected | {"pinned": "America/New_York", "pinned_at": AT.isoformat()}
    assert (read(both, "UTC").zone, read(both, "UTC").source) == ("America/New_York", "pinned")


def test_an_unknown_stored_zone_is_ignored() -> None:
    assert read({"detected": "Mars/Olympus"}, "nowhere").zone == "UTC"


def test_detection_commits_only_a_change_and_never_touches_the_pin() -> None:
    held = {"detected": "Asia/Shanghai", "detected_at": "x", "pinned": "UTC", "pinned_at": "y"}
    assert detected_delta(held, "Asia/Shanghai", at=AT) is None
    moved = detected_delta(held, "Asia/Tokyo", at=AT)
    assert moved is not None
    assert moved.key == TIMEZONE_KEY
    assert moved.value == held | {"detected": "Asia/Tokyo", "detected_at": AT.isoformat()}


def test_unpinning_keeps_the_detected_zone() -> None:
    held = {"detected": "Asia/Shanghai", "pinned": "UTC", "pinned_at": "y"}
    assert read(pinned_delta(held, None, at=AT).value, "UTC").zone == "Asia/Shanghai"


@pytest.mark.parametrize("name", ["", "Mars/Olympus", "../etc/passwd", "+08:00"])
def test_unknown_zones_are_refused(name: str) -> None:
    with pytest.raises(ValueError, match="unknown timezone"):
        user_zone.zone(name)
    with pytest.raises(ValueError, match="unknown timezone"):
        detected_delta(None, name, at=AT)


def test_instruction_names_the_zone_and_its_offset() -> None:
    text = user_zone.instruction(SHANGHAI, AT)
    assert "Asia/Shanghai" in text
    assert "UTC+08:00" in text
    assert "never in UTC" in text


@pytest.mark.parametrize("name", ["GMT", "Etc/GMT", "Etc/GMT+0", "Greenwich", "UTC"])
def test_zero_offset_aliases_count_as_utc(name: str) -> None:
    if name not in available_timezones():
        pytest.skip(f"this host's tz database has no {name}")  # e.g. no backward links
    assert user_zone.is_utc(ZoneInfo(name))


def test_a_host_without_a_tz_database_falls_back_to_plain_utc(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def missing(name: str) -> ZoneInfo:
        raise ZoneInfoNotFoundError(name)

    monkeypatch.setattr(user_zone, "ZoneInfo", missing)
    tz = read(None, "UTC").info()
    assert tz is UTC
    assert user_zone.is_utc(tz)
