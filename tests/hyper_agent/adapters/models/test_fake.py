"""Tests for the deterministic ``fake`` model adapters (``..adapters.models.fake``)."""

import asyncio
import hashlib
import math
from collections.abc import AsyncIterator
from datetime import UTC, datetime

import pytest
from pydantic import BaseModel

from ppma.hyper_agent.adapters.models.fake import (
    FakeDecider,
    FakeEmbedder,
    FakeExtractor,
    FakeGenerator,
    FakePerceiver,
)
from ppma.hyper_agent.ports import ChatMessage, DecideRequest, GenerateRequest, MediaInput

FIXED_TIME = datetime(2026, 10, 9, 12, 0, 0, tzinfo=UTC)


def _fixed_clock() -> datetime:
    return FIXED_TIME


async def _collect(stream: AsyncIterator[str]) -> str:
    return "".join([chunk async for chunk in stream])


class _SampleSchema(BaseModel):
    title: str
    count: int


def test_decider_honours_rules() -> None:
    decider = FakeDecider(rules={"runtime.triage": "b"})
    request = DecideRequest("state", "question", ("a", "b", "c"), "runtime.triage")
    decision = asyncio.run(decider.decide(request))
    assert decision.value == "b"
    assert decision.probabilities["b"] == pytest.approx(0.9)
    assert decision.probabilities["a"] == pytest.approx(0.05)
    assert decision.probabilities["c"] == pytest.approx(0.05)


def test_decider_defaults_to_first_option_without_rule() -> None:
    decider = FakeDecider()
    request = DecideRequest("state", "question", ("x", "y"), "runtime.triage")
    decision = asyncio.run(decider.decide(request))
    assert decision.value == "x"
    assert decision.probabilities["x"] == pytest.approx(0.9)
    assert decision.probabilities["y"] == pytest.approx(0.1)


def test_decider_falls_back_when_rule_points_to_unknown_option() -> None:
    decider = FakeDecider(rules={"runtime.triage": "nope"})
    request = DecideRequest("state", "question", ("x", "y"), "runtime.triage")
    decision = asyncio.run(decider.decide(request))
    assert decision.value == "x"


def test_decider_probabilities_sum_to_one_and_cover_options() -> None:
    decider = FakeDecider(rules={"runtime.triage": "c"})
    request = DecideRequest("state", "question", ("a", "b", "c", "d"), "runtime.triage")
    decision = asyncio.run(decider.decide(request))
    assert set(decision.probabilities) == {"a", "b", "c", "d"}
    assert sum(decision.probabilities.values()) == pytest.approx(1.0)


def test_decider_is_deterministic() -> None:
    decider = FakeDecider(rules={"runtime.triage": "b"}, clock=_fixed_clock)
    request = DecideRequest("state", "question", ("a", "b", "c"), "runtime.triage")
    first = asyncio.run(decider.decide(request))
    second = asyncio.run(decider.decide(request))
    assert first == second


def test_extractor_validates_json_content() -> None:
    extractor = FakeExtractor(clock=_fixed_clock)
    extraction = asyncio.run(
        extractor.extract('{"title": "hi", "count": 2}', _SampleSchema, task="t")
    )
    assert extraction.value == _SampleSchema(title="hi", count=2)
    assert extraction.confidence == 1.0
    assert extraction.calibrated is True


def test_extractor_rejects_schema_invalid_content() -> None:
    extractor = FakeExtractor()
    with pytest.raises(ValueError, match="not valid for _SampleSchema"):
        asyncio.run(extractor.extract('{"title": "hi"}', _SampleSchema, task="t"))


def test_extractor_rejects_malformed_json() -> None:
    extractor = FakeExtractor()
    with pytest.raises(ValueError, match="not valid for _SampleSchema"):
        asyncio.run(extractor.extract("not json", _SampleSchema, task="t"))


def test_extractor_is_deterministic() -> None:
    extractor = FakeExtractor(clock=_fixed_clock)
    first = asyncio.run(extractor.extract('{"title": "hi", "count": 2}', _SampleSchema, task="t"))
    second = asyncio.run(extractor.extract('{"title": "hi", "count": 2}', _SampleSchema, task="t"))
    assert first == second


def test_perceiver_decodes_text() -> None:
    perceiver = FakePerceiver(clock=_fixed_clock)
    perception = asyncio.run(
        perceiver.perceive(MediaInput("text/plain", data=b"hello world"), task="t")
    )
    assert perception.text == "hello world"
    assert perception.confidence == 1.0
    assert perception.calibrated is True


