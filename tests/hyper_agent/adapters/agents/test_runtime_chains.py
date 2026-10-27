"""Route chains: a task's engines tried in order, configured not coded (#156)."""

from __future__ import annotations

import pytest

from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent
from ppma.hyper_agent.ports.ask import AskRequest, Attachment, TextShape
from ppma.hyper_agent.ports.errors import BudgetExhaustedError, EngineUnavailableError
from ppma.hyper_agent.ports.settings import Purpose
from tests.hyper_agent.adapters.agents.test_runtime_observer import StubAgent


def _request(task: str = "ingest.extract", *attachments: Attachment) -> AskRequest:
    return AskRequest(
        task=task,
        instructions="test",
        question="test",
        shape=TextShape(),
        attachments=attachments,
    )


def _runtime() -> tuple[RuntimeAgent, StubAgent, StubAgent]:
    """A runtime with both slots configured and nothing routed yet."""
    runtime = RuntimeAgent()
    main, system1 = StubAgent("main"), StubAgent("system1")
    runtime.replace("main", main)
    runtime.replace("system1", system1)
    return runtime, main, system1


@pytest.mark.anyio
async def test_a_chain_asks_its_purposes_in_order() -> None:
    runtime, main, system1 = _runtime()
    runtime.set_purpose("extract", "main", None, None)
    runtime.set_purpose("chat", "system1", None, None)
    runtime.set_chains({"ingest.extract": ("extract", "chat")})
    answer = await runtime.ask(_request("ingest.extract"))
    assert answer.provenance.adapter == "main"
    assert (main.calls, system1.calls) == (1, 0), "the second engine was tried needlessly"


def test_a_purpose_has_a_route_only_when_the_owner_pinned_it() -> None:
    runtime, _, _ = _runtime()
    assert runtime.has_purpose("chat") is False, "an unpinned purpose has no route"
    runtime.set_purpose("chat", "system1", None, None)
    assert runtime.has_purpose("chat") is True
    runtime.set_purpose("chat", None, None, None)
    assert runtime.has_purpose("chat") is False, "an unpinned route is gone again"


@pytest.mark.anyio
async def test_a_chain_falls_through_a_purpose_with_no_configured_model() -> None:
    runtime = _runtime()[0]
    runtime.set_purpose("chat", "system1", None, None)
    runtime.set_chains({"ingest.extract": ("extract", "chat")})
    answer = await runtime.ask(_request("ingest.extract"))
    assert answer.provenance.adapter == "system1", "an unconfigured entry is skipped, not fatal"


@pytest.mark.anyio
async def test_a_chain_falls_through_an_unavailable_engine() -> None:
    runtime = _runtime()[0]
    runtime.replace("main", StubAgent("main", EngineUnavailableError("offline")))
    runtime.set_purpose("extract", "main", None, None)
    runtime.set_purpose("chat", "system1", None, None)
    runtime.set_chains({"ingest.extract": ("extract", "chat")})
    answer = await runtime.ask(_request("ingest.extract"))
    assert answer.provenance.adapter == "system1"
    assert answer.calls == 2, "the unavailable engine's call is still part of the ask"


@pytest.mark.anyio
async def test_a_chain_does_not_route_around_a_request_failure() -> None:
    runtime, _, system1 = _runtime()
    runtime.replace("main", StubAgent("main", BudgetExhaustedError("budget")))
    runtime.set_purpose("extract", "main", None, None)
    runtime.set_purpose("chat", "system1", None, None)
    runtime.set_chains({"ingest.extract": ("extract", "chat")})
    with pytest.raises(BudgetExhaustedError):
        await runtime.ask(_request("ingest.extract"))
    assert system1.calls == 0, "a spent budget is not another engine's to spend"


@pytest.mark.anyio
async def test_a_chain_key_may_name_a_media_class() -> None:
    runtime = _runtime()[0]
    runtime.set_purpose("vision", "system1", None, None)
    runtime.set_purpose("extract", "main", None, None)
    runtime.set_chains({"ingest.extract@image": ("vision", "extract")})
    image = Attachment("scan.png", "image/png", data=b"\x89PNG")
    assert (await runtime.ask(_request("ingest.extract", image))).provenance.adapter == "system1"
    assert (await runtime.ask(_request("ingest.extract"))).provenance.adapter == "main"


@pytest.mark.anyio
async def test_a_chain_wins_over_a_purpose_route() -> None:
    runtime, _, system1 = _runtime()
    runtime.set_purpose("extract", "system1", None, None)
    runtime.set_purpose("chat", "main", None, None)
    runtime.set_chains({"ingest.extract": ("chat",)})
    answer = await runtime.ask(_request("ingest.extract"))
    assert answer.provenance.adapter == "main", "the task's chain is more specific than a purpose"
    assert system1.calls == 0


@pytest.mark.anyio
async def test_a_task_without_a_chain_keeps_its_route() -> None:
    runtime = _runtime()[0]
    runtime.set_purpose("intake", "system1", None, None)
    runtime.set_chains({"ingest.extract": ("chat",)})
    assert (await runtime.ask(_request("ingest.gate"))).provenance.adapter == "system1"
    assert (await runtime.ask(_request("command.decide"))).provenance.adapter == "main"


@pytest.mark.parametrize(
    ("chains", "message"),
    [
        ({"ingest.extract": ()}, "at least one purpose"),
        ({"ingest.extract": ("nowhere",)}, "unknown model purpose"),
        ({"ingest.nonsense": ("chat",)}, "unknown ask task"),
    ],
)
def test_a_malformed_chain_is_refused(chains: dict[str, tuple[Purpose, ...]], message: str) -> None:
    runtime = RuntimeAgent()
    with pytest.raises(ValueError, match=message):
        runtime.set_chains(chains)
    assert runtime._chains == {}, "a refused table leaves the routes unchanged"
