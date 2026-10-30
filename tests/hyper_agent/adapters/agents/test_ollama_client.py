"""Native local inference: bounded cancellation, truthful speed and no proxy (ADR-0052)."""

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest

from ppma.hyper_agent.adapters.agents.latency import LocalSpans, observing
from ppma.hyper_agent.adapters.agents.llm_client import LLMError, LLMTransientError
from ppma.hyper_agent.adapters.agents.local_policy import LocalRoutingDisabled
from ppma.hyper_agent.adapters.agents.ollama_client import OllamaClient, local_context_window
from ppma.hyper_agent.adapters.local.performance import LocalPerformance


def _finished(**changes: object) -> bytes:
    final = {
        "model": "qwen3:8b",
        "done": True,
        "done_reason": "stop",
        "message": {"content": "answer"},
        "prompt_eval_count": 100,
        "eval_count": 80,
        "eval_duration": 2_000_000_000,
        **changes,
    }
    return json.dumps(final).encode() + b"\n"


@pytest.mark.anyio
async def test_native_context_budget_usage_and_exact_generation_speed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("ALL_PROXY", "http://never-contact.invalid:1")
    requests = []

    def respond(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, content=_finished())

    metrics = LocalPerformance()
    observer = metrics.bind(("ollama", "http://127.0.0.1:11434", "qwen3:8b"))
    client = OllamaClient(
        base_url="http://127.0.0.1:11434/v1",
        model="qwen3:8b",
        context_tokens=32768,
        observer=observer,
        transport=httpx.MockTransport(respond),
    )
    answer = await client.complete(
        "ingest.gate",
        [{"role": "user", "content": "synthetic"}],
        json_mode=True,
        max_tokens=1024,
        reasoning_effort="low",
        timeout=120,
    )
    assert requests[0].url == "http://127.0.0.1:11434/api/chat"
    assert "authorization" not in requests[0].headers
    body = json.loads(requests[0].content)
    assert body["options"]["num_ctx"] == 32768
    assert body["options"]["num_predict"] == 1024
    assert body["think"] is False
    assert body["format"] == "json"
    assert answer.usage.input_tokens == 100
    assert answer.usage.output_tokens == 80
    assert metrics.snapshot()["tokens_per_second"] == 40
    assert metrics.snapshot()["generating"] is False


@pytest.mark.anyio
async def test_an_explicit_thinking_switch_wins_over_the_low_effort_heuristic() -> None:
    """``enable_thinking`` is Ollama's ``think``: an explicit choice is sent, not re-derived (#857).

    The heuristic only ever turns thinking off for a low-effort ``qwen3:`` ask. An explicit
    choice must reach the body for any model, and must not be overridden by that heuristic.
    """
    bodies: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=_finished())

    def client_for(model: str) -> OllamaClient:
        return OllamaClient(
            base_url="http://127.0.0.1:11434",
            model=model,
            context_tokens=4096,
            transport=httpx.MockTransport(respond),
        )

    # On, for a model the low-effort heuristic would otherwise silence.
    await client_for("qwen3:8b").complete(
        "command.decide", [], json_mode=False, reasoning_effort="low", enable_thinking=True
    )
    assert bodies[0]["think"] is True

    # Off, for a model the heuristic never touches.
    await client_for("llama3.2:3b").complete(
        "command.decide", [], json_mode=False, enable_thinking=False
    )
    assert bodies[1]["think"] is False

    # Absent: the heuristic keeps its own behaviour, and no switch is invented.
    await client_for("llama3.2:3b").complete("command.decide", [], json_mode=False)
    assert "think" not in bodies[2]


@pytest.mark.parametrize("url", ["https://127.0.0.1", "http://example.org", "http://a:b@127.0.0.1"])
def test_only_loopback_native_endpoints_are_accepted(url: str) -> None:
    with pytest.raises(ValueError, match="loopback"):
        OllamaClient(base_url=url, model="m", context_tokens=4096)


@pytest.mark.anyio
async def test_redirects_and_incomplete_streams_do_not_publish_answers() -> None:
    calls = []

    def redirect(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(302, headers={"location": "https://never-contact.invalid"})

    client = OllamaClient(
        base_url="http://127.0.0.1",
        model="m",
        context_tokens=4096,
        transport=httpx.MockTransport(redirect),
    )
    with pytest.raises(LLMError, match="HTTP 302"):
        await client.complete("converse.reply", [], json_mode=False)
    assert len(calls) == 1
    incomplete = OllamaClient(
        base_url="http://127.0.0.1",
        model="m",
        context_tokens=4096,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=b'{"message":{"content":"partial"}}\n')
        ),
    )
    with pytest.raises(LLMTransientError, match="before completion"):
        await incomplete.complete("converse.reply", [], json_mode=False)


