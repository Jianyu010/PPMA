"""``ClearedAgent``: a request the engine is not cleared for is refused unsent (ADR-0033)."""

import asyncio

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports import (
    AskRequest,
    EngineTrust,
    NotClearedError,
    PermanentInferenceError,
    TextShape,
    TrustLevel,
)

SECRET = "BP 150/95 SECRET-CONTENT"


def _request(labels: frozenset[str] | None) -> AskRequest:
    return AskRequest(
        task="ingest.extract",
        instructions="i",
        question=SECRET,
        shape=TextShape(),
        sensitivity=labels,
    )


def test_an_uncleared_label_is_refused_before_the_engine_sees_it() -> None:
    engine = FakeAgent({"ingest.extract": "ok"})
    agent = ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD))
    with pytest.raises(NotClearedError) as raised:
        asyncio.run(agent.ask(_request(frozenset({"health", "general"}))))
    assert isinstance(raised.value, PermanentInferenceError)
    assert str(raised.value) == (
        "task=ingest.extract: fake (cloud) is not cleared for health; nothing was sent"
    )
    assert SECRET not in str(raised.value)
    # #530: the home screen names what was refused, so the error says it as data too.
    assert raised.value.engine == "fake"
    assert raised.value.level == "cloud"
    assert raised.value.missing == frozenset({"health"})
    assert engine.requests == []


def test_general_and_cleared_labels_go_through_and_the_name_is_the_engines() -> None:
    engine = FakeAgent({"ingest.extract": "ok"})
    agent = ClearedAgent(engine, EngineTrust.of(TrustLevel.APPROVED_CLOUD))
    answer = asyncio.run(agent.ask(_request(frozenset({"general", "personal"}))))
    assert answer.text == "ok"
    assert agent.name == engine.name
    with pytest.raises(NotClearedError):
        asyncio.run(agent.ask(_request(None)))
