"""Only repairable provider outages suspend configured engine work (#679)."""

import urllib.error
from datetime import UTC, datetime
from email.message import Message

import pytest

from ppma.hyper_agent.adapters.agents.call_policy import CallPolicyAgent
from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import (
    AnswerShapeError,
    AttachmentError,
    BudgetExhaustedError,
    EngineUnavailableError,
    NotClearedError,
    PermanentInferenceError,
    ProviderUnavailableError,
    TransientInferenceError,
    UnverifiableBudgetError,
)
from tests.hyper_agent.adapters.agents.test_runtime_observer import StubAgent, _request


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure", [TransientInferenceError("offline"), ProviderUnavailableError("quota")]
)
async def test_transport_or_provider_failure_suspends_work(failure: Exception) -> None:
    agent = RuntimeAgent()
    agent.replace("main", StubAgent("main", failure))
    with pytest.raises(EngineUnavailableError):
        await agent.ask(_request())


@pytest.mark.anyio
@pytest.mark.parametrize("status", [401, 402, 403])
async def test_authentication_and_quota_http_failures_suspend_work(status: int) -> None:
    failure = PermanentInferenceError("provider refused")
    failure.calls = 2
    failure.__cause__ = urllib.error.HTTPError(
        "https://example.test", status, "refused", Message(), None
    )
    agent = RuntimeAgent()
    agent.replace("main", StubAgent("main", failure))
    with pytest.raises(EngineUnavailableError) as caught:
        await agent.ask(_request())
    assert caught.value.calls == 2


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure",
    [AnswerShapeError("shape"), BudgetExhaustedError("budget"), NotClearedError("privacy")],
)
async def test_request_failures_do_not_become_outages(failure: Exception) -> None:
    agent = RuntimeAgent()
    agent.replace("main", StubAgent("main", failure))
    with pytest.raises(type(failure)) as caught:
        await agent.ask(_request())
    assert caught.value is failure


@pytest.mark.anyio
async def test_optional_system1_outage_falls_back_to_main() -> None:
    agent = RuntimeAgent()
    agent.replace("main", StubAgent("main"))
    agent.replace("system1", StubAgent("system1", TransientInferenceError("offline")))
    answer = await agent.ask(_request(system1=True))
    assert answer.provenance.adapter == "main"
    assert answer.calls == 2


@pytest.mark.anyio
async def test_missing_attachment_is_not_an_engine_outage() -> None:
    failure = AttachmentError("attachment 'a.png': the stored file is not available")
    agent = RuntimeAgent()
    agent.replace("main", StubAgent("main", failure))
    seen: list[tuple[str, bool]] = []
    agent.bind_status(lambda slot, ok, reason: seen.append((slot, ok)))
    with pytest.raises(AttachmentError) as caught:
        await agent.ask(_request())
    assert caught.value is failure
    assert seen == [], "#852: a missing attachment leaves the engine's health alone"


class _FlakyAgent:
    """Fails with each queued error, then answers like ``StubAgent``."""

    def __init__(self, *failures: Exception) -> None:
        self.name = "main"
        self._failures = list(failures)
        self._answer = StubAgent("main")
        self.calls = 0

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.calls += 1
        if self._failures:
            raise self._failures.pop(0)
        return await self._answer.ask(request)


def _retrying(runtime: RuntimeAgent) -> list[float]:
    waits: list[float] = []

    async def sleep(delay: float) -> None:
        waits.append(delay)

    runtime.wrap_calls(
        lambda inner: CallPolicyAgent(inner, clock=lambda: datetime.now(UTC), sleep=sleep)
    )
    return waits


@pytest.mark.anyio
async def test_one_rate_limit_is_retried_and_leaves_the_engine_working() -> None:
    """#852: a 429 is retried by the call policy before it can count as an outage."""
    runtime = RuntimeAgent()
    flaky = _FlakyAgent(TransientInferenceError("HTTP 429"))
    runtime.replace("main", flaky)
    seen: list[tuple[str, bool]] = []
    runtime.bind_status(lambda slot, ok, reason: seen.append((slot, ok)))
    waits = _retrying(runtime)
    answer = await runtime.ask(_request())
    assert answer.text == "OK"
    assert answer.calls == 2
    assert flaky.calls == 2
    assert waits == [2.0]
    assert seen == [("main", True)]