@pytest.mark.anyio
async def test_api_only_admission_after_queueing_sends_no_request() -> None:
    slot = asyncio.Semaphore(0)
    allowed = [True]
    calls = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, content=_finished())

    client = OllamaClient(
        base_url="http://127.0.0.1",
        model="m",
        context_tokens=4096,
        slot=slot,
        allowed=lambda: allowed[0],
        transport=httpx.MockTransport(respond),
    )
    pending = asyncio.create_task(client.complete("ingest.gate", [], json_mode=True))
    await asyncio.sleep(0)
    allowed[0] = False
    slot.release()
    with pytest.raises(LocalRoutingDisabled):
        await pending
    assert not calls


class WaitingStream(httpx.AsyncByteStream):
    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.closed = False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        self.started.set()
        yield b'{"message":{"content":"partial"}}\n'
        await asyncio.Event().wait()

    async def aclose(self) -> None:
        self.closed = True


@pytest.mark.anyio
async def test_cancellation_closes_the_local_stream_and_clears_busy_speed() -> None:
    stream = WaitingStream()
    metrics = LocalPerformance()
    client = OllamaClient(
        base_url="http://127.0.0.1",
        model="m",
        context_tokens=4096,
        observer=metrics.bind(("ollama", "http://127.0.0.1", "m")),
        transport=httpx.MockTransport(lambda _: httpx.Response(200, stream=stream)),
    )
    pending = asyncio.create_task(client.complete("converse.reply", [], json_mode=False))
    try:
        # Bounded, so a client that never reaches the stream fails this test instead of waiting for
        # the job's timeout (#2025). ``wait_for`` cancels the wait, not the task under test.
        await asyncio.wait_for(stream.started.wait(), 1.0)
    except TimeoutError:
        pending.cancel()
        raise AssertionError("the client never started reading the response stream") from None
    assert metrics.snapshot()["generating"] is True
    pending.cancel()
    with pytest.raises(asyncio.CancelledError):
        await pending
    assert stream.closed
    assert metrics.snapshot()["generating"] is False
    assert metrics.snapshot()["tokens_per_second"] is None


@pytest.mark.parametrize("duration", [None, 0, -1, True, "1000"])
def test_bad_timing_and_old_model_callbacks_cannot_invent_a_speed(duration: object) -> None:
    metrics = LocalPerformance()
    old = metrics.bind(("ollama", "http://127.0.0.1", "old"))
    old.start()
    old.finish({"eval_count": 100, "eval_duration": duration})
    assert metrics.snapshot()["tokens_per_second"] is None
    metrics.bind(("ollama", "http://127.0.0.1", "new"))
    old.finish({"eval_count": 100, "eval_duration": 1_000_000_000})
    assert metrics.snapshot()["tokens_per_second"] is None


def test_context_requests_respect_reviewed_model_and_memory_headroom() -> None:
    assert local_context_window("qwen3:8b", 16 * 1024**3) == 40960
    assert local_context_window("qwen3:8b", 4 * 1024**3) == 4096
    # A model the catalog does not size is not a 4K model (#2113): the old 4096 said "small" where
    # the truth was "nobody knows", and it was sent to the engine as ``num_ctx``.
    assert local_context_window("unknown", 128 * 1024**3) is None
    # Memory this platform would not report is the same answer, on every platform.
    assert local_context_window("qwen3:8b", 0) is None


@pytest.mark.anyio
async def test_an_unknown_window_is_asked_of_the_runtime_once_and_then_sent() -> None:
    """#2113: the engine's own ``context_length`` answers what the catalog cannot.

    A model the shipped catalog does not list has no reviewed geometry, so ``num_ctx`` used to be
    sent as a 4096 guess and the engine really ran at 4K. The daemon knows the model it loaded, so
    ``/api/show`` is asked once and the answer is sent instead.
    """
    bodies: list[dict[str, Any]] = []
    shows: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/show":
            shows.append(request)
            return httpx.Response(200, json={"model_info": {"qwen3.context_length": 32768}})
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=_finished())

    client = OllamaClient(
        base_url="http://127.0.0.1:11434",
        model="owner-pull:latest",
        context_tokens=None,
        transport=httpx.MockTransport(respond),
    )
    await client.complete("converse.reply", [], json_mode=False)
    await client.complete("converse.reply", [], json_mode=False)
    assert [body["options"]["num_ctx"] for body in bodies] == [32768, 32768]
    assert len(shows) == 1, "the runtime is asked once per binding, not once per send"


@pytest.mark.anyio
async def test_a_runtime_that_cannot_size_the_model_omits_num_ctx() -> None:
    """#2113: unknown is not 4096. Nothing is sent, so the daemon keeps its configured window."""
    bodies: list[dict[str, Any]] = []

    def respond(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/show":
            return httpx.Response(404)
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=_finished())

    client = OllamaClient(
        base_url="http://127.0.0.1:11434",
        model="owner-pull:latest",
        context_tokens=None,
        transport=httpx.MockTransport(respond),
    )
    await client.complete("converse.reply", [], json_mode=False)
    assert "num_ctx" not in bodies[0]["options"]
    assert bodies[0]["options"]["temperature"] == 0.0, "the rest of the body is unchanged"


