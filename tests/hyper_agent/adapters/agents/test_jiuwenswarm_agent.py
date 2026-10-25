"""``JiuwenSwarmAgent``: the ``ask`` port over one A2A gateway (#807).

Every test injects a fake async transport; no socket opens. What is fixed here is the shape the
gateway is spoken to with (one text part, a fresh context per physical attempt) and what the
owner is told when a send can no longer be proven unsent.
"""

import asyncio
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents.jiuwenswarm import MAX_ASK_BYTES, JiuwenSwarmAgent
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_http import A2AEgressError
from ppma.hyper_agent.ports import (
    AskBudget,
    AskRequest,
    Attachment,
    AttachmentError,
    OptionsShape,
    PermanentInferenceError,
    TextShape,
    UnverifiableBudgetError,
)

NOW = datetime(2026, 10, 23, 9, 0, 0, tzinfo=UTC)


def _request(**updates: Any) -> AskRequest:
    fields: dict[str, Any] = {
        "task": "hyper_agent.test",
        "instructions": "Answer in one sentence.",
        "question": "What is PPMA?",
        "shape": TextShape(),
        "budget": AskBudget(max_seconds=5),
        "sensitivity": frozenset({"general"}),
    }
    fields.update(updates)
    return AskRequest(**fields)


def _response(payload: Mapping[str, Any], text: str) -> dict[str, Any]:
    message = payload["params"]["message"]
    return {
        "jsonrpc": "2.0",
        "id": payload["id"],
        "result": {
            "task": {
                "id": f"task-{payload['id']}",
                "contextId": message["contextId"],
                "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [{"name": "response", "parts": [{"text": text}]}],
            }
        },
    }


class FakeTransport:
    def __init__(self, handler: Callable[[Mapping[str, Any]], object] | None = None) -> None:
        self.calls: list[Mapping[str, Any]] = []
        self._handler = handler

    async def __call__(self, payload: Mapping[str, Any]) -> object:
        self.calls.append(payload)
        if self._handler is None:
            return _response(payload, "final answer")
        return self._handler(payload)


def _agent(fake: FakeTransport, **updates: Any) -> JiuwenSwarmAgent:
    ids = count()
    fields: dict[str, Any] = {
        "clock": lambda: NOW,
        "new_id": lambda: f"request{next(ids)}",
        "model": "swarm-model",
    }
    fields.update(updates)
    return JiuwenSwarmAgent(fake, **fields)


def test_ask_sends_one_text_part_and_reads_only_the_final_answer() -> None:
    fake = FakeTransport()
    answer = asyncio.run(_agent(fake).ask(_request()))

    assert answer.text == "final answer"
    assert answer.json is None
    assert answer.provenance.adapter == "jiuwenswarm-a2a"
    assert answer.provenance.model == "swarm-model"
    assert answer.provenance.request_id == "request0"
    assert answer.usage.cost_known is False  # unknown remote usage is not a zero-cost claim
    assert len(fake.calls) == 1

    payload = fake.calls[0]
    assert payload["jsonrpc"] == "2.0"
    assert payload["method"] == "SendMessage"
    message = payload["params"]["message"]
    assert message["role"] == "ROLE_USER"
    assert message["messageId"] == "ppma-message-request0"
    assert message["contextId"] == "ppma-request0"
    assert len(message["parts"]) == 1
    assert "What is PPMA?" in message["parts"][0]["text"]
    assert set(message["parts"][0]) == {"text"}


def test_a_shape_reask_uses_a_fresh_request_and_context() -> None:
    ids = count()
    first = {"done": False}

    def handler(payload: Mapping[str, Any]) -> object:
        if not first["done"]:
            first["done"] = True
            return _response(payload, "maybe")  # not one of the listed options
        return _response(payload, "yes")

    fake = FakeTransport(handler)
    agent = JiuwenSwarmAgent(fake, clock=lambda: NOW, new_id=lambda: f"request{next(ids)}")
    answer = asyncio.run(agent.ask(_request(shape=OptionsShape(("yes", "no")))))

    assert answer.options == {"yes": 1.0, "no": 0.0}
    assert len(fake.calls) == 2
    first, second = (call["params"]["message"] for call in fake.calls)
    assert first["contextId"] != second["contextId"]
    assert "### CORRECTION" in second["parts"][0]["text"]


