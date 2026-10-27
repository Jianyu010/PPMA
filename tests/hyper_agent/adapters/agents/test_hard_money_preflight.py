"""Issue #157 B3: unverified monetary hard caps must cause zero physical egress.

These are offline transport/subprocess negative tests: they assert that no provider whose
dollar ceiling is unproven is called for a capped ask. A cap that *is* held — one whose ask
carries B2's admission — is no longer refused, which the closing tests pin down.
"""

import asyncio
import email.message
import urllib.error
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, Literal, cast

import pytest

from ppma.hyper_agent.adapters.agents._hard_money import refuse_unverified_hard_cost
from ppma.hyper_agent.adapters.agents._subprocess import CompletedRun, Invocation
from ppma.hyper_agent.adapters.agents.call_policy import CallPolicy, CallPolicyAgent
from ppma.hyper_agent.adapters.agents.claude_code import ClaudeCodeAgent
from ppma.hyper_agent.adapters.agents.cli_agents import CliAgent
from ppma.hyper_agent.adapters.agents.llm_client import Completion, LLMClient
from ppma.hyper_agent.adapters.agents.openai_compat import OpenAIAgent
from ppma.hyper_agent.ports import (
    Agent,
    AskBudget,
    AskRequest,
    TextShape,
    UnverifiableBudgetError,
    Usage,
    is_transient,
)
from ppma.hyper_agent.ports.money import MoneyTerms


def _request(*, cap: float | None = 0.01) -> AskRequest:
    return AskRequest(
        task="mission.run",
        instructions="Never put the contents in an exception",
        question="Expensive prompt",
        shape=TextShape(),
        budget=AskBudget(max_seconds=30, max_tokens=64, max_cost_usd=cap),
    )


def _clock() -> datetime:
    return datetime(2026, 10, 21, 0, 0, tzinfo=UTC)


def _unexpected_post(
    _url: str, _headers: dict[str, str], _body: dict[str, Any], _timeout: float
) -> dict[str, Any]:
    raise AssertionError("physical HTTP POST must never be attempted")


async def _unexpected_cli(_invocation: Invocation) -> CompletedRun:
    raise AssertionError("CLI subprocess must never be started")


def _unexpected_sandbox(*args: object, **kwargs: object) -> tuple[str, ...]:
    raise AssertionError("CLI sandbox setup must not begin for an unverified hard money cap")


@pytest.mark.parametrize("cap", [0.0, 0.01, -1.0, float("inf"), float("nan")])
def test_openai_agent_refuses_every_unverified_dollar_limit_with_zero_posts(cap: float) -> None:
    calls: list[dict[str, Any]] = []

    def post(
        _url: str, _headers: dict[str, str], body: dict[str, Any], _timeout: float
    ) -> dict[str, Any]:
        calls.append(body)
        raise urllib.error.HTTPError(
            "https://untrusted.example",
            400,
            "unsupported max_tokens",
            email.message.Message(),
            None,
        )

    client = LLMClient(base_url="https://untrusted.example", model="unverified", post=post)
    agent = OpenAIAgent(client, clock=_clock)
    with pytest.raises(UnverifiableBudgetError, match="nothing was sent") as info:
        asyncio.run(agent.ask(_request(cap=cap)))
    assert info.value.calls == 0
    assert not is_transient(info.value)
    assert calls == [], "even an HTTP 400 fallback must not make a physical POST"
    assert client._budget_fields is True


def test_llm_client_direct_completion_cannot_bypass_the_egress_guard() -> None:
    client = LLMClient(
        base_url="https://untrusted.example", model="unverified", post=_unexpected_post
    )
    with pytest.raises(UnverifiableBudgetError) as info:
        asyncio.run(
            client.complete(
                "mission.run",
                [{"role": "user", "content": "hello"}],
                json_mode=True,
                max_tokens=4,
                max_cost_usd=1.0,
            )
        )
    assert info.value.calls == 0
    assert client._budget_fields is True


@pytest.mark.parametrize("kind", ["claude-code", "codex", "opencode"])
@pytest.mark.parametrize("cap", [0.0, 0.01])
def test_cli_hard_money_limit_never_enters_sandbox_or_starts_process(
    kind: Literal["claude-code", "codex", "opencode"], cap: float
) -> None:
    agent: Agent
    if kind == "claude-code":
        agent = ClaudeCodeAgent(
            clock=_clock, hidden=(), run=_unexpected_cli, sandbox=_unexpected_sandbox
        )
    else:
        agent = CliAgent(
            kind, clock=_clock, hidden=(), run=_unexpected_cli, sandbox=_unexpected_sandbox
        )
    with pytest.raises(UnverifiableBudgetError, match="nothing was sent") as info:
        asyncio.run(agent.ask(_request(cap=cap)))
    assert info.value.calls == 0
    assert not is_transient(info.value)


def test_call_policy_must_not_retry_unverified_money_preflight() -> None:
    client = LLMClient(
        base_url="https://untrusted.example", model="unverified", post=_unexpected_post
    )
    inner = OpenAIAgent(client, clock=_clock)
    agent = CallPolicyAgent(inner, clock=_clock, policy=CallPolicy(max_attempts=5, base_delay=0))
    with pytest.raises(UnverifiableBudgetError) as info:
        asyncio.run(agent.ask(replace(_request(), task="ingest.gate")))
    assert info.value.calls == 0


