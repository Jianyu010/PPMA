"""Tests for ``ReplayAgent`` in ``ppma.hyper_agent.adapters.agents.replay`` and ``AskRecord``."""

import asyncio
import json
import logging
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import cast

import pytest
from pydantic import ValidationError

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent, ask_request_key, s1_request_key
from ppma.hyper_agent.adapters.agents.tally import TallyAgent
from ppma.hyper_agent.adapters.replay.cassette import (
    AskPayload,
    AskRecord,
    CassetteError,
    CassetteFile,
    CassetteStore,
    ProvenancePayload,
    ReplayMiss,
    UsagePayload,
)
from ppma.hyper_agent.ports import (
    AskAnswer,
    AskBudget,
    AskRequest,
    Attachment,
    ContextBlock,
    HistoryMessage,
    JsonShape,
    ModelProvenance,
    OptionsShape,
    PermanentInferenceError,
    TextShape,
    ToolSpec,
    TransientInferenceError,
    Usage,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)
SCHEMA = {"type": "object", "properties": {"verdict": {"enum": ["digest", "noise"]}}}


def _fixed_clock() -> datetime:
    return FIXED_TIME


def _store(path: Path, mode: str) -> CassetteStore:
    return CassetteStore.open(path, mode=mode)  # type: ignore[arg-type]


def _request(**overrides: object) -> AskRequest:
    fields: dict[str, object] = {
        "task": "ingest.gate",
        "instructions": "i",
        "question": "q",
        "shape": JsonShape(SCHEMA),
        "context": (ContextBlock("NOW", '"t"'),),
    }
    fields.update(overrides)
    return AskRequest(**fields)  # type: ignore[arg-type]


class _Sentinel:
    @property
    def name(self) -> str:
        return "sentinel"

    async def ask(self, request: AskRequest) -> AskAnswer:
        raise AssertionError("replay must not call the inner agent")


class _Counting:
    def __init__(self) -> None:
        self.calls = 0
        self._inner = FakeAgent({"ingest.gate": {"verdict": "noise"}}, clock=_fixed_clock)

    @property
    def name(self) -> str:
        return "counting"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.calls += 1
        return await self._inner.ask(request)


def _record(key: str = "k") -> AskRecord:
    return AskRecord(
        key=key,
        task="ingest.gate",
        response=AskPayload(
            value={"verdict": "digest"},
            calibrated=False,
            usage=UsagePayload(input_tokens=3, output_tokens=1),
            provenance=ProvenancePayload(adapter="claude_code", model="m", at=FIXED_TIME),
            calls=2,
        ),
    )


# ---------------------------------------------------------------- record


def test_record_delegates_and_persists(tmp_path: Path) -> None:
    path = tmp_path / "ask.json"
    inner = _Counting()
    wrapper = ReplayAgent(_store(path, "record"), inner, clock=_fixed_clock)
    answer = asyncio.run(wrapper.ask(_request()))
    assert answer.json == {"verdict": "noise"}
    assert wrapper.name == "replay"
    document = CassetteFile.model_validate_json(path.read_text(encoding="utf-8"))
    assert len(document.records) == 1
    record = document.records[0]
    assert isinstance(record, AskRecord)
    assert record.port == "ask"
    assert record.task == "ingest.gate"
    assert record.key == ask_request_key(_request())
    assert record.response.value == {"verdict": "noise"}


def test_a_live_call_in_record_mode_is_marked_recorded_not_replayed(tmp_path: Path) -> None:
    wrapper = ReplayAgent(_store(tmp_path / "ask.json", "record"), _Counting(), clock=_fixed_clock)
    answer = asyncio.run(wrapper.ask(_request()))
    assert answer.provenance.adapter == "record:fake"
    assert answer.provenance.at == FIXED_TIME


