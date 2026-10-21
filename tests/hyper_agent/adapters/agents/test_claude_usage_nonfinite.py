"""Offline regression: malformed Claude Code usage counts do not crash an ask."""

import pytest

from ppma.hyper_agent.adapters.agents.claude_code import _usage


@pytest.mark.parametrize("bad", [float("inf"), -float("inf"), float("nan")])
def test_claude_cli_nonfinite_usage_is_zero(bad: float) -> None:
    usage = _usage({"usage": {"input_tokens": bad, "output_tokens": 4}})
    assert usage.input_tokens == 0
    assert usage.output_tokens == 4


def test_claude_cli_nonfinite_cache_tokens_are_not_reported_as_valid() -> None:
    usage = _usage({"usage": {"input_tokens": 2, "cache_read_input_tokens": float("inf")}})
    assert usage.input_tokens == 2
    assert usage.cache_read_tokens is None
