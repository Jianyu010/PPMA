"""Issue #157: physical HTTP 400 compatibility sends are accounted for.

All tests inject a fake HTTP transport; no sockets, credentials, or paid inference.
The S2 Space/day + Dispatch monetary reservation is separate open work in #157.
"""

import asyncio
import email.message
import threading
import urllib.error
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.call_policy import CallPolicy, CallPolicyAgent
from ppma.hyper_agent.adapters.agents.llm_client import LLMClient
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.adapters.agents.tally import CallCap, CappedAgent, TallyAgent
from ppma.hyper_agent.ports import (
    AskBudget,
    AskRequest,
    BudgetExhaustedError,
    JsonShape,
    PermanentInferenceError,
    TextShape,
    UnverifiableBudgetError,
)

NOW = datetime(2026, 10, 21, tzinfo=UTC)
SCHEMA = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
}


def _http_error(code: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://example.invalid/v1/chat/completions",
        code,
        "error",
        email.message.Message(),
        None,
    )


def _reply(text: str = "ok") -> dict[str, Any]:
    return {
        "model": "fake",
        "choices": [{"message": {"content": text}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 1},
    }


class ScriptedPost:
    def __init__(self, *responses: dict[str, Any] | Exception) -> None:
        self.responses = list(responses)
        self.sent: list[dict[str, Any]] = []
        self._lock = threading.Lock()

    def __call__(
        self, _url: str, _headers: dict[str, str], body: dict[str, Any], _timeout: float
    ) -> dict[str, Any]:
        with self._lock:
            self.sent.append(body)
            result = self.responses.pop(0)
        if isinstance(result, Exception):
            raise result
        return result


def _request(*, json_shape: bool = False) -> AskRequest:
    return AskRequest(
        task="ingest.gate",
        instructions="system",
        question="question",
        shape=JsonShape(SCHEMA) if json_shape else TextShape(),
        budget=AskBudget(max_seconds=3.0, max_tokens=16, effort="low"),
    )


def _agent(post: Any) -> OpenAIAgent:
    return OpenAIAgent(
        LLMClient(base_url="https://example.invalid/v1", model="fake", post=post),
        clock=lambda: NOW,
    )


def test_http_400_compat_success_counts_both_physical_posts() -> None:
    post = ScriptedPost(_http_error(400), _reply())
    cap = CallCap(2)
    tally = TallyAgent(CappedAgent(_agent(post), cap), cap=cap)
    answer = asyncio.run(tally.ask(_request()))
    assert len(post.sent) == 2
    assert "max_tokens" in post.sent[0]
    assert "max_tokens" not in post.sent[1]
    assert answer.calls == 2
    assert cap.render() == {"max_calls": 2, "sent": 2, "refused": 0}
    assert tally.snapshot()["live"]["calls"] == 2
    with pytest.raises(BudgetExhaustedError) as refused:
        asyncio.run(tally.ask(_request()))
    assert refused.value.calls == 0
    assert len(post.sent) == 2


def test_second_http_400_error_counts_both_physical_posts() -> None:
    post = ScriptedPost(_http_error(400), _http_error(400))
    cap = CallCap(2)
    with pytest.raises(PermanentInferenceError, match="HTTP 400") as caught:
        asyncio.run(CappedAgent(_agent(post), cap).ask(_request()))
    assert len(post.sent) == 2
    assert caught.value.calls == 2
    assert cap.render()["sent"] == 2


def test_http_400_then_503_then_policy_retry_counts_three_posts() -> None:
    post = ScriptedPost(_http_error(400), _http_error(503), _reply())
    cap = CallCap(5)
    agent = CallPolicyAgent(
        CappedAgent(_agent(post), cap),
        clock=lambda: NOW,
        policy=CallPolicy(max_attempts=2, base_delay=0.0, max_delay=0.0),
    )
    answer = asyncio.run(agent.ask(_request()))
    assert len(post.sent) == 3
    assert answer.calls == 3
    assert cap.render()["sent"] == 3


def test_compat_and_shape_reask_count_all_three_posts() -> None:
    post = ScriptedPost(_http_error(400), _reply('{"ok": "wrong"}'), _reply('{"ok": true}'))
    cap = CallCap(4)
    answer = asyncio.run(CappedAgent(_agent(post), cap).ask(_request(json_shape=True)))
    assert len(post.sent) == 3
    assert answer.calls == 3
    assert cap.render()["sent"] == 3


def test_http_401_is_permanent_and_never_compat_retried() -> None:
    post = ScriptedPost(_http_error(401), _reply("never"))
    with pytest.raises(PermanentInferenceError, match="HTTP 401") as caught:
        asyncio.run(_agent(post).ask(_request()))
    assert caught.value.calls == 1
    assert len(post.sent) == 1


def test_429_uses_only_call_policy_and_counts_both_posts() -> None:
    post = ScriptedPost(_http_error(429), _reply())
    cap = CallCap(3)
    agent = CallPolicyAgent(
        CappedAgent(_agent(post), cap),
        clock=lambda: NOW,
        policy=CallPolicy(max_attempts=2, base_delay=0.0, max_delay=0.0),
    )
    answer = asyncio.run(agent.ask(_request()))
    assert len(post.sent) == 2
    assert answer.calls == 2
    assert cap.render()["sent"] == 2


def test_two_concurrent_compat_fallbacks_count_four_posts() -> None:
    rendezvous = threading.Barrier(2, timeout=5)
    sent: list[dict[str, Any]] = []
    lock = threading.Lock()

    def post(
        _url: str, _headers: dict[str, str], body: dict[str, Any], _timeout: float
    ) -> dict[str, Any]:
        with lock:
            sent.append(body)
        if "max_tokens" in body:
            rendezvous.wait()
            raise _http_error(400)
        return _reply()

    async def scenario() -> None:
        cap = CallCap(4)
        agent = CappedAgent(_agent(post), cap)
        first, second = await asyncio.gather(agent.ask(_request()), agent.ask(_request()))
        assert (first.calls, second.calls) == (2, 2)
        assert len(sent) == 4
        assert cap.render()["sent"] == 4

    asyncio.run(scenario())


def test_cancelled_inflight_transport_retains_call_cap_liability() -> None:
    entered = threading.Event()
    release = threading.Event()
    sent: list[dict[str, Any]] = []

    def post(
        _url: str, _headers: dict[str, str], body: dict[str, Any], _timeout: float
    ) -> dict[str, Any]:
        sent.append(body)
        entered.set()
        assert release.wait(5)
        return _reply()

    async def scenario() -> None:
        cap = CallCap(2)
        agent = CappedAgent(_agent(post), cap)
        task = asyncio.create_task(agent.ask(_request()))
        try:
            assert await asyncio.to_thread(entered.wait, 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            with pytest.raises(BudgetExhaustedError):
                await agent.ask(_request())
            assert len(sent) == 1
        finally:
            release.set()

    asyncio.run(scenario())


@pytest.mark.parametrize("limit", [0.0, 0.01])
def test_explicit_money_cap_without_pre_egress_provider_bound_is_zero_post(
    limit: float,
) -> None:
    post = ScriptedPost()
    request = replace(
        _request(),
        task="mission.run",
        budget=replace(_request().budget, max_cost_usd=limit),
    )
    with pytest.raises(UnverifiableBudgetError, match="cannot be verified") as caught:
        asyncio.run(_agent(post).ask(request))
    assert caught.value.calls == 0
    assert post.sent == []


def test_zero_wall_budget_is_zero_post_even_with_compat_fields() -> None:
    post = ScriptedPost()
    agent = CallPolicyAgent(_agent(post), clock=lambda: NOW)
    request = replace(_request(), budget=AskBudget(max_seconds=0, max_tokens=16))
    with pytest.raises(BudgetExhaustedError) as caught:
        asyncio.run(agent.ask(request))
    assert caught.value.calls == 0
    assert post.sent == []


def test_expired_deadline_does_not_charge_a_phantom_physical_call() -> None:
    from datetime import timedelta

    post = ScriptedPost()
    cap = CallCap(2)
    request = replace(_request(), deadline=NOW - timedelta(seconds=1))
    with pytest.raises(PermanentInferenceError, match="deadline already passed") as caught:
        asyncio.run(CappedAgent(_agent(post), cap).ask(request))
    assert caught.value.calls == 0
    assert cap.render()["sent"] == 0
    assert post.sent == []


def test_expired_shape_reask_counts_only_the_first_sent_post() -> None:
    from datetime import timedelta

    current = [NOW]
    sent: list[dict[str, Any]] = []

    def post(
        _url: str, _headers: dict[str, str], body: dict[str, Any], _timeout: float
    ) -> dict[str, Any]:
        sent.append(body)
        current[0] = NOW + timedelta(seconds=2)
        return _reply('{"ok": "wrong"}')

    client = LLMClient(base_url="https://example.invalid/v1", model="fake", post=post)
    cap = CallCap(3)
    agent = CappedAgent(OpenAIAgent(client, clock=lambda: current[0]), cap)
    request = replace(_request(json_shape=True), deadline=NOW + timedelta(seconds=1))
    with pytest.raises(PermanentInferenceError, match="deadline already passed") as caught:
        asyncio.run(agent.ask(request))
    assert caught.value.calls == 1
    assert cap.render()["sent"] == 1
    assert len(sent) == 1
