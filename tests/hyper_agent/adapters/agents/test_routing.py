"""Tests for ``RoutingAgent`` in ``ppma.hyper_agent.adapters.agents.routing``."""

import asyncio
from datetime import UTC, datetime

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.routing import RoutingAgent
from ppma.hyper_agent.ports import AskAnswer, AskRequest, ModelProvenance, TextShape, Usage

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)


class _Named:
    def __init__(self, name: str) -> None:
        self._name = name

    @property
    def name(self) -> str:
        return self._name

    async def ask(self, request: AskRequest) -> AskAnswer:
        return AskAnswer(
            text=self._name,
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(adapter=self._name, model=None, at=FIXED_TIME),
            usage=Usage(),
        )


def _request(task: str) -> AskRequest:
    return AskRequest(task=task, instructions="i", question="q", shape=TextShape())


def test_exact_then_longest_prefix_then_default() -> None:
    gate, ingest, command, default = _Named("gate"), _Named("ingest"), _Named("cmd"), _Named("d")
    router = RoutingAgent(
        {"ingest.gate": gate, "ingest.": ingest, "command": command}, default=default
    )
    assert router.agent_for("ingest.gate") is gate
    assert router.agent_for("ingest.extract") is ingest
    assert router.agent_for("ingest.batch_extract") is ingest
    assert router.agent_for("command.decide") is command
    assert router.agent_for("commander.x") is default
    assert router.agent_for("mission.run") is default
    assert router.agent_for("ingest") is default


def test_ask_delegates_and_keeps_the_chosen_agents_provenance() -> None:
    router = RoutingAgent({"ingest.": _Named("ingest")}, default=_Named("d"))
    answer = asyncio.run(router.ask(_request("ingest.gate")))
    assert answer.text == "ingest"
    assert answer.provenance.adapter == "ingest"
    assert asyncio.run(router.ask(_request("other"))).provenance.adapter == "d"


def test_name_is_routing_and_fake_agents_work_as_targets() -> None:
    fake = FakeAgent({"converse.reply": "hi"})
    router = RoutingAgent({}, default=fake)
    assert router.name == "routing"
    assert asyncio.run(router.ask(_request("converse.reply"))).text == "hi"
    assert len(fake.requests) == 1