@pytest.mark.anyio
async def test_the_reported_span_is_the_inference_and_not_the_wait_for_the_slot() -> None:
    """#2116: a send queued behind another is not evidence about the engine.

    ``LocalInferenceSlot`` lets one local send at a time, so a 3 s inference behind 30 s of queueing
    must reach the router's latency forecast as 3 s. The client measures from the slot and reports
    it inside the scope the router opened.
    """
    slot = asyncio.Semaphore(0)
    spans = LocalSpans()
    client = OllamaClient(
        base_url="http://127.0.0.1",
        model="m",
        context_tokens=4096,
        slot=slot,
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=_finished())),
    )
    with observing(spans) as scope:
        pending = asyncio.create_task(client.complete("converse.reply", [], json_mode=False))
        await asyncio.sleep(0.2)
        slot.release()
        await pending
    assert scope.recorded is True
    (span,) = spans.values()
    assert span < 0.1, "the time spent waiting for the slot is not the engine's"


def test_latest_generation_speed_expires_without_another_inference() -> None:
    now = [datetime(2026, 10, 27, tzinfo=UTC)]
    metrics = LocalPerformance(clock=lambda: now[0])
    observer = metrics.bind(("ollama", "http://127.0.0.1", "model"))
    observer.start()
    observer.finish({"eval_count": 20, "eval_duration": 1_000_000_000})
    assert metrics.snapshot()["tokens_per_second"] == 20
    now[0] += timedelta(minutes=11)
    assert metrics.snapshot()["tokens_per_second"] is None
    assert metrics.snapshot()["speed_sampled_at"] is None


@pytest.mark.anyio
async def test_queue_timeout_has_no_egress_and_keeps_the_existing_speed() -> None:
    metrics = LocalPerformance()
    observer = metrics.bind(("ollama", "http://127.0.0.1", "model"))
    observer.start()
    observer.finish({"eval_count": 20, "eval_duration": 1_000_000_000})
    client = OllamaClient(
        base_url="http://127.0.0.1",
        model="model",
        context_tokens=4096,
        observer=observer,
        slot=asyncio.Semaphore(0),
        transport=httpx.MockTransport(lambda _: pytest.fail("queue timeout sent a request")),
    )
    with pytest.raises(LLMTransientError) as caught:
        await client.complete("ingest.extract", [], json_mode=True, timeout=0.001)
    assert caught.value.calls == 0
    assert isinstance(caught.value, TimeoutError)
    assert metrics.snapshot()["tokens_per_second"] == 20


@pytest.mark.anyio
async def test_native_event_limit_is_bounded_and_errors_do_not_leak_content() -> None:
    from ppma.hyper_agent.adapters.agents.ollama_client import MAX_EVENT_BYTES

    client = OllamaClient(
        base_url="http://127.0.0.1",
        model="model",
        context_tokens=4096,
        transport=httpx.MockTransport(
            lambda _: httpx.Response(200, content=b"private-reply" + b"x" * MAX_EVENT_BYTES + b"\n")
        ),
    )
    with pytest.raises(LLMError, match="byte limit") as caught:
        await client.complete("converse.reply", [], json_mode=False)
    assert "private-reply" not in str(caught.value)


def test_a_failed_completion_keeps_the_last_valid_speed_until_expiry() -> None:
    now = [datetime(2026, 10, 27, tzinfo=UTC)]
    metrics = LocalPerformance(clock=lambda: now[0])
    observer = metrics.bind(("ollama", "http://127.0.0.1", "model"))
    observer.start()
    observer.finish({"eval_count": 20, "eval_duration": 1_000_000_000})
    sampled = metrics.snapshot()["speed_sampled_at"]
    observer.start()
    observer.finish(None)
    assert metrics.snapshot()["tokens_per_second"] == 20
    assert metrics.snapshot()["speed_sampled_at"] == sampled
    assert metrics.snapshot()["generating"] is False
    now[0] += timedelta(minutes=11)
    assert metrics.snapshot()["tokens_per_second"] is None


@pytest.mark.anyio
@pytest.mark.parametrize(("effort", "think"), [("low", False), ("medium", False), ("high", True)])
async def test_native_boolean_thinking_is_an_explicit_effort_mapping(
    effort: str, think: bool
) -> None:
    bodies = []

    def respond(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, content=_finished())

    client = OllamaClient(
        base_url="http://127.0.0.1",
        model="qwen3:8b",
        context_tokens=4096,
        transport=httpx.MockTransport(respond),
    )
    await client.complete("command.decide", [], json_mode=True, reasoning_effort=effort)
    assert bodies[0]["think"] is think
