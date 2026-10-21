"""Offline regression: provider usage metadata must not leak OverflowError."""

import asyncio
import json
import math
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.llm_client import LLMClient, _count


@pytest.mark.parametrize("value", [float("inf"), -float("inf"), float("nan"), "bad", None])
def test_invalid_usage_counts_are_zero(value: object) -> None:
    assert _count(value) == 0


@pytest.mark.parametrize(("value", "expected"), [(12, 12), ("3", 3), (-1, 0), (0, 0)])
def test_valid_usage_counts_unchanged(value: object, expected: int) -> None:
    assert _count(value) == expected


def test_json_exponent_overflow_is_zero_after_one_physical_request() -> None:
    usage = json.loads('{"prompt_tokens":1e999}')
    assert math.isinf(usage["prompt_tokens"])
    calls: list[dict[str, Any]] = []

    def post(
        _url: str, _headers: dict[str, str], body: dict[str, Any], _timeout: float
    ) -> dict[str, Any]:
        calls.append(body)
        return {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": usage["prompt_tokens"], "completion_tokens": 3},
        }

    client = LLMClient(base_url="https://example.invalid/v1", model="m", post=post)
    completion = asyncio.run(
        client.complete("ingest.gate", [{"role": "user", "content": "hi"}], json_mode=False)
    )
    assert completion.usage.input_tokens == 0
    assert completion.usage.output_tokens == 3
    assert completion.calls == 1
    assert len(calls) == 1
