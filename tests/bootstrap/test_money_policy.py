"""``bootstrap.money.money_policy``: the owner's opt-in S2 admission read from the environment."""

import pytest

from ppma.bootstrap.money import ATTEMPT_ENV, DAILY_ENV, money_policy


def test_an_unconfigured_deployment_admits_nothing() -> None:
    assert money_policy({}) is None
    assert money_policy({DAILY_ENV: "  ", ATTEMPT_ENV: ""}) is None


def test_both_ceilings_are_read_in_micro_usd() -> None:
    policy = money_policy({DAILY_ENV: "5", ATTEMPT_ENV: "0.02"})
    assert policy is not None
    assert policy.daily_ceiling_micro_usd == 5_000_000
    assert policy.attempt_ceiling_micro_usd == 20_000


@pytest.mark.parametrize(("daily", "attempt"), [("5", ""), ("", "0.02")])
def test_one_ceiling_alone_is_a_configuration_error(daily: str, attempt: str) -> None:
    """A day ceiling alone cannot reserve an attempt; an attempt ceiling alone bounds no day."""
    with pytest.raises(ValueError, match="must be set together"):
        money_policy({DAILY_ENV: daily, ATTEMPT_ENV: attempt})


@pytest.mark.parametrize(("daily", "attempt"), [("five", "0.02"), ("5", "0"), ("-1", "0.02")])
def test_a_ceiling_that_is_not_money_fails_the_build(daily: str, attempt: str) -> None:
    with pytest.raises(ValueError, match="US dollars"):
        money_policy({DAILY_ENV: daily, ATTEMPT_ENV: attempt})


def test_an_attempt_ceiling_above_the_day_is_refused() -> None:
    with pytest.raises(ValueError, match="cannot exceed the day"):
        money_policy({DAILY_ENV: "1", ATTEMPT_ENV: "2"})
