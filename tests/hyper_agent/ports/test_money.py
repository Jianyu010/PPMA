"""``MoneyPolicy``: the terms one dispatch's paid attempts are admitted under (#157 B2)."""

import pytest

from ppma.hyper_agent.ports.money import MICRO_USD, MoneyPolicy

DAY = 2_000_000  # two dollars
ATTEMPT = 20_000  # two cents


def _policy(**overrides: int) -> MoneyPolicy:
    values = {"daily_ceiling_micro_usd": DAY, "attempt_ceiling_micro_usd": ATTEMPT}
    values.update(overrides)
    return MoneyPolicy(**values)


def test_the_terms_name_the_dispatch_and_both_ceilings() -> None:
    terms = _policy().terms(space="owner-space", dispatch_id="d-1", dispatch_ceiling_usd=0.25)
    assert terms is not None
    assert (terms.space, terms.dispatch_id) == ("owner-space", "d-1")
    assert terms.daily_ceiling_micro_usd == DAY
    assert terms.dispatch_ceiling_micro_usd == round(0.25 * MICRO_USD)
    assert terms.attempt_prefix == "owner-space:d-1", "a charge traces back to its Dispatch"


def test_a_dispatch_with_no_cap_is_bounded_by_the_day() -> None:
    terms = _policy().terms(space="owner-space", dispatch_id="d-1", dispatch_ceiling_usd=None)
    assert terms is not None
    assert terms.dispatch_ceiling_micro_usd == DAY


def test_a_cap_rounds_to_integer_micro_usd() -> None:
    terms = _policy().terms(space="owner-space", dispatch_id="d-1", dispatch_ceiling_usd=0.0012345)
    assert terms is not None
    assert terms.dispatch_ceiling_micro_usd == 1_234, "floats never reach the ledger"


@pytest.mark.parametrize(("space", "dispatch_id"), [("", "d-1"), ("   ", "d-1"), ("s", " ")])
def test_a_dispatch_with_no_ledger_key_is_admitted_by_nothing(space: str, dispatch_id: str) -> None:
    assert _policy().terms(space=space, dispatch_id=dispatch_id, dispatch_ceiling_usd=0.25) is None


@pytest.mark.parametrize("cap", [0.0, -1.0, float("inf"), float("nan"), 1e-12])
def test_a_cap_that_is_not_money_admits_nothing(cap: float) -> None:
    """Unreservable money fails closed here exactly as it does at the ledger (#157 B3)."""
    assert _policy().terms(space="owner-space", dispatch_id="d-1", dispatch_ceiling_usd=cap) is None


@pytest.mark.parametrize("ceiling", [0, -1, True])
def test_a_policy_needs_positive_integer_ceilings(ceiling: int) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        _policy(attempt_ceiling_micro_usd=ceiling)


def test_an_attempt_ceiling_above_the_day_could_never_be_admitted() -> None:
    with pytest.raises(ValueError, match="cannot exceed the day"):
        _policy(attempt_ceiling_micro_usd=DAY + 1)
