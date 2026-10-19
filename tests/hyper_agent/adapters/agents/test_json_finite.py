"""Finite JSON and strict-schema regressions (Issue #754)."""

import asyncio
import math
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents._render import (
    RawAnswer,
    ReAsk,
    answer_with_reask,
    extract_json,
    parse_shape,
)
from ppma.hyper_agent.adapters.agents._schema import validate
from ppma.hyper_agent.ports import (
    AnswerShapeError,
    AskRequest,
    JsonShape,
    ModelProvenance,
    Usage,
)

SCHEMA = {
    "type": "object",
    "required": ["score"],
    "properties": {"score": {"type": "number", "minimum": 0, "maximum": 1}},
}


def _request() -> AskRequest:
    return AskRequest(task="test", instructions="test", question="test", shape=JsonShape(SCHEMA))


def _raw(text: str, *, structured: Any | None = None) -> RawAnswer:
    return RawAnswer(
        text,
        Usage(input_tokens=2, output_tokens=1, cost_usd=0.1, cost_known=True),
        ModelProvenance(adapter="stub", model="fake", at=datetime.now(UTC)),
        structured=structured,
    )


@pytest.mark.parametrize(
    "raw",
    [
        '{"score": NaN}',
        '{"score": Infinity}',
        '{"score": -Infinity}',
        '{"score": 1e999}',
        '```json\n{"score": NaN}\n```',
        'answer: {"score": Infinity}',
        '{"other": [0, {"score": NaN}]}',
        '{"score": NaN, "valid_inner": [0]}',
    ],
)
def test_extract_json_rejects_non_finite_even_when_fenced_or_nested(raw: str) -> None:
    with pytest.raises(ValueError, match="non-finite"):
        extract_json(raw)


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -float("inf")])
def test_validate_rejects_non_finite_numbers_regardless_of_schema(value: float) -> None:
    assert validate(SCHEMA, {"score": value}) == ["$.score: non-finite JSON number"]
    assert validate({}, {"outer": [{"score": value}]}) == [
        "$.outer[0].score: non-finite JSON number"
    ]
    assert validate({"type": "number"}, value) == ["$: non-finite JSON number"]
    assert validate({"type": "integer"}, value) == ["$: non-finite JSON number"]


def test_json_overflow_fails_but_valid_finite_boundaries_pass() -> None:
    for score in (0, 1, 0.25, 1e-5):
        parsed = parse_shape(_request(), '{"score": ' + str(score) + "}")
        assert parsed.json == {"score": score}
        assert math.isfinite(parsed.json["score"])
    with pytest.raises(AnswerShapeError):
        parse_shape(_request(), '{"score": 1e999}')


def test_preparsed_structured_output_is_validated_the_same_way() -> None:
    with pytest.raises(AnswerShapeError, match="non-finite"):
        parse_shape(_request(), "ignored", structured={"score": float("nan")})
    with pytest.raises(AnswerShapeError, match="non-finite"):
        parse_shape(_request(), "ignored", structured={"score": 0.5, "extra": [float("inf")]})
    assert parse_shape(_request(), "ignored", structured={"score": 1}).json == {"score": 1}


def test_single_shape_reask_repairs_invalid_json_and_accounts_usage() -> None:
    invocations: list[ReAsk | None] = []

    async def call(reask: ReAsk | None) -> RawAnswer:
        invocations.append(reask)
        return _raw('{"score": NaN}' if reask is None else '{"score": 1}')

    answer = asyncio.run(answer_with_reask(_request(), call))
    assert len(invocations) == 2
    assert invocations[0] is None
    assert invocations[1] is not None
    assert answer.json == {"score": 1}
    assert answer.calls == 2
    assert answer.usage == Usage(input_tokens=4, output_tokens=2, cost_usd=0.2, cost_known=True)


def test_two_invalid_replies_fail_permanently_after_exactly_two_calls() -> None:
    invocations: list[ReAsk | None] = []

    async def call(reask: ReAsk | None) -> RawAnswer:
        invocations.append(reask)
        return _raw('{"score": NaN}' if reask is None else '{"score": Infinity}')

    with pytest.raises(AnswerShapeError, match="broke its shape twice") as caught:
        asyncio.run(answer_with_reask(_request(), call))
    assert caught.value.calls == 2
    assert len(invocations) == 2
