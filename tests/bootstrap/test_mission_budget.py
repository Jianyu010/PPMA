"""A mission's wall-clock budget is a setting, not a constant (#2239)."""

import pytest

from ppma.bootstrap.missions import MISSION_SECONDS, MISSION_SECONDS_ENV, mission_seconds


def test_unset_keeps_todays_six_hundred_seconds() -> None:
    """The default path is unchanged: an unset or blank setting is the budget PPMA had."""
    assert MISSION_SECONDS == 600
    assert mission_seconds({}) == 600
    assert mission_seconds({MISSION_SECONDS_ENV: "   "}) == 600


def test_reads_the_configured_budget() -> None:
    assert mission_seconds({MISSION_SECONDS_ENV: "1200"}) == 1200
    assert mission_seconds({MISSION_SECONDS_ENV: " 900 "}) == 900


@pytest.mark.parametrize("setting", ["soon", "0", "-5", "1.5", "600s"])
def test_rejects_a_setting_that_is_not_a_positive_whole_number(setting: str) -> None:
    """An unusable setting fails at startup, not by silently keeping 600 (#1878's rule)."""
    with pytest.raises(ValueError, match=MISSION_SECONDS_ENV):
        mission_seconds({MISSION_SECONDS_ENV: setting})