def test_a_cassette_hit_in_record_mode_says_it_was_a_hit(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    inner = _Counting()
    wrapper = ReplayAgent(_store(tmp_path / "ask.json", "record"), inner, clock=_fixed_clock)
    first = asyncio.run(wrapper.ask(_request()))
    with caplog.at_level(logging.INFO):
        again = asyncio.run(wrapper.ask(_request()))
    assert inner.calls == 1
    assert first.provenance.adapter == "record:fake"
    assert again.provenance.adapter == "replay:fake"
    assert again.json == first.json
    assert any("cassette hit" in message for message in caplog.messages)


def test_the_cassette_keeps_the_inner_provenance_unmarked(tmp_path: Path) -> None:
    path = tmp_path / "ask.json"
    asyncio.run(ReplayAgent(_store(path, "record"), _Counting()).ask(_request()))
    record = CassetteFile.model_validate_json(path.read_text(encoding="utf-8")).records[0]
    assert record.response.provenance.adapter == "fake"


def test_record_reuses_an_already_recorded_answer(tmp_path: Path) -> None:
    inner = _Counting()
    wrapper = ReplayAgent(_store(tmp_path / "ask.json", "record"), inner)
    asyncio.run(wrapper.ask(_request()))
    asyncio.run(wrapper.ask(_request()))
    assert inner.calls == 1
    asyncio.run(wrapper.ask(_request(question="other")))
    assert inner.calls == 2


class _Slow(_Counting):
    """Answers identically every time, after yielding, so two asks can race past the lookup."""

    async def ask(self, request: AskRequest) -> AskAnswer:
        await asyncio.sleep(0.01)
        return await super().ask(request)


def test_identical_racing_asks_make_one_live_call_and_one_hit(tmp_path: Path) -> None:
    inner = _Slow()

    async def race() -> tuple[AskAnswer, AskAnswer]:
        agent = ReplayAgent(_store(tmp_path / "take.json", "record"), inner)
        first, second = await asyncio.gather(agent.ask(_request()), agent.ask(_request()))
        return first, second

    first, second = asyncio.run(race())
    assert inner.calls == 1, "the second ask waits for the first instead of calling again"
    assert first.json == second.json
    adapters = sorted(answer.provenance.adapter for answer in (first, second))
    assert adapters == ["record:fake", "replay:fake"]


class _FailsOnce(_Slow):
    async def ask(self, request: AskRequest) -> AskAnswer:
        answer = await super().ask(request)
        if self.calls == 1:
            raise TransientInferenceError("timeout")
        return answer


def test_a_waiting_ask_asks_for_itself_when_the_first_fails(tmp_path: Path) -> None:
    inner = _FailsOnce()

    async def race() -> tuple[AskAnswer | BaseException, AskAnswer | BaseException]:
        agent = ReplayAgent(_store(tmp_path / "take.json", "record"), inner)
        return await asyncio.gather(
            agent.ask(_request()), agent.ask(_request()), return_exceptions=True
        )

    first, second = asyncio.run(race())
    assert isinstance(first, TransientInferenceError)
    assert isinstance(second, AskAnswer)
    assert second.provenance.adapter == "record:fake"
    assert inner.calls == 2


class _FailsForGood(_Slow):
    async def ask(self, request: AskRequest) -> AskAnswer:
        await super().ask(request)
        raise PermanentInferenceError("bad config")


def test_a_permanent_failure_is_shared_with_the_waiting_ask(tmp_path: Path) -> None:
    inner = _FailsForGood()

    async def race() -> tuple[AskAnswer | BaseException, AskAnswer | BaseException]:
        agent = ReplayAgent(_store(tmp_path / "take.json", "record"), inner)
        first, second = await asyncio.gather(
            agent.ask(_request()), agent.ask(_request()), return_exceptions=True
        )
        return first, second

    first, second = asyncio.run(race())
    assert isinstance(first, PermanentInferenceError)
    assert isinstance(second, PermanentInferenceError)
    assert inner.calls == 1, "a failure that can't be fixed is not asked again"


def test_two_agents_on_one_cassette_each_report_their_live_call(tmp_path: Path) -> None:
    store = _store(tmp_path / "take.json", "record")
    inner = _Slow()

    async def race() -> tuple[AskAnswer, AskAnswer]:
        one, two = ReplayAgent(store, inner), ReplayAgent(store, inner)
        first, second = await asyncio.gather(one.ask(_request()), two.ask(_request()))
        return first, second

    first, second = asyncio.run(race())
    assert inner.calls == 2
    assert [first.provenance.adapter, second.provenance.adapter] == ["record:fake", "record:fake"]
    assert len(store) == 1, "the cassette keeps the first answer"


def test_record_mode_requires_an_inner_agent(tmp_path: Path) -> None:
    with pytest.raises(CassetteError, match="requires an inner agent"):
        ReplayAgent(_store(tmp_path / "ask.json", "record"))


# ---------------------------------------------------------------- replay


def test_replay_returns_the_recorded_answer_and_marks_provenance(tmp_path: Path) -> None:
    path = tmp_path / "ask.json"
    asyncio.run(_store(path, "record").put(_record()))
    wrapper = ReplayAgent(_store(path, "replay"), _Sentinel(), key=lambda request: "k")
    answer = asyncio.run(wrapper.ask(_request()))
    assert answer.json == {"verdict": "digest"}
    assert answer.text is None
    assert answer.options is None
    assert answer.calibrated is False
    assert answer.calls == 2
    assert answer.usage == Usage(input_tokens=3, output_tokens=1)
    assert answer.provenance.adapter == "replay:claude_code"
    assert answer.provenance.model == "m"
    assert answer.provenance.at == FIXED_TIME


@pytest.mark.parametrize(
    ("read", "write"),
    [(60, 20), (0, 0), (None, 7), (9, None), (None, None)],
)
def test_record_replay_preserves_cache_usage_and_hit_tally(
    tmp_path: Path, read: int | None, write: int | None
) -> None:
    """Replay must not contact the agent or misclassify reported zero as unknown."""

    class CachedAgent(_Counting):
        async def ask(self, request: AskRequest) -> AskAnswer:
            answer = await super().ask(request)
            return replace(
                answer,
                usage=Usage(
                    input_tokens=100,
                    output_tokens=12,
                    cache_read_tokens=read,
                    cache_write_tokens=write,
                ),
            )

    path = tmp_path / "cache.json"
    writer_store = _store(path, "record")
    writer = TallyAgent(
        ReplayAgent(writer_store, CachedAgent()), mode="record", cassette=writer_store
    )
    request = _request()
    recorded = asyncio.run(writer.ask(request))
    raw = json.loads(path.read_text(encoding="utf-8"))
    assert raw["version"] == 1
    usage = raw["records"][0]["response"]["usage"]
    assert usage["cache_read_tokens"] == read
    assert usage["cache_write_tokens"] == write

    reader_store = _store(path, "replay")
    reader = TallyAgent(
        ReplayAgent(reader_store, _Sentinel()), mode="replay", cassette=reader_store
    )
    replayed = asyncio.run(reader.ask(request))
    assert replayed.usage == recorded.usage
    assert replayed.json == recorded.json
    assert replayed.provenance.adapter == "replay:fake"
    assert reader.snapshot()["misses"] == 0

    for snapshot, side in ((writer.snapshot(), "live"), (reader.snapshot(), "hits")):
        counts = snapshot[side]
        assert counts["asks"] == counts["calls"] == 1
        assert counts["input_tokens"] == 100
        assert counts["output_tokens"] == 12
        assert counts["cache_read_tokens"] == (read if read is not None else 0)
        assert counts["cache_write_tokens"] == (write if write is not None else 0)
        assert counts["cache_unreported"] == {
            "read": int(read is None),
            "write": int(write is None),
        }
        task = snapshot["tasks"][request.task]
        assert task["cache_read_unreported"] == int(read is None)
        assert task["cache_write_unreported"] == int(write is None)


def test_replay_miss_raises_and_logs_error(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    wrapper = ReplayAgent(_store(tmp_path / "ask.json", "replay"))
    with caplog.at_level(logging.ERROR), pytest.raises(ReplayMiss, match=r"ingest\.gate"):
        asyncio.run(wrapper.ask(_request()))
    assert any("replay miss" in message for message in caplog.messages)


def test_replay_ignores_records_of_other_ports(tmp_path: Path) -> None:
    path = tmp_path / "ask.json"
    wrapper = ReplayAgent(_store(path, "replay"), key=lambda request: "k")
    with pytest.raises(ReplayMiss):
        asyncio.run(wrapper.ask(_request()))


def test_round_trip_record_then_replay(tmp_path: Path) -> None:
    path = tmp_path / "ask.json"
    inner = FakeAgent({"runtime.triage": {"attend": 0.7, "ignore": 0.3}}, clock=_fixed_clock)
    request = _request(task="runtime.triage", shape=OptionsShape(("attend", "ignore")))
    recorded = asyncio.run(ReplayAgent(_store(path, "record"), inner).ask(request))
    replayed = asyncio.run(ReplayAgent(_store(path, "replay"), _Sentinel()).ask(request))
    assert replayed.options == recorded.options == {"attend": 0.7, "ignore": 0.3}
    assert recorded.provenance.adapter == "record:fake"
    assert replayed.provenance.adapter == "replay:fake"
    assert replayed.provenance.at == recorded.provenance.at


# ---------------------------------------------------------------- keys


def test_the_abstain_option_is_part_of_the_key() -> None:
    """#155: the same options with a different abstain label are a different question."""
    plain = OptionsShape(("attend", "ignore", "unsure"))
    abstaining = OptionsShape(("attend", "ignore", "unsure"), abstain="unsure")
    assert ask_request_key(_request(shape=plain)) != ask_request_key(_request(shape=abstaining))


def test_an_abstention_survives_record_and_replay(tmp_path: Path) -> None:
    """#155: the replay says the engine declined, exactly as the live answer did."""
    shape = OptionsShape(("attend", "unsure"), abstain="unsure")
    request = _request(shape=shape)
    path = tmp_path / "ask.json"
    inner = FakeAgent({"ingest.gate": {"unsure": 1.0}}, clock=_fixed_clock)
    recorded = asyncio.run(ReplayAgent(_store(path, "record"), inner).ask(request))
    assert recorded.abstained is True
    replayed = asyncio.run(ReplayAgent(_store(path, "replay")).ask(request))
    assert replayed.abstained is True


def test_key_covers_the_semantic_fields_only() -> None:
    base = ask_request_key(_request())
    assert ask_request_key(_request()) == base
    assert ask_request_key(_request(budget=AskBudget(max_seconds=1.0))) == base
    assert ask_request_key(_request(deadline=FIXED_TIME)) == base
    assert ask_request_key(_request(task="ingest.extract")) != base
    assert ask_request_key(_request(instructions="other")) != base
    assert ask_request_key(_request(question="other")) != base
    assert ask_request_key(_request(shape=TextShape())) != base
    assert ask_request_key(_request(shape=OptionsShape(("a", "b")))) != base
    assert ask_request_key(_request(context=(ContextBlock("NOW", '"u"'),))) != base
    assert ask_request_key(_request(tools=(ToolSpec("t", "d", {}),))) != base
    with_data = ask_request_key(_request(attachments=(Attachment("a", "image/png", data=b"1"),)))
    other_data = ask_request_key(_request(attachments=(Attachment("a", "image/png", data=b"2"),)))
    with_uri = ask_request_key(_request(attachments=(Attachment("a", "image/png", uri="u"),)))
    assert len({base, with_data, other_data, with_uri}) == 4


# ---------------------------------------------------------------- cassette records


def test_ask_record_round_trips_through_the_cassette_file(tmp_path: Path) -> None:
    path = tmp_path / "ask.json"
    asyncio.run(_store(path, "record").put(_record()))
    loaded = _store(path, "replay").get("ask", "k")
    assert loaded == _record()
    assert _store(path, "replay").get("decide", "k") is None


def test_a_cassette_recorded_with_a_dollar_cost_still_loads(tmp_path: Path) -> None:
    path = tmp_path / "old.json"
    asyncio.run(_store(path, "record").put(_record()))
    data = json.loads(path.read_text())
    text = json.dumps(data)
    assert "cost_usd" not in text, "new records hold no dollar figure"
    old = text.replace('"output_tokens": 1', '"output_tokens": 1, "cost_usd": 0.01')
    assert "cost_usd" in old
    path.write_text(old)
    loaded = _store(path, "replay").get("ask", "k")
    assert loaded == _record(), "the old field is accepted and dropped"


def test_ask_payload_is_strict() -> None:
    provenance = ProvenancePayload(adapter="a", at=FIXED_TIME)
    with pytest.raises(ValidationError):
        AskPayload(calibrated=False, usage=UsagePayload(), provenance=provenance, calls=0)
    with pytest.raises(ValidationError):
        AskPayload(
            options={"a": 1.5}, calibrated=False, usage=UsagePayload(), provenance=provenance
        )
    with pytest.raises(ValidationError):
        AskPayload(options={}, calibrated=False, usage=UsagePayload(), provenance=provenance)
    with pytest.raises(ValidationError):
        AskPayload.model_validate(
            {"calibrated": False, "usage": {}, "provenance": provenance.model_dump(), "x": 1}
        )


def test_inner_answer_that_is_not_recordable_is_a_cassette_error(tmp_path: Path) -> None:
    class _Bad:
        @property
        def name(self) -> str:
            return "bad"

        async def ask(self, request: AskRequest) -> AskAnswer:
            return AskAnswer(
                text=None,
                json=None,
                options={"a": 2.0},
                calibrated=False,
                provenance=ModelProvenance(adapter="bad", model=None, at=FIXED_TIME),
                usage=Usage(),
            )

    wrapper = ReplayAgent(_store(tmp_path / "ask.json", "record"), _Bad())
    with pytest.raises(CassetteError, match="not recordable"):
        asyncio.run(wrapper.ask(_request()))


def test_a_request_without_history_keeps_its_key() -> None:
    """#913: the key of a request with no history is the one recorded before history existed."""
    request = AskRequest(
        task="mission.run",
        instructions="frame",
        question="q?",
        shape=JsonShape({"type": "object"}),
        context=(ContextBlock("NOW", '"2026-10-20T09:00:00+00:00"'),),
    )
    assert ask_request_key(request) == (
        "670329090b01c1a9d723471237533f562c62c9506c03a8caa12daafd31832917"
    )


def test_history_is_part_of_the_key() -> None:
    base = ask_request_key(_request())
    one = ask_request_key(_request(history=(HistoryMessage("user", "a"),)))
    assert one != base
    assert ask_request_key(_request(history=(HistoryMessage("assistant", "a"),))) != one
    assert ask_request_key(_request(history=(HistoryMessage("user", "b"),))) != one
    labelled = HistoryMessage("user", "a", sensitivity=frozenset({"health"}), sources=("e1",))
    assert ask_request_key(_request(history=(labelled,))) != one
    assert ask_request_key(_request(history=(HistoryMessage("user", "a", sources=("e2",)),))) != one


def test_replay_key_separates_trust_and_source_contexts() -> None:
    base = ask_request_key(_request())
    assert ask_request_key(_request(sensitivity=frozenset())) != base
    assert ask_request_key(_request(sensitivity=frozenset({"health"}))) != base

    context = (ContextBlock("NOW", '"t"', sensitivity=frozenset({"health"})),)
    assert ask_request_key(_request(context=context)) != base
    assert ask_request_key(_request(context=context)) != ask_request_key(
        _request(context=(ContextBlock("NOW", '"t"', sensitivity=frozenset({"work"})),))
    )

    plain = Attachment("a", "image/png", data=b"same")
    sensitive = Attachment("a", "image/png", data=b"same", sensitivity=frozenset({"health"}))
    assert ask_request_key(_request(attachments=(plain,))) != ask_request_key(
        _request(attachments=(sensitive,))
    )
    source_a = _request(history=(HistoryMessage("user", "a", sources=("source-a",)),))
    source_b = _request(history=(HistoryMessage("user", "a", sources=("source-b",)),))
    assert ask_request_key(source_a) != ask_request_key(source_b)
    sources_one = _request(history=(HistoryMessage("user", "a", sources=("source-a", "source-b")),))
    sources_two = _request(history=(HistoryMessage("user", "a", sources=("source-b", "source-a")),))
    assert ask_request_key(sources_one) == ask_request_key(sources_two)
    assert ask_request_key(sources_one) != ask_request_key(source_a)


def test_replay_with_another_source_or_clearance_misses_without_egress(tmp_path: Path) -> None:
    path = tmp_path / "isolated.json"
    first = _request(
        sensitivity=frozenset({"health"}),
        history=(HistoryMessage("user", "a", sources=("source-a",)),),
    )
    other_source = _request(
        sensitivity=frozenset({"health"}),
        history=(HistoryMessage("user", "a", sources=("source-b",)),),
    )
    other_clearance = _request(
        sensitivity=frozenset({"work"}),
        history=(HistoryMessage("user", "a", sources=("source-a",)),),
    )
    asyncio.run(ReplayAgent(_store(path, "record"), _Counting()).ask(first))
    replay = ReplayAgent(_store(path, "replay"), _Sentinel())
    assert asyncio.run(replay.ask(first)).provenance.adapter == "replay:fake"
    with pytest.raises(ReplayMiss):
        asyncio.run(replay.ask(other_source))
    with pytest.raises(ReplayMiss):
        asyncio.run(replay.ask(other_clearance))


def test_s1_versioned_keys_isolate_engine_and_immutable_version() -> None:
    request = _request()
    first = s1_request_key(request, engine="model-a", version="rev-1")
    assert first == s1_request_key(request, engine="model-a", version="rev-1")
    assert first != ask_request_key(request), "S1 must not reuse an S2 cassette entry"
    assert first == s1_request_key(request, engine=" model-a ", version=" rev-1 ")
    assert first != s1_request_key(request, engine="model-a", version="rev-2")
    assert first != s1_request_key(request, engine="model-b", version="rev-1")
    assert first != s1_request_key(_request(question="changed"), engine="model-a", version="rev-1")
    assert first != s1_request_key(
        _request(sensitivity=frozenset({"health"})), engine="model-a", version="rev-1"
    )


@pytest.mark.parametrize(
    ("engine", "version"),
    [("", "revision"), ("model", ""), (" ", "revision"), ("model", " ")],
)
def test_s1_rejects_missing_engine_identity_or_version(engine: str, version: str) -> None:
    with pytest.raises(CassetteError, match="engine identity and immutable version"):
        s1_request_key(_request(), engine=engine, version=version)
    with pytest.raises(CassetteError, match="engine identity and immutable version"):
        ReplayAgent(_store(Path("unused.json"), "replay"), s1_engine=(engine, version))


def test_s1_record_and_replay_are_isolated_by_engine_version(tmp_path: Path) -> None:
    path = tmp_path / "s1.json"
    live = _Counting()
    request = _request()
    recorder = ReplayAgent(_store(path, "record"), live, s1_engine=("model", "rev-1"))
    recorded = asyncio.run(recorder.ask(request))
    assert recorded.provenance.adapter == "record:fake"
    assert live.calls == 1
    replay = ReplayAgent(_store(path, "replay"), _Sentinel(), s1_engine=("model", "rev-1"))
    answer = asyncio.run(replay.ask(request))
    assert answer.json == recorded.json
    assert answer.provenance.adapter == "replay:fake"
    assert answer.provenance.at == FIXED_TIME
    with pytest.raises(ReplayMiss):
        asyncio.run(
            ReplayAgent(_store(path, "replay"), _Sentinel(), s1_engine=("model", "rev-2")).ask(
                request
            )
        )
    with pytest.raises(ReplayMiss):
        asyncio.run(ReplayAgent(_store(path, "replay"), _Sentinel()).ask(request))


def test_s1_does_not_read_unversioned_s2_cassette(tmp_path: Path) -> None:
    path = tmp_path / "s2.json"
    request = _request()
    asyncio.run(ReplayAgent(_store(path, "record"), _Counting()).ask(request))
    with pytest.raises(ReplayMiss):
        asyncio.run(
            ReplayAgent(_store(path, "replay"), _Sentinel(), s1_engine=("model", "rev-1")).ask(
                request
            )
        )


def test_s1_key_refuses_ambiguous_custom_key(tmp_path: Path) -> None:
    with pytest.raises(CassetteError, match="custom cassette key"):
        ReplayAgent(
            _store(tmp_path / "ask.json", "replay"),
            key=ask_request_key,
            s1_engine=("model", "rev-1"),
        )


def test_s1_rejects_nonstring_identity_before_keying() -> None:
    with pytest.raises(CassetteError, match="engine identity and immutable version"):
        s1_request_key(_request(), engine=cast(str, None), version="rev-1")
    with pytest.raises(CassetteError, match="engine identity and immutable version"):
        s1_request_key(_request(), engine="model", version=cast(str, None))


@pytest.mark.parametrize(
    "invalid",
    ["model", ("model",), ("model", "version", "extra"), (None, "version"), ("model", None)],
)
def test_s1_replay_rejects_malformed_engine_versions(invalid: object, tmp_path: Path) -> None:
    with pytest.raises(CassetteError, match="S1 cache requires"):
        ReplayAgent(
            _store(tmp_path / "unused.json", "replay"),
            s1_engine=cast(tuple[str, str], invalid),
        )
