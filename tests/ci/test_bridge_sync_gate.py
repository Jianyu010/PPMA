"""Regression coverage for immutable Bridge / scenario suite pins."""

from scripts.bridge_contract_sync_gate import validate_pins

PIN = "a97277a95e58309e7bb6865ad4aecb2213fd6e65"
OTHER = "a" * 40


def test_matching_immutable_commit_pins_pass() -> None:
    assert validate_pins(PIN, PIN) == []
    assert validate_pins(PIN, PIN, expected=PIN) == []


def test_placeholder_and_mutable_branch_are_rejected() -> None:
    assert validate_pins("PIN_REQUIRED", PIN)
    assert validate_pins("main", PIN)
    assert validate_pins(PIN, "main")


def test_diverging_suite_pins_fail() -> None:
    assert any("differs" in message for message in validate_pins(PIN, OTHER))


def test_explicit_environment_expectation_must_match() -> None:
    assert any("PPMA_HEALTH_SUITE_REF" in message for message in validate_pins(PIN, PIN, OTHER))


def test_non_hex_or_short_pins_fail() -> None:
    assert validate_pins("g" * 40, "g" * 40)
    assert validate_pins("a" * 39, "a" * 39)
