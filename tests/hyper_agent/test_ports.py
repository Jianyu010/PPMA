"""Tests for the south-port Protocols and shared value types in ``ppma.hyper_agent.ports``."""

import asyncio
from collections.abc import AsyncIterator, Sequence
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel

from ppma.hyper_agent.ports import (
    Budget,
    ChatMessage,
    Decider,
    DecideRequest,
    Decision,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    Embedder,
    Embeddings,
    Extraction,
    Extractor,
    GenerateRequest,
    Generation,
    Generator,
    Harness,
    MediaInput,
    ModelProvenance,
    Perceiver,
    Perception,
    Usage,
)


def _provenance() -> ModelProvenance:
    return ModelProvenance(adapter="fake", model=None, at=datetime.now(UTC))


class FakeDecider:
    async def decide(self, request: DecideRequest) -> Decision:
        return Decision(
            value=request.options[0],
            probabilities={opt: 1 / len(request.options) for opt in request.options},
            calibrated=False,
            provenance=_provenance(),
        )


async def use_decider(decider: Decider, request: DecideRequest) -> Decision:
    return await decider.decide(request)


def test_decider_protocol_runs() -> None:
    request = DecideRequest("state", "question", ("a", "b"), "runtime.triage")
    decision = asyncio.run(use_decider(FakeDecider(), request))
    assert decision.value == "a"
    assert set(decision.probabilities) == {"a", "b"}


class SampleModel(BaseModel):
    title: str
    count: int


class FakeExtractor:
    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        value = schema.model_validate({"title": content, "count": 1})
        return Extraction(value, 0.9, False, _provenance())


async def use_extractor(
    extractor: Extractor, content: str, schema: type[SampleModel]
) -> Extraction[SampleModel]:
    return await extractor.extract(content, schema, task="test.extract")


def test_extractor_protocol_runs() -> None:
    extraction = asyncio.run(use_extractor(FakeExtractor(), "hello", SampleModel))
    assert extraction.value.title == "hello"
    assert extraction.value.count == 1


class FakePerceiver:
    async def perceive(self, media: MediaInput, *, task: str) -> Perception:
        return Perception("**content**", 0.8, False, _provenance())


async def use_perceiver(perceiver: Perceiver, media: MediaInput) -> Perception:
    return await perceiver.perceive(media, task="test.perceive")


def test_perceiver_protocol_runs() -> None:
    perception = asyncio.run(use_perceiver(FakePerceiver(), MediaInput("image/png", data=b"x")))
    assert perception.text == "**content**"


class FakeGenerator:
    async def generate(self, request: GenerateRequest) -> Generation:
        return Generation("hello", Usage(1, 1, 0.0), _provenance())

    def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        async def chunks() -> AsyncIterator[str]:
            yield "hel"
            yield "lo"

        return chunks()


async def use_generate(generator: Generator, request: GenerateRequest) -> Generation:
    return await generator.generate(request)


async def use_stream(generator: Generator, request: GenerateRequest) -> str:
    return "".join([chunk async for chunk in generator.stream(request)])


def test_generator_protocol_runs() -> None:
    request = GenerateRequest(messages=(ChatMessage("user", "hi"),), task="test.generate")
    generation = asyncio.run(use_generate(FakeGenerator(), request))
    assert generation.text == "hello"
    streamed = asyncio.run(use_stream(FakeGenerator(), request))
    assert streamed == "hello"


class FakeEmbedder:
    @property
    def dimensions(self) -> int:
        return 3

    async def embed(self, texts: Sequence[str], *, task: str) -> Embeddings:
        vectors = tuple(tuple(0.0 for _ in range(self.dimensions)) for _ in texts)
        return Embeddings(vectors, _provenance())


async def use_embedder(embedder: Embedder, texts: Sequence[str]) -> Embeddings:
    return await embedder.embed(texts, task="test.embed")


def test_embedder_protocol_runs() -> None:
    embeddings = asyncio.run(use_embedder(FakeEmbedder(), ["a", "b"]))
    assert embeddings.vectors == ((0.0, 0.0, 0.0), (0.0, 0.0, 0.0))


class FakeHarness:
    @property
    def name(self) -> str:
        return "fake"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.COMPLETED,
            report="# done",
            evidence=("e1",),
            artifacts=(),
            log="log",
            proposed_delta=None,
            usage=Usage(),
            provenance=_provenance(),
        )


async def use_harness(harness: Harness, envelope: DispatchEnvelope) -> DispatchResult:
    return await harness.run(envelope)


def test_harness_protocol_runs(tmp_path: Path) -> None:
    envelope = DispatchEnvelope(
        dispatch_id="j1",
        goal="goal",
        completion_criteria=("c",),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=60),
        deadline=None,
        stop_conditions=(),
        workspace=tmp_path,
    )
    result = asyncio.run(use_harness(FakeHarness(), envelope))
    assert result.dispatch_id == "j1"
    assert result.outcome is DispatchOutcome.COMPLETED


def test_decide_request_rejects_fewer_than_two_options() -> None:
    with pytest.raises(ValueError, match="at least two options"):
        DecideRequest("state", "question", ("a",), "task")


def test_decide_request_rejects_duplicate_options() -> None:
    with pytest.raises(ValueError, match="must be unique"):
        DecideRequest("state", "question", ("a", "a"), "task")


def test_decide_request_accepts_two_unique_options() -> None:
    request = DecideRequest("state", "question", ("a", "b"), "task")
    assert request.options == ("a", "b")


def test_media_input_rejects_both_data_and_url() -> None:
    with pytest.raises(ValueError, match="exactly one of data or url"):
        MediaInput("image/png", data=b"x", url="https://example.com/a.png")


def test_media_input_rejects_neither_data_nor_url() -> None:
    with pytest.raises(ValueError, match="exactly one of data or url"):
        MediaInput("image/png")


def test_media_input_accepts_data_only() -> None:
    media = MediaInput("image/png", data=b"x")
    assert media.data == b"x"
    assert media.url is None


def test_media_input_accepts_url_only() -> None:
    media = MediaInput("image/png", url="https://example.com/a.png")
    assert media.data is None
    assert media.url == "https://example.com/a.png"
