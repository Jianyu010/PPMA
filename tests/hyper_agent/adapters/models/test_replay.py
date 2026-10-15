"""Tests for the record/replay model-port wrappers (``..adapters.models.replay``)."""

import asyncio
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic import BaseModel

from ppma.hyper_agent.adapters.models.fake import (
    FakeDecider,
    FakeGenerator,
    FakePerceiver,
)
from ppma.hyper_agent.adapters.models.replay import (
    ReplayDecider,
    ReplayExtractor,
    ReplayGenerator,
    ReplayPerceiver,
)
from ppma.hyper_agent.adapters.replay.cassette import (
    CassetteError,
    CassetteFile,
    CassetteStore,
    DecideRecord,
    DecisionPayload,
    ExtractionPayload,
    ExtractRecord,
    GenerateRecord,
    GenerationPayload,
    PerceiveRecord,
    PerceptionPayload,
    ProvenancePayload,
    ReplayMiss,
    UsagePayload,
)
from ppma.hyper_agent.ports import (
    ChatMessage,
    DecideRequest,
    Decision,
    Extraction,
    GenerateRequest,
    Generation,
    MediaInput,
    ModelProvenance,
    Perception,
    Usage,
)

FIXED_TIME = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)


def _fixed_clock() -> datetime:
    return FIXED_TIME


def _provenance() -> ProvenancePayload:
    return ProvenancePayload(adapter="fixture", model=None, at=FIXED_TIME)


def _store(path: Path, mode: str) -> CassetteStore:
    return CassetteStore.open(path, mode=mode)  # type: ignore[arg-type]


async def _collect(stream: AsyncIterator[str]) -> str:
    return "".join([chunk async for chunk in stream])


class _SampleSchema(BaseModel):
    title: str
    count: int


class _OtherSchema(BaseModel):
    label: str


class _SendinelDecider:
    """An inner Decider that fails if replay ever calls it."""

    async def decide(self, request: DecideRequest) -> Decision:
        raise AssertionError("replay must not call the inner decider")


class _CountingDecider:
    def __init__(self, *, rules: dict[str, str] | None = None) -> None:
        self.calls = 0
        self._delegate = FakeDecider(rules=rules, clock=_fixed_clock)

    async def decide(self, request: DecideRequest) -> Decision:
        self.calls += 1
        await asyncio.sleep(0)
        return await self._delegate.decide(request)


class _BadDecisionDecider:
    async def decide(self, request: DecideRequest) -> Decision:
        return Decision(
            value=request.options[0],
            probabilities={"a": 0.4, "b": 0.4},
            calibrated=True,
            provenance=ModelProvenance(adapter="bad", model=None, at=FIXED_TIME),
        )


class _UncalibratedExtractor:
    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        return Extraction(
            value=schema.model_validate_json(content),
            confidence=0.42,
            calibrated=False,
            provenance=ModelProvenance(adapter="llm", model=None, at=FIXED_TIME),
        )


class _EmptyStreamGenerator:
    async def generate(self, request: GenerateRequest) -> Generation:
        return Generation(
            text="",
            usage=Usage(),
            provenance=ModelProvenance(adapter="empty", model=None, at=FIXED_TIME),
        )

    def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        async def chunks() -> AsyncIterator[str]:
            if False:
                yield ""

        return chunks()


class _SentinelGenerator:
    def __init__(self) -> None:
        self.calls = 0

    async def generate(self, request: GenerateRequest) -> Generation:
        self.calls += 1
        return Generation(
            text="live",
            usage=Usage(input_tokens=1, output_tokens=1, cost_usd=0.01),
            provenance=ModelProvenance(adapter="live", model="m", at=FIXED_TIME),
        )

    def stream(self, request: GenerateRequest) -> AsyncIterator[str]:
        async def chunks() -> AsyncIterator[str]:
            yield "live"

        return chunks()


