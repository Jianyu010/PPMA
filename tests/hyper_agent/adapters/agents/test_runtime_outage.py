"""Only repairable provider outages suspend configured engine work (#679)."""

import urllib.error
from email.message import Message

import pytest

from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent
from ppma.hyper_agent.ports.errors import (
    AnswerShapeError,
    BudgetExhaustedError,
    EngineUnavailableError,
    NotClearedError,
    PermanentInferenceError,
    ProviderUnavailableError,
    TransientInferenceError,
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
    failure = PermanentInferenceError("attachment missing")
    failure.__cause__ = FileNotFoundError("attachment")
    agent = RuntimeAgent()
    agent.replace("main", StubAgent("main", failure))
    with pytest.raises(PermanentInferenceError) as caught:
        await agent.ask(_request())
    assert caught.value is failure
