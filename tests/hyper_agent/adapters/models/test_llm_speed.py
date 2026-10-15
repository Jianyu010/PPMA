"""Regression coverage for task budgets and complete call accounting (#263)."""

import asyncio
import time
import urllib.request
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.models.llm import LLMClient, LLMError, LLMInference, post_json
from ppma.hyper_agent.adapters.models.llm_policy import LLMPolicy, TaskPolicy, load_policy
from ppma.hyper_agent.adapters.models.replay import ReplayExtractor, ReplayGenerator
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore, ExtractionPayload
from ppma.hyper_agent.ports import ChatMessage, DecideRequest, GenerateRequest
from ppma.hyper_agent.ports.calls import ModelCall, observe_calls
from tests.hyper_agent.adapters.models.test_llm import (
    FakeTransport,
    _fixed_clock,
    _response,
    _SampleSchema,
)


def test_deepseek_fast_tasks_disable_thinking_and_judgment_is_bounded() -> None:
    transport = FakeTransport([_response("{}"), _response("review"), _response("dispatch")])
    client = LLMClient(base_url="http://x", model="DeepSeek-V4.1-Flash", post=transport)

    async def run() -> None:
        await client.complete("surface.action_plan", [], json_mode=True)
        await client.complete("surface.action", [], json_mode=False)
        await client.complete("dispatch.run", [], json_mode=False)

    asyncio.run(run())
    fast, action, slow = [call[2] for call in transport.calls]
    assert action["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in action
    assert fast["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in fast
    assert slow["thinking"] == {"type": "enabled"}
    assert slow["reasoning_effort"] == "low"
    assert fast["max_tokens"] == 4096
    assert slow["max_tokens"] == 4096


def test_explicit_policy_and_request_cap_use_the_smaller_budget() -> None:
    transport = FakeTransport([_response("ok")])
    policy = LLMPolicy(
        reasoning_style="effort",
        tasks={"surface.action": TaskPolicy(effort="none", max_tokens=128)},
    )
    client = LLMClient(base_url="http://x", model="m", post=transport, policy=policy)
    asyncio.run(client.complete("surface.action", [], json_mode=False, max_tokens=64))
    body = transport.calls[0][2]
    assert body["reasoning_effort"] == "none"
    assert body["max_tokens"] == 64
    assert "thinking" not in body


def test_extraction_retry_usage_includes_both_answers_and_reasoning() -> None:
    first = _response("invalid")
    first["usage"]["completion_tokens_details"] = {"reasoning_tokens": 2}
    second = _response('{"title":"ok","count":1}')
    second["usage"]["completion_tokens_details"] = {"reasoning_tokens": 3}
    transport = FakeTransport([first, second])
    inference = LLMInference(
        LLMClient(base_url="http://x", model="m", post=transport), clock=_fixed_clock
    )
    result = asyncio.run(inference.extract("x", _SampleSchema, task="memory.interpret"))
    assert result.usage.input_tokens == 6
    assert result.usage.output_tokens == 10
    assert result.usage.reasoning_tokens == 5
    assert result.usage.calls == 2


def test_scoring_reports_usage_and_unknown_reasoning_is_not_zero() -> None:
    transport = FakeTransport([_response('{"value":"issue"}')])
    inference = LLMInference(
        LLMClient(base_url="http://x", model="m", post=transport), clock=_fixed_clock
    )
    result = asyncio.run(
        inference.decide(DecideRequest("x", "q", ("issue", "withhold"), "surface.command"))
    )
    assert result.usage.calls == 1
    assert result.usage.input_tokens == 3
    assert result.usage.reasoning_tokens is None


def test_transport_retry_and_truncation_are_observed_with_usage() -> None:
    response = _response("partial")
    response["choices"][0]["finish_reason"] = "length"
    transport = FakeTransport([TimeoutError(), response])
    calls: list[ModelCall] = []
    client = LLMClient(base_url="http://x", model="m", post=transport, retry_delay=0)
    with observe_calls(calls.append), pytest.raises(LLMError, match="token budget") as error:
        asyncio.run(client.complete("surface.action", [], json_mode=False))
    assert [call.status for call in calls] == ["TimeoutError", "length"]
    assert error.value.usage.calls == 2
    assert error.value.usage.reported_calls == 1
    assert error.value.usage.output_tokens == 5


def test_extract_usage_roundtrips_and_legacy_payload_has_unknown_usage(tmp_path: Path) -> None:
    transport = FakeTransport([_response('{"title":"ok","count":1}')])
    inference = LLMInference(
        LLMClient(base_url="http://x", model="m", post=transport), clock=_fixed_clock
    )
    path = tmp_path / "cassette.json"
    recorder = ReplayExtractor(CassetteStore.open(path, mode="record"), inner=inference)
    recorded = asyncio.run(recorder.extract("x", _SampleSchema, task="memory.interpret"))
    replay = ReplayExtractor(CassetteStore.open(path, mode="replay"))
    calls: list[ModelCall] = []
    with observe_calls(calls.append):
        result = asyncio.run(replay.extract("x", _SampleSchema, task="memory.interpret"))
    assert result.usage == recorded.usage
    assert result.usage.calls == 1
    assert calls[0].replay is True
    legacy = ExtractionPayload(
        value={},
        calibrated=False,
        provenance={
            "adapter": "llm",
            "at": _fixed_clock(),
        },
    )
    assert legacy.usage.calls == 0
    assert legacy.usage.reasoning_tokens is None


def test_policy_file_merges_task_defaults_and_rejects_invalid_caps(tmp_path: Path) -> None:
    path = tmp_path / "policy.toml"
    path.write_text(
        'reasoning_style = "effort"\n[tasks."surface.action"]\n'
        'effort = "none"\nmax_tokens = 2048\n',
        encoding="utf-8",
    )
    policy = load_policy(path)
    assert policy.for_task("surface.action").effort == "none"
    assert policy.for_task("memory.interpret").max_tokens == 8192
    assert policy.controls("m", "surface.action") == {"reasoning_effort": "none"}
    with pytest.raises(ValueError, match="greater than 0"):
        TaskPolicy(max_tokens=0)


def test_recorded_stream_keeps_live_usage_and_replay_does_not_double_count(tmp_path: Path) -> None:
    transport = FakeTransport([_response("hello")])
    inference = LLMInference(
        LLMClient(base_url="http://x", model="m", post=transport), clock=_fixed_clock
    )
    path = tmp_path / "stream.json"
    recorder = ReplayGenerator(CassetteStore.open(path, mode="record"), inner=inference)
    request = GenerateRequest((ChatMessage("user", "hi"),), "converse.reply")

    async def collect(generator: ReplayGenerator) -> str:
        return "".join([part async for part in generator.stream(request)])

    assert asyncio.run(collect(recorder)) == "hello"
    replay = ReplayGenerator(CassetteStore.open(path, mode="replay"))
    calls: list[ModelCall] = []
    with observe_calls(calls.append):
        assert asyncio.run(collect(replay)) == "hello"
    assert len(calls) == 1
    assert calls[0].replay is True
    assert calls[0].usage.calls == 1
    assert calls[0].usage.input_tokens == 3
    assert calls[0].model == "test-model"


def test_keepalives_cannot_extend_the_response_deadline(monkeypatch: pytest.MonkeyPatch) -> None:
    import ppma.hyper_agent.adapters.models.llm as llm

    elapsed = [0.0]

    class Response:
        def read1(self, size: int) -> bytes:
            elapsed[0] += 0.6
            return b" "

        def read(self) -> bytes:
            return b'{"choices":[]}'

    @contextmanager
    def open_response(*args: Any, **kwargs: Any) -> Any:
        yield Response()

    monkeypatch.setattr(llm, "perf_counter", lambda: elapsed[0])
    monkeypatch.setattr(urllib.request, "urlopen", open_response)
    with pytest.raises(TimeoutError, match="wall deadline"):
        post_json("http://x", {}, {}, 1)
    assert elapsed[0] < 2


@pytest.mark.anyio
async def test_slow_transport_cannot_hold_the_async_lane_past_its_timeout() -> None:
    def delayed(*args: Any) -> dict[str, Any]:
        time.sleep(0.3)
        return _response("ok")

    client = LLMClient(base_url="http://x", model="m", post=delayed, timeout=0.01, retry_delay=0)
    started = time.perf_counter()
    with pytest.raises(LLMError, match="TimeoutError") as error:
        await client.complete("surface.command", [], json_mode=True)
    assert time.perf_counter() - started < 0.25
    assert error.value.usage.calls == 2