class _SequencedDecider:
    """A decider that returns a different valid answer on each call."""

    def __init__(self) -> None:
        self.calls = 0

    async def decide(self, request: DecideRequest) -> Decision:
        self.calls += 1
        value = "a" if self.calls == 1 else "b"
        await asyncio.sleep(0)
        return Decision(
            value=value,
            probabilities={"a": 0.5, "b": 0.5},
            calibrated=True,
            provenance=ModelProvenance(adapter="live", model=None, at=FIXED_TIME),
        )


class _SentinelExtractor:
    """An inner Extractor that fails if record reuse ever calls it."""

    async def extract[T: BaseModel](
        self, content: str, schema: type[T], *, task: str
    ) -> Extraction[T]:
        raise AssertionError("record reuse must not call the inner extractor")


class _SentinelPerceiver:
    """An inner Perceiver that fails if record reuse ever calls it."""

    async def perceive(self, media: MediaInput, *, task: str) -> Perception:
        raise AssertionError("record reuse must not call the inner perceiver")


# ----------------------------------------------------------------- decide


def test_decider_record_delegates_and_persists(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    cassette = _store(path, "record")
    wrapper = ReplayDecider(cassette, inner=FakeDecider(rules={"t": "b"}, clock=_fixed_clock))
    request = DecideRequest("state", "question", ("a", "b"), "t")
    decision = asyncio.run(wrapper.decide(request))
    assert decision.value == "b"
    document = CassetteFile.model_validate_json(path.read_text(encoding="utf-8"))
    assert len(document.records) == 1


def test_decider_replay_returns_recorded_and_marks_provenance(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    seed = _store(path, "record")
    record = DecideRecord(
        key="k",
        task="t",
        response=DecisionPayload(
            value="a",
            probabilities={"a": 0.7, "b": 0.3},
            calibrated=False,
            provenance=_provenance(),
        ),
    )
    asyncio.run(seed.put(record))

    replay = _store(path, "replay")
    wrapper = ReplayDecider(replay, inner=_SendinelDecider(), key=lambda request: "k")
    decision = asyncio.run(wrapper.decide(DecideRequest("s", "q", ("a", "b"), "t")))
    assert decision.value == "a"
    assert decision.calibrated is False
    assert decision.probabilities == {"a": 0.7, "b": 0.3}
    assert decision.provenance.adapter == "replay:fixture"
    assert decision.provenance.at == FIXED_TIME


def test_decider_replay_miss_raises(tmp_path: Path) -> None:
    wrapper = ReplayDecider(_store(tmp_path / "c.json", "replay"))
    with pytest.raises(ReplayMiss):
        asyncio.run(wrapper.decide(DecideRequest("s", "q", ("a", "b"), "t")))


def test_decider_different_state_and_options_use_distinct_keys(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    record = _store(path, "record")
    inner = FakeDecider(rules={"t": "b"}, clock=_fixed_clock)
    wrapper = ReplayDecider(record, inner=inner)
    first = DecideRequest("state-1", "q", ("a", "b"), "t")
    second = DecideRequest("state-2", "q", ("x", "y"), "t")
    asyncio.run(wrapper.decide(first))
    asyncio.run(wrapper.decide(second))
    document = CassetteFile.model_validate_json(path.read_text(encoding="utf-8"))
    assert len(document.records) == 2


def test_decider_replay_rejects_value_not_in_requested_options(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    seed = _store(path, "record")
    asyncio.run(
        seed.put(
            DecideRecord(
                key="k",
                task="t",
                response=DecisionPayload(
                    value="a", probabilities={"a": 1.0}, calibrated=True, provenance=_provenance()
                ),
            )
        )
    )
    wrapper = ReplayDecider(_store(path, "replay"), key=lambda request: "k")
    with pytest.raises(ReplayMiss):
        asyncio.run(wrapper.decide(DecideRequest("s", "q", ("b", "c"), "t")))


def test_decider_record_rejects_invalid_inner_decision(tmp_path: Path) -> None:
    wrapper = ReplayDecider(_store(tmp_path / "c.json", "record"), inner=_BadDecisionDecider())
    with pytest.raises(CassetteError):
        asyncio.run(wrapper.decide(DecideRequest("s", "q", ("a", "b"), "t")))


def test_decider_concurrent_identical_calls_record_once(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    cassette = _store(path, "record")
    inner = _CountingDecider()
    wrapper = ReplayDecider(cassette, inner=inner)
    request = DecideRequest("s", "q", ("a", "b"), "t")

    async def run_all() -> None:
        await asyncio.gather(*(wrapper.decide(request) for _ in range(10)))

    asyncio.run(run_all())
    assert inner.calls == 10
    document = CassetteFile.model_validate_json(path.read_text(encoding="utf-8"))
    assert len(document.records) == 1


def test_decider_record_reuses_recorded_answer_and_calls_inner_once(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    inner = _CountingDecider()
    wrapper = ReplayDecider(_store(path, "record"), inner=inner)
    request = DecideRequest("s", "q", ("a", "b"), "t")
    first = asyncio.run(wrapper.decide(request))
    second = asyncio.run(wrapper.decide(request))
    assert first == second
    assert inner.calls == 1
    document = CassetteFile.model_validate_json(path.read_text(encoding="utf-8"))
    assert len(document.records) == 1


def test_decider_record_reuse_skips_the_inner_port(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    asyncio.run(
        _store(path, "record").put(
            DecideRecord(
                key="k",
                task="t",
                response=DecisionPayload(
                    value="a",
                    probabilities={"a": 0.7, "b": 0.3},
                    calibrated=False,
                    provenance=_provenance(),
                ),
            )
        )
    )
    wrapper = ReplayDecider(
        _store(path, "record"), inner=_SendinelDecider(), key=lambda request: "k"
    )
    decision = asyncio.run(wrapper.decide(DecideRequest("s", "q", ("a", "b"), "t")))
    assert decision.value == "a"


def test_decider_concurrent_identical_calls_share_the_first_answer(tmp_path: Path) -> None:
    path = tmp_path / "decide.json"
    inner = _SequencedDecider()
    wrapper = ReplayDecider(_store(path, "record"), inner=inner)
    request = DecideRequest("s", "q", ("a", "b"), "t")

    async def run_all() -> list[Decision]:
        return list(await asyncio.gather(wrapper.decide(request), wrapper.decide(request)))

    first, second = asyncio.run(run_all())
    assert first == second
    assert inner.calls == 2
    document = CassetteFile.model_validate_json(path.read_text(encoding="utf-8"))
    assert len(document.records) == 1
    record = document.records[0]
    assert isinstance(record, DecideRecord)
    assert record.response.value == first.value


# ----------------------------------------------------------------- extract


def test_extractor_record_replay_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "extract.json"
    record = _store(path, "record")
    extraction = asyncio.run(
        ReplayExtractor(record, inner=_UncalibratedExtractor()).extract(
            '{"title": "hi", "count": 2}', _SampleSchema, task="t"
        )
    )
    assert extraction.value == _SampleSchema(title="hi", count=2)
    assert extraction.calibrated is False

    replayed = asyncio.run(
        ReplayExtractor(_store(path, "replay")).extract(
            '{"title": "hi", "count": 2}', _SampleSchema, task="t"
        )
    )
    assert replayed.value == extraction.value
    assert replayed.confidence == 0.42
    assert replayed.calibrated is False
    assert replayed.provenance.adapter == "replay:llm"


def test_extractor_replay_miss_raises(tmp_path: Path) -> None:
    with pytest.raises(ReplayMiss):
        asyncio.run(
            ReplayExtractor(_store(tmp_path / "c.json", "replay")).extract(
                "{}", _SampleSchema, task="t"
            )
        )


def test_extractor_record_reuse_skips_the_inner_port(tmp_path: Path) -> None:
    path = tmp_path / "extract.json"
    asyncio.run(
        _store(path, "record").put(
            ExtractRecord(
                key="k",
                task="t",
                schema_name="_SampleSchema",
                response=ExtractionPayload(
                    value={"title": "hi", "count": 2},
                    confidence=None,
                    calibrated=False,
                    provenance=_provenance(),
                ),
            )
        )
    )
    wrapper = ReplayExtractor(
        _store(path, "record"),
        inner=_SentinelExtractor(),
        key=lambda content, schema, task: "k",
    )
    extraction = asyncio.run(wrapper.extract("anything", _SampleSchema, task="t"))
    assert extraction.value == _SampleSchema(title="hi", count=2)


def test_extractor_schema_mismatch_is_a_miss(tmp_path: Path) -> None:
    path = tmp_path / "extract.json"
    seed = _store(path, "record")
    asyncio.run(
        seed.put(
            ExtractRecord(
                key="k",
                task="t",
                schema_name="_SampleSchema",
                response=ExtractionPayload(
                    value={"title": "hi", "count": 2},
                    confidence=None,
                    calibrated=False,
                    provenance=_provenance(),
                ),
            )
        )
    )
    wrapper = ReplayExtractor(
        _store(path, "replay"),
        key=lambda content, schema, task: "k",
    )
    with pytest.raises(ReplayMiss):
        asyncio.run(wrapper.extract('{"label": "x"}', _OtherSchema, task="t"))


def test_extractor_replay_rejects_value_that_fails_schema(tmp_path: Path) -> None:
    path = tmp_path / "extract.json"
    seed = _store(path, "record")
    asyncio.run(
        seed.put(
            ExtractRecord(
                key="k",
                task="t",
                schema_name="_SampleSchema",
                response=ExtractionPayload(
                    value={"wrong": 1},
                    confidence=None,
                    calibrated=False,
                    provenance=_provenance(),
                ),
            )
        )
    )
    wrapper = ReplayExtractor(
        _store(path, "replay"),
        key=lambda content, schema, task: "k",
    )
    with pytest.raises(ReplayMiss):
        asyncio.run(wrapper.extract("anything", _SampleSchema, task="t"))


# ----------------------------------------------------------------- perceive


def test_perceiver_record_replay_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "perceive.json"
    media = MediaInput("image/png", data=b"\x89PNG")
    perception = asyncio.run(
        ReplayPerceiver(_store(path, "record"), inner=FakePerceiver(clock=_fixed_clock)).perceive(
            media, task="t"
        )
    )
    replayed = asyncio.run(ReplayPerceiver(_store(path, "replay")).perceive(media, task="t"))
    assert replayed.text == perception.text
    assert replayed.confidence == perception.confidence
    assert replayed.calibrated == perception.calibrated
    assert replayed.provenance.adapter == "replay:fake"


def test_perceiver_replay_miss_raises(tmp_path: Path) -> None:
    with pytest.raises(ReplayMiss):
        asyncio.run(
            ReplayPerceiver(_store(tmp_path / "c.json", "replay")).perceive(
                MediaInput("image/png", data=b"x"), task="t"
            )
        )


def test_perceiver_record_reuse_skips_the_inner_port(tmp_path: Path) -> None:
    path = tmp_path / "perceive.json"
    media = MediaInput("image/png", data=b"\x89PNG")
    asyncio.run(
        _store(path, "record").put(
            PerceiveRecord(
                key="k",
                task="t",
                response=PerceptionPayload(
                    text="recorded", confidence=None, calibrated=False, provenance=_provenance()
                ),
            )
        )
    )
    wrapper = ReplayPerceiver(
        _store(path, "record"), inner=_SentinelPerceiver(), key=lambda media, task: "k"
    )
    perception = asyncio.run(wrapper.perceive(media, task="t"))
    assert perception.text == "recorded"


# ----------------------------------------------------------------- generate


def test_generator_record_replay_generate(tmp_path: Path) -> None:
    path = tmp_path / "generate.json"
    request = GenerateRequest(messages=(ChatMessage("user", "hello"),), task="t")
    recorded = asyncio.run(
        ReplayGenerator(_store(path, "record"), inner=FakeGenerator(clock=_fixed_clock)).generate(
            request
        )
    )
    replayed = asyncio.run(ReplayGenerator(_store(path, "replay")).generate(request))
    assert replayed.text == recorded.text
    assert replayed.usage == recorded.usage
    assert replayed.provenance.adapter == "replay:fake"


def test_generator_record_reuse_skips_the_inner_port(tmp_path: Path) -> None:
    path = tmp_path / "generate.json"
    request = GenerateRequest(messages=(ChatMessage("user", "hello"),), task="t")
    asyncio.run(
        _store(path, "record").put(
            GenerateRecord(
                key="k",
                task="t",
                method="generate",
                response=GenerationPayload(
                    text="recorded",
                    usage=UsagePayload(input_tokens=3, output_tokens=4, cost_usd=0.0),
                    provenance=_provenance(),
                ),
            )
        )
    )
    sentinel = _SentinelGenerator()
    wrapper = ReplayGenerator(
        _store(path, "record"), inner=sentinel, key=lambda request, method: "k"
    )
    generation = asyncio.run(wrapper.generate(request))
    assert generation.text == "recorded"
    assert sentinel.calls == 0


def test_generator_replay_miss_raises(tmp_path: Path) -> None:
    request = GenerateRequest(messages=(ChatMessage("user", "hello"),), task="t")
    with pytest.raises(ReplayMiss):
        asyncio.run(ReplayGenerator(_store(tmp_path / "c.json", "replay")).generate(request))


def test_generator_stream_record_and_replay(tmp_path: Path) -> None:
    path = tmp_path / "stream.json"
    request = GenerateRequest(messages=(ChatMessage("user", "hello   world"),), task="t")
    record = _store(path, "record")
    wrapper = ReplayGenerator(record, inner=FakeGenerator(clock=_fixed_clock), source="fixture")
    streamed = asyncio.run(_collect(wrapper.stream(request)))
    assert streamed == "fake: hello   world"

    replayed = asyncio.run(_collect(ReplayGenerator(_store(path, "replay")).stream(request)))
    assert replayed == streamed


def test_generator_empty_stream_records_and_replays(tmp_path: Path) -> None:
    path = tmp_path / "empty.json"
    request = GenerateRequest(messages=(ChatMessage("user", "x"),), task="t")
    record = _store(path, "record")
    assert (
        asyncio.run(
            _collect(ReplayGenerator(record, inner=_EmptyStreamGenerator()).stream(request))
        )
        == ""
    )
    assert asyncio.run(_collect(ReplayGenerator(_store(path, "replay")).stream(request))) == ""


def test_generator_stream_replay_miss_raises_when_called(tmp_path: Path) -> None:
    wrapper = ReplayGenerator(_store(tmp_path / "c.json", "replay"))
    request = GenerateRequest(messages=(ChatMessage("user", "x"),), task="t")
    with pytest.raises(ReplayMiss):
        wrapper.stream(request)


def test_generator_and_stream_have_distinct_keys(tmp_path: Path) -> None:
    path = tmp_path / "both.json"
    request = GenerateRequest(messages=(ChatMessage("user", "hi"),), task="t")
    record = _store(path, "record")
    sentinel = _SentinelGenerator()
    wrapper = ReplayGenerator(record, inner=sentinel)
    asyncio.run(wrapper.generate(request))
    asyncio.run(_collect(wrapper.stream(request)))
    document = CassetteFile.model_validate_json(path.read_text(encoding="utf-8"))
    assert len(document.records) == 2


def test_generator_method_mismatch_is_a_miss(tmp_path: Path) -> None:
    path = tmp_path / "generate.json"
    request = GenerateRequest(messages=(ChatMessage("user", "hi"),), task="t")
    asyncio.run(
        ReplayGenerator(_store(path, "record"), inner=FakeGenerator(clock=_fixed_clock)).generate(
            request
        )
    )
    with pytest.raises(ReplayMiss):
        ReplayGenerator(_store(path, "replay")).stream(request)


def test_stream_provenance_is_replay_marked(tmp_path: Path) -> None:
    path = tmp_path / "stream.json"
    request = GenerateRequest(messages=(ChatMessage("user", "x"),), task="t")
    asyncio.run(
        _collect(
            ReplayGenerator(
                _store(path, "record"), inner=FakeGenerator(clock=_fixed_clock), source="fixture"
            ).stream(request)
        )
    )
    document = CassetteFile.model_validate_json(path.read_text(encoding="utf-8"))
    record = document.records[0]
    assert record.port == "generate"
    assert record.response.provenance.adapter == "fixture"