def test_perceiver_describes_binary_by_hash() -> None:
    perceiver = FakePerceiver(clock=_fixed_clock)
    data = b"\x89PNG\r\n"
    perception = asyncio.run(perceiver.perceive(MediaInput("image/png", data=data), task="t"))
    digest = hashlib.sha256(data).hexdigest()[:8]
    assert perception.text == f"[fake perception of image/png {digest}]"


def test_perceiver_describes_url_by_hash() -> None:
    perceiver = FakePerceiver(clock=_fixed_clock)
    url = "https://example.com/a.pdf"
    perception = asyncio.run(perceiver.perceive(MediaInput("application/pdf", url=url), task="t"))
    assert perception.text == (
        f"[fake perception of application/pdf {hashlib.sha256(url.encode()).hexdigest()[:8]}]"
    )


def test_perceiver_is_deterministic() -> None:
    perceiver = FakePerceiver(clock=_fixed_clock)
    media = MediaInput("image/png", data=b"abc")
    first = asyncio.run(perceiver.perceive(media, task="t"))
    second = asyncio.run(perceiver.perceive(media, task="t"))
    assert first == second


def test_generator_replies_with_prefix_and_last_user_message() -> None:
    generator = FakeGenerator(clock=_fixed_clock)
    request = GenerateRequest(
        messages=(
            ChatMessage("system", "you are a bot"),
            ChatMessage("user", "hello world"),
            ChatMessage("assistant", "hi"),
            ChatMessage("user", "second turn"),
        ),
        task="t",
    )
    generation = asyncio.run(generator.generate(request))
    assert generation.text == "fake: second turn"


def test_generator_empty_reply_without_user_message() -> None:
    generator = FakeGenerator(clock=_fixed_clock)
    request = GenerateRequest(messages=(ChatMessage("system", "only system"),), task="t")
    generation = asyncio.run(generator.generate(request))
    assert generation.text == "fake: "


def test_generator_usage_counts_words() -> None:
    generator = FakeGenerator(clock=_fixed_clock)
    request = GenerateRequest(
        messages=(ChatMessage("system", "you are helpful"), ChatMessage("user", "hello world")),
        task="t",
    )
    generation = asyncio.run(generator.generate(request))
    assert generation.usage.input_tokens == 5
    assert generation.usage.output_tokens == 3


def test_generator_stream_joins_to_generated_text() -> None:
    generator = FakeGenerator(clock=_fixed_clock)
    request = GenerateRequest(messages=(ChatMessage("user", "hello   world"),), task="t")
    generated = asyncio.run(generator.generate(request))
    streamed = asyncio.run(_collect(generator.stream(request)))
    assert streamed == generated.text


def test_generator_is_deterministic() -> None:
    generator = FakeGenerator(clock=_fixed_clock)
    request = GenerateRequest(messages=(ChatMessage("user", "hi"),), task="t")
    first = asyncio.run(generator.generate(request))
    second = asyncio.run(generator.generate(request))
    assert first == second


def test_embedder_dimension_and_shape() -> None:
    embedder = FakeEmbedder(dimensions=16)
    assert embedder.dimensions == 16
    embeddings = asyncio.run(embedder.embed(["hello", "world"], task="t"))
    assert len(embeddings.vectors) == 2
    assert all(len(vector) == 16 for vector in embeddings.vectors)


def test_embedder_vectors_are_unit_norm() -> None:
    embedder = FakeEmbedder(dimensions=16)
    embeddings = asyncio.run(embedder.embed(["hello", "world"], task="t"))
    for vector in embeddings.vectors:
        norm = math.sqrt(sum(value * value for value in vector))
        assert norm == pytest.approx(1.0)


def test_embedder_same_text_same_vector_different_text_differs() -> None:
    embedder = FakeEmbedder(dimensions=16, clock=_fixed_clock)
    embeddings = asyncio.run(embedder.embed(["hello", "hello", "world"], task="t"))
    assert embeddings.vectors[0] == embeddings.vectors[1]
    assert embeddings.vectors[0] != embeddings.vectors[2]


def test_embedder_is_deterministic() -> None:
    embedder = FakeEmbedder(dimensions=16, clock=_fixed_clock)
    first = asyncio.run(embedder.embed(["hello", "world"], task="t"))
    second = asyncio.run(embedder.embed(["hello", "world"], task="t"))
    assert first == second


def test_embedder_rejects_non_positive_dimensions() -> None:
    with pytest.raises(ValueError, match="positive"):
        FakeEmbedder(dimensions=0)