@pytest.mark.anyio
async def test_a_persistent_transport_failure_suspends_work_after_retries() -> None:
    runtime = RuntimeAgent()
    flaky = _FlakyAgent(*(TransientInferenceError("connection refused") for _ in range(5)))
    runtime.replace("main", flaky)
    seen: list[tuple[str, bool]] = []
    runtime.bind_status(lambda slot, ok, reason: seen.append((slot, ok)))
    waits = _retrying(runtime)
    with pytest.raises(EngineUnavailableError) as caught:
        await runtime.ask(_request())
    assert flaky.calls == 5
    assert caught.value.calls == 5
    assert waits == [2.0, 4.0, 8.0, 16.0]
    assert seen == [("main", False)]


@pytest.mark.anyio
async def test_a_refused_key_suspends_work_without_retrying() -> None:
    failure = PermanentInferenceError("provider refused")
    failure.__cause__ = urllib.error.HTTPError(
        "https://example.test", 401, "refused", Message(), None
    )
    runtime = RuntimeAgent()
    flaky = _FlakyAgent(failure)
    runtime.replace("main", flaky)
    waits = _retrying(runtime)
    with pytest.raises(EngineUnavailableError):
        await runtime.ask(_request())
    assert flaky.calls == 1
    assert waits == []


@pytest.mark.anyio
@pytest.mark.parametrize(
    "failure",
    [AnswerShapeError("shape"), BudgetExhaustedError("--max-calls reached"), NotClearedError("x")],
)
async def test_request_failures_leave_the_engine_health_alone(failure: Exception) -> None:
    """#852: a malformed answer, a reached call cap or a privacy refusal is not an outage."""
    runtime = RuntimeAgent()
    runtime.replace("main", StubAgent("main", failure))
    seen: list[tuple[str, bool]] = []
    runtime.bind_status(lambda slot, ok, reason: seen.append((slot, ok)))
    with pytest.raises(type(failure)):
        await runtime.ask(_request())
    assert seen == []


@pytest.mark.anyio
async def test_a_rejected_model_still_marks_the_slot_failing() -> None:
    """A permanent engine failure (e.g. HTTP 404 for a retired model) is not a request fault."""
    failure = PermanentInferenceError("model not found")
    failure.__cause__ = urllib.error.HTTPError(
        "https://example.test", 404, "not found", Message(), None
    )
    runtime = RuntimeAgent()
    runtime.replace("main", StubAgent("main", failure))
    seen: list[tuple[str, bool]] = []
    runtime.bind_status(lambda slot, ok, reason: seen.append((slot, ok)))
    with pytest.raises(PermanentInferenceError) as caught:
        await runtime.ask(_request())
    assert caught.value is failure
    assert seen == [("main", False)]


@pytest.mark.anyio
async def test_a_missing_cli_executable_marks_the_slot_failing() -> None:
    """#852 F7: a FileNotFoundError from the engine itself is not a request fault."""
    failure = PermanentInferenceError("claude: executable not found")
    failure.__cause__ = FileNotFoundError("claude")
    runtime = RuntimeAgent()
    runtime.replace("main", StubAgent("main", failure))
    seen: list[tuple[str, bool]] = []
    runtime.bind_status(lambda slot, ok, reason: seen.append((slot, ok)))
    with pytest.raises(PermanentInferenceError):
        await runtime.ask(_request())
    assert seen == [("main", False)]


@pytest.mark.anyio
async def test_unverifiable_money_cap_is_request_fault_not_engine_outage() -> None:
    """#157 B3: zero-egress hard-cap refusal must not poison a healthy engine slot."""
    runtime = RuntimeAgent()
    failure = UnverifiableBudgetError("hard monetary ceiling cannot be verified; nothing sent")
    runtime.replace("main", StubAgent("main", failure))
    seen: list[tuple[str, bool]] = []
    runtime.bind_status(lambda slot, ok, reason: seen.append((slot, ok)))
    with pytest.raises(UnverifiableBudgetError) as caught:
        await runtime.ask(_request())
    assert caught.value is failure
    assert caught.value.calls == 0
    assert seen == []
