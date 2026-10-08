"""Backend-emission obligations (docs/contract.md §4, §7): `user.correction` propagation is a
MUST; issuing an explainable command for an arbitrary `user.request` is behavioural."""

import httpx
import pytest

from ppma_conformance.builders import conformance_manifest, make_event
from ppma_conformance.client import ConformanceClient
from ppma_conformance.suite._helpers import stream_messages
from ppma_contracts.envelope import Kind, Message
from ppma_contracts.explain import Explanation
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.memory import MemoryView, StatementOrigin
from ppma_contracts.standard import (
    PPMA_MEMORY_UPDATED,
    USER_CORRECTION,
    USER_REQUEST,
    MemoryUpdatedPayload,
)


def test_user_correction_updates_memory(client: ConformanceClient, space: str) -> None:
    correction = make_event(
        space, USER_CORRECTION, payload={"text": "I prefer mornings for deep work"}
    )
    response = client.post_messages(space, MessageBatch(messages=[correction]))
    assert response.status_code == 202

    updated: Message | None = None
    try:
        with stream_messages(client, space, app="conformance") as events:
            for _sse, message in events:
                if message.type == PPMA_MEMORY_UPDATED:
                    updated = message
                    break
    except httpx.TimeoutException:
        pass
    if updated is None:
        pytest.fail(
            "ppma.memory_updated not delivered within timeout; contract §4 requires PPMA to "
            "accept and propagate a user correction"
        )

    view_name = MemoryUpdatedPayload.model_validate(updated.payload).view
    view_response = client.get_memory_view(space, view_name)
    assert view_response.status_code == 200
    view = MemoryView.model_validate_json(view_response.text)
    assert any(statement.origin is StatementOrigin.USER for statement in view.statements)


def test_commands_are_complete_and_explainable(client: ConformanceClient, space: str) -> None:
    manifest = conformance_manifest()
    registered = client.put_manifest(manifest.app, manifest)
    assert registered.status_code == 200

    request = make_event(space, USER_REQUEST, payload={"text": "please do something"})
    response = client.post_messages(space, MessageBatch(messages=[request]))
    assert response.status_code == 202

    commands: list[Message] = []
    try:
        with stream_messages(client, space, app="conformance") as events:
            for _sse, message in events:
                if message.kind is Kind.COMMAND:
                    commands.append(message)
                    break
    except httpx.TimeoutException:
        pass
    if not commands:
        pytest.skip("backend issued no command for the request within timeout")

    for command in commands:
        assert command.target is not None
        assert command.confidence is not None
        assert 0.0 <= command.confidence <= 1.0
        assert command.rationale is not None
        assert command.rationale != ""
        assert command.decision_id is not None
        explanation = client.explain_decision(space, command.decision_id)
        assert explanation.status_code == 200
        Explanation.model_validate_json(explanation.text)