@pytest.mark.parametrize("expired_by", ["wall", "deadline"])
def test_shape_reask_never_sends_after_one_ask_budget_expires(expired_by: str) -> None:
    """One accepted but invalid answer must not buy a second wall/deadline allowance."""
    now = [NOW]
    tick = [0.0]
    ids = count()

    def handler(payload: Mapping[str, Any]) -> object:
        if expired_by == "wall":
            tick[0] = 6.0  # Exhaust the one-ask 5s budget after the first response.
        else:
            now[0] = NOW + timedelta(seconds=3)  # Past the 2s absolute deadline.
            tick[0] = 1.0
        return _response(payload, "maybe")  # Invalid OptionsShape -> re-ask.

    fake = FakeTransport(handler)
    agent = JiuwenSwarmAgent(
        fake,
        clock=lambda: now[0],
        monotonic=lambda: tick[0],
        new_id=lambda: f"request{next(ids)}",
    )
    deadline = NOW + timedelta(seconds=2 if expired_by == "deadline" else 20)
    with pytest.raises(PermanentInferenceError, match="deadline or wall budget") as raised:
        asyncio.run(agent.ask(_request(shape=OptionsShape(("yes", "no")), deadline=deadline)))
    assert raised.value.calls == 1  # First completed POST; repair was refused before egress.
    assert len(fake.calls) == 1
    assert next(ids) == 1  # No second request/context identity was allocated.


def test_shape_reask_is_allowed_when_ask_budget_remains() -> None:
    """Budget admission must not disable the legitimate one-re-ask shape contract."""
    now = [NOW]
    tick = [0.0]
    ids = count()

    def handler(payload: Mapping[str, Any]) -> object:
        if len(fake.calls) == 1:
            tick[0] = 1.0
            now[0] = NOW + timedelta(seconds=1)
            return _response(payload, "maybe")
        return _response(payload, "yes")

    fake = FakeTransport(handler)
    agent = JiuwenSwarmAgent(
        fake,
        clock=lambda: now[0],
        monotonic=lambda: tick[0],
        new_id=lambda: f"request{next(ids)}",
    )
    answer = asyncio.run(
        agent.ask(
            _request(shape=OptionsShape(("yes", "no")), deadline=NOW + timedelta(seconds=4))
        )
    )
    assert answer.calls == 2
    assert answer.options == {"yes": 1.0, "no": 0.0}
    assert len(fake.calls) == 2


def test_a_passed_deadline_reports_no_egress() -> None:
    fake = FakeTransport()
    with pytest.raises(PermanentInferenceError) as raised:
        asyncio.run(_agent(fake).ask(_request(deadline=NOW - timedelta(seconds=1))))
    assert raised.value.calls == 0
    assert fake.calls == []


def test_a_hard_cost_budget_is_refused_before_egress() -> None:
    fake = FakeTransport()
    with pytest.raises(UnverifiableBudgetError):
        asyncio.run(_agent(fake).ask(_request(budget=AskBudget(max_seconds=5, max_cost_usd=1.0))))
    assert fake.calls == []


def test_an_oversized_prompt_is_refused_before_egress() -> None:
    fake = FakeTransport()
    with pytest.raises(PermanentInferenceError, match="byte size") as raised:
        asyncio.run(_agent(fake).ask(_request(question="x" * (MAX_ASK_BYTES + 1))))
    assert raised.value.calls == 0
    assert fake.calls == []


@pytest.mark.parametrize(
    "attachment",
    [
        Attachment(name="photo.png", mime_type="image/png", data=b"\x89PNG"),
        Attachment(name="report.pdf", mime_type="application/pdf", data=b"%PDF-1.7"),
        Attachment(name="notes.txt", mime_type="text/plain", uri="resource://notes"),
    ],
)
def test_an_attachment_the_gateway_would_not_read_is_refused_before_egress(
    attachment: Attachment,
) -> None:
    """One text part only: a picture is not described away and a URI is not fetched (#807 F2)."""
    fake = FakeTransport()
    with pytest.raises(AttachmentError) as raised:
        asyncio.run(_agent(fake).ask(_request(attachments=(attachment,))))
    assert raised.value.calls == 0
    assert fake.calls == []


def test_an_inline_text_attachment_is_part_of_the_prompt() -> None:
    fake = FakeTransport()
    request = _request(
        attachments=(Attachment(name="notes.txt", mime_type="text/plain", data=b"hello"),)
    )
    answer = asyncio.run(_agent(fake).ask(request))
    assert answer.text == "final answer"
    assert "hello" in fake.calls[0]["params"]["message"]["parts"][0]["text"]


def test_a_pre_send_refusal_is_preserved_as_unsent() -> None:
    def refuse(payload: Mapping[str, Any]) -> object:
        raise A2AEgressError("A2A endpoint resolves to a non-public address", calls=0)

    with pytest.raises(A2AEgressError) as raised:
        asyncio.run(_agent(FakeTransport(refuse)).ask(_request()))
    assert raised.value.calls == 0


def test_a_transport_failure_after_send_is_ambiguous_and_never_retried() -> None:
    secret = "UPSTREAM_SECRET_AFTER_ACCEPT"

    def disconnect(payload: Mapping[str, Any]) -> object:
        raise OSError(secret)

    fake = FakeTransport(disconnect)
    with pytest.raises(PermanentInferenceError, match="ambiguous") as raised:
        asyncio.run(_agent(fake).ask(_request()))
    assert secret not in str(raised.value)
    assert len(fake.calls) == 1
