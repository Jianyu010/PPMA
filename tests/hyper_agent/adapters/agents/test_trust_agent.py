"""``ClearedAgent``: a request the engine is not cleared for is refused unsent (ADR-0033).

§20 S03 is the fail-closed half of that check: an outer "general" stamp cannot declassify context,
an attachment or a history message that carries (or omits) its own labels, and unknown content
counts as every sensitive label rather than as the outer request's word for it.
"""

import asyncio
from dataclasses import replace
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports import (
    AskRequest,
    Attachment,
    ContextBlock,
    EngineTrust,
    HistoryMessage,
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


@pytest.mark.parametrize(
    "extra",
    [
        {"context": (ContextBlock("EVENT", "SECRET", sensitivity=frozenset({"health"})),)},
        {"context": (ContextBlock("UNSTAMPED", "SECRET"),)},
        {"attachments": (Attachment("unstamped.pdf", "application/pdf", data=b"secret"),)},
        {
            "attachments": (
                Attachment(
                    "remote-report.pdf",
                    "application/pdf",
                    uri="file:///private/health-report.pdf",
                    sensitivity=frozenset({"health"}),
                ),
            )
        },
    ],
)
def test_explicit_general_stamp_cannot_override_nested_sensitive_labels(
    extra: dict[str, Any],
) -> None:
    """S03: the Core's underspecified union must never declassify nested material."""
    engine = FakeAgent({"ingest.extract": "ok"})
    agent = ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD))
    request = replace(_request(frozenset({"general"})), **extra)
    with pytest.raises(NotClearedError):
        asyncio.run(agent.ask(request))
    assert engine.requests == []


def test_unstamped_nested_content_fails_closed_without_request_stamp() -> None:
    """S03: unknown nested content is the full sensitive union, not "general" by default."""
    engine = FakeAgent({"ingest.extract": "ok"})
    agent = ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD))
    request = replace(
        _request(None),
        context=(ContextBlock("UNKNOWN", "SECRET"),),
    )
    with pytest.raises(NotClearedError) as raised:
        asyncio.run(agent.ask(request))
    assert raised.value.missing == frozenset({"health", "financial", "personal"})
    assert engine.requests == []


def test_request_general_stamp_does_not_clear_unstamped_nested_content() -> None:
    """S03: a block that does not say what it holds is not made general by the request's stamp."""
    engine = FakeAgent({"ingest.extract": "ok"})
    agent = ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD))
    request = replace(
        _request(frozenset({"general"})),
        context=(ContextBlock("SUMMARY", "public"),),
    )
    with pytest.raises(NotClearedError):
        asyncio.run(agent.ask(request))
    assert engine.requests == []


def test_sensitive_uri_attachment_not_forwarded_to_cloud() -> None:
    engine = FakeAgent({"ingest.extract": "ok"})
    agent = ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD))
    request = replace(
        _request(frozenset({"general"})),
        attachments=(
            Attachment(
                "bank.csv",
                "text/csv",
                uri="https://private.example/bank.csv",
                sensitivity=frozenset({"financial"}),
            ),
        ),
    )
    with pytest.raises(NotClearedError) as raised:
        asyncio.run(agent.ask(request))
    assert raised.value.missing == frozenset({"financial"})
    assert SECRET not in str(raised.value)
    assert engine.requests == []


def test_a_history_message_the_engine_is_not_cleared_for_is_refused_unsent() -> None:
    """#913: the history's labels count like the context's."""
    engine = FakeAgent({"ingest.extract": "ok"})
    agent = ClearedAgent(engine, EngineTrust.of(TrustLevel.APPROVED_CLOUD))
    message = HistoryMessage("user", SECRET, sensitivity=frozenset({"health"}))
    request = replace(_request(frozenset({"personal"})), history=(message,))
    with pytest.raises(NotClearedError) as raised:
        asyncio.run(agent.ask(request))
    assert raised.value.missing == frozenset({"health"})
    assert engine.requests == []
    cleared = replace(message, sensitivity=frozenset({"personal"}))
    assert asyncio.run(agent.ask(replace(request, history=(cleared,)))).text == "ok"


def test_an_unstamped_history_message_counts_as_every_sensitive_label() -> None:
    """S03: an unstamped history message counts as every sensitive label, like context does."""
    engine = FakeAgent({"ingest.extract": "ok"})
    agent = ClearedAgent(engine, EngineTrust.of(TrustLevel.APPROVED_CLOUD))
    request = replace(_request(frozenset({"general"})), history=(HistoryMessage("user", "x"),))
    with pytest.raises(NotClearedError) as raised:
        asyncio.run(agent.ask(request))
    assert raised.value.missing == frozenset({"health", "financial"})