def test_a_money_carrying_capped_ask_is_sent() -> None:
    """#157 B2: the refusal lifts only for an attempt the ledger already holds."""
    calls: list[dict[str, Any]] = []

    def post(
        _url: str, _headers: dict[str, str], body: dict[str, Any], _timeout: float
    ) -> dict[str, Any]:
        calls.append(body)
        return {
            "model": "unverified",
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }

    client = LLMClient(base_url="https://unverified.example", model="unverified", post=post)
    request = replace(
        _request(cap=0.01),
        money=MoneyTerms(
            space="owner-space",
            dispatch_id="d-1",
            daily_ceiling_micro_usd=1_000_000,
            dispatch_ceiling_micro_usd=10_000,
            attempt_prefix="owner-space:d-1",
        ),
    )
    result = asyncio.run(OpenAIAgent(client, clock=_clock).ask(request))
    assert result.text == "ok"
    assert len(calls) == 1, "a cap the ledger holds no longer blocks the call"


def _admitted(request: AskRequest, *, bounded_attempt: bool = True) -> bool:
    """Whether the pre-egress guard lets ``request`` through to the provider."""
    try:
        refuse_unverified_hard_cost(request, bounded_attempt=bounded_attempt)
    except UnverifiableBudgetError:
        return False
    return True


def test_the_guard_lifts_only_the_admission_it_was_given() -> None:
    refused = replace(_request(cap=0.01))
    assert not _admitted(refused), "a cap nobody holds is still refused"
    assert _admitted(
        replace(
            refused,
            money=MoneyTerms(
                space="owner-space",
                dispatch_id="d-1",
                daily_ceiling_micro_usd=1_000_000,
                dispatch_ceiling_micro_usd=10_000,
                attempt_prefix="owner-space:d-1",
            ),
        )
    ), "B2's admission is what lifts the refusal, not the presence of a number"


def test_an_adapter_that_cannot_bound_one_attempt_keeps_refusing_a_cap() -> None:
    """#157 review F6: the admission is an upper bound only on an ask that spends one call.

    A CLI ask may issue an unbounded number of internal paid calls, so the held attempt
    ceiling says nothing about its bill and the cap must stay refused even with terms.
    """
    admitted = replace(
        _request(cap=0.01),
        money=MoneyTerms(
            space="owner-space",
            dispatch_id="d-1",
            daily_ceiling_micro_usd=1_000_000,
            dispatch_ceiling_micro_usd=10_000,
            attempt_prefix="owner-space:d-1",
        ),
    )
    assert not _admitted(admitted, bounded_attempt=False)


@pytest.mark.parametrize("kind", ["claude-code", "codex", "opencode"])
def test_a_cli_adapter_keeps_refusing_a_held_cap(
    kind: Literal["claude-code", "codex", "opencode"],
) -> None:
    """#157 review F6: terms do not make a CLI's internal calls bounded, so nothing is spawned."""
    if kind == "claude-code":
        agent: Agent = ClaudeCodeAgent(
            clock=_clock, hidden=(), run=_unexpected_cli, sandbox=_unexpected_sandbox
        )
    else:
        agent = CliAgent(
            kind, clock=_clock, hidden=(), run=_unexpected_cli, sandbox=_unexpected_sandbox
        )
    request = replace(
        _request(cap=0.01),
        money=MoneyTerms(
            space="owner-space",
            dispatch_id="d-1",
            daily_ceiling_micro_usd=1_000_000,
            dispatch_ceiling_micro_usd=10_000,
            attempt_prefix="owner-space:d-1",
        ),
    )
    with pytest.raises(UnverifiableBudgetError, match="nothing was sent") as info:
        asyncio.run(agent.ask(request))
    assert info.value.calls == 0


def test_openai_uncapped_request_remains_unchanged() -> None:
    calls: list[dict[str, Any]] = []

    def post(
        _url: str, _headers: dict[str, str], body: dict[str, Any], _timeout: float
    ) -> dict[str, Any]:
        calls.append(body)
        return {
            "model": "unverified",
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 1, "completion_tokens": 1},
        }

    client = LLMClient(base_url="https://untrusted.example", model="unverified", post=post)
    result = asyncio.run(OpenAIAgent(client, clock=_clock).ask(_request(cap=None)))
    assert result.text == "ok"
    assert len(calls) == 1


def test_uncapped_ask_preserves_legacy_injected_client_signature() -> None:
    """F1: no unused money-cap kwarg reaches a duck-typed legacy complete()."""

    class LegacyClient:
        def __init__(self) -> None:
            self.calls = 0

        async def complete(
            self,
            task: str,
            messages: list[dict[str, Any]],
            *,
            json_mode: bool,
            max_tokens: int | None = None,
            reasoning_effort: str | None = None,
            temperature: float = 0.0,
            timeout: float | None = None,
        ) -> Completion:
            self.calls += 1
            return Completion("ok", "legacy", None, Usage(input_tokens=1, output_tokens=1))

    client = LegacyClient()
    answer = asyncio.run(OpenAIAgent(cast(LLMClient, client), clock=_clock).ask(_request(cap=None)))
    assert answer.text == "ok"
    assert client.calls == 1
