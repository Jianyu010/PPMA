"""Unit tests for the generic contract client, driven by ``httpx.MockTransport``.

No network: every test asserts the exact request the client would send and feeds back a canned
contract response, so the wire shapes are pinned without a running backend.
"""

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from ppma_bridge.client import ContractClient

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.explain import BASIS_EVENT, BasisItem, Explanation
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import AppManifest, ManifestReceipt
from ppma_contracts.standard import OutcomePath, OutcomeStatus

pytestmark = pytest.mark.anyio

AUTH = "Bearer dev-calendar"
BASE = "https://ppma.test"


def _event(app: str = "calendar", type_: str = "calendar.event_added") -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space="smoke",
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=datetime.now(UTC),
        payload={},
    )


def _command(app: str = "calendar", type_: str = "calendar.add_block") -> Message:
    now = datetime.now(UTC)
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=type_,
        space="smoke",
        source=Source(app="ppma", app_version="0.1.0"),
        target=app,
        occurred_at=now,
        expires_at=now + timedelta(minutes=5),
        confidence=0.9,
        rationale="pattern belief",
        decision_id=new_ulid(),
        payload={},
    )


def _client(handler: httpx.MockTransport) -> ContractClient:
    return ContractClient(
        BASE,
        "dev-calendar",
        space="smoke",
        app="calendar",
        transport=handler,
    )


async def test_register_manifest_posts_manifest() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        receipt = ManifestReceipt(app="calendar", version="0.1.0", registered_at=datetime.now(UTC))
        return httpx.Response(200, json=receipt.model_dump(mode="json"))

    async with _client(httpx.MockTransport(handler)) as client:
        manifest = AppManifest(app="calendar", version="0.1.0", display_name="Calendar")
        receipt = await client.register_manifest(manifest)

    assert receipt.app == "calendar"
    assert len(seen) == 1
    assert seen[0].method == "PUT"
    assert seen[0].url.path == "/v0/apps/calendar/manifest"
    assert seen[0].headers["authorization"] == AUTH


async def test_post_events_sends_a_batch() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202, json={"accepted": ["x"], "duplicates": []})

    event = _event()
    async with _client(httpx.MockTransport(handler)) as client:
        result = await client.post_events([event])

    assert result.accepted == ["x"]
    assert seen[0].method == "POST"
    assert seen[0].url.path == "/v0/spaces/smoke/messages"
    assert b"messages" in seen[0].content


async def test_report_outcome_sets_causation_id() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(202, json={"accepted": [], "duplicates": []})

    command = _command()
    async with _client(httpx.MockTransport(handler)) as client:
        await client.report_outcome(
            command, status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"ok": True}
        )

    body = seen[0].content.decode()
    assert command.id in body
    assert "command.outcome" in body
    assert "executed" in body


async def test_stream_commands_parses_sse() -> None:
    command = _command()
    body = (f": heartbeat\n\nid: 1\nevent: command\ndata: {command.model_dump_json()}\n\n").encode()

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/v0/spaces/smoke/stream"
        assert request.url.params["app"] == "calendar"
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    received: list[Message] = []
    async with _client(httpx.MockTransport(handler)) as client:
        async for message in client.stream_commands():
            received.append(message)

    assert [m.id for m in received] == [command.id]
    assert received[0].is_command


async def test_stream_frames_preserve_validated_message_contract() -> None:
    """Malformed payloads cannot change the public StreamFrame.message type."""
    first = _command()
    second = _command()
    body = (
        f"id: 1\\ndata: {first.model_dump_json()}\\n\\n"
        "id: 2\\ndata: {bad-json}\\n\\n"
        f"id: 3\\ndata: {second.model_dump_json()}\\n\\n"
    ).encode()

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=body)

    async with _client(httpx.MockTransport(handler)) as client:
        frames = [frame async for frame in client.stream_frames()]

    assert [frame.id for frame in frames] == ["1", "3"]
    assert [frame.message.id for frame in frames] == [first.id, second.id]


async def test_stream_commands_forwards_last_event_id() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=b"")

    async with _client(httpx.MockTransport(handler)) as client:
        async for _ in client.stream_commands(last_event_id="42"):
            pass

    assert seen[0].headers["last-event-id"] == "42"


async def test_explain_fetches_decision_basis() -> None:
    decision_id = new_ulid()
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        explanation = Explanation(
            decision_id=decision_id,
            rationale="a pattern belief",
            basis=[BasisItem(kind=BASIS_EVENT, ref="01J8Z0000000000000000000AA", note="6 weeks")],
        )
        return httpx.Response(200, json=explanation.model_dump(mode="json"))

    async with _client(httpx.MockTransport(handler)) as client:
        explanation = await client.explain(decision_id)

    assert explanation.decision_id == decision_id
    assert explanation.basis[0].kind == BASIS_EVENT
    assert seen[0].method == "GET"
    assert seen[0].url.path == f"/v0/spaces/smoke/decisions/{decision_id}/explain"
    assert seen[0].headers["authorization"] == AUTH


async def test_http_error_is_raised() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401, json={"error": "unauthorized", "detail": "nope", "ids": []})

    async with _client(httpx.MockTransport(handler)) as client:
        with pytest.raises(httpx.HTTPStatusError):
            await client.register_manifest(
                AppManifest(app="calendar", version="0.1.0", display_name="Calendar")
            )


async def test_stream_read_timeout_outlasts_heartbeats() -> None:
    """An idle stream must survive PPMA's 15 s heartbeat gap (the default timeout is 10 s)."""
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=b"")

    async with _client(httpx.MockTransport(handler)) as client:
        async for _ in client.stream_commands():
            pass

    read_timeout = seen[0].extensions["timeout"]["read"]
    assert read_timeout is not None
    assert read_timeout > 15.0
