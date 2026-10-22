"""Shared fixtures for the runtime tests: a fake PPMA backend, a manual clock, a demo manifest.

No network and no real time: ``httpx.MockTransport`` stands in for PPMA, ``ManualClock`` for the
wall clock, and ``tmp_path`` for the sqlite store. The manifest is deliberately generic (app
``demo``) so the runtime tests name no real app.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime, ManualClock

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import (
    AppManifest,
    EventTypeDecl,
    ManifestReceipt,
    ResourceDecl,
    ToolDecl,
    ToolEffect,
)

BASE_URL = "https://ppma.test"
TOKEN = "dev-demo"
SPACE = "space"

_THING_HAPPENED = {
    "type": "object",
    "properties": {
        "name": {"type": "string", "minLength": 1},
        "kcal": {"type": "number", "minimum": 0},
    },
    "required": ["name", "kcal"],
    "additionalProperties": False,
}

DEMO_MANIFEST = AppManifest(
    app="demo",
    version="0.1.0",
    display_name="Demo",
    emits=(
        EventTypeDecl(
            type="demo.thing_happened",
            description="A thing happened.",
            payload_schema=_THING_HAPPENED,
        ),
    ),
    tools=(
        ToolDecl(
            name="demo.do_thing",
            description="A reversible create that auto-executes at confidence 0.7.",
            effect=ToolEffect.CREATE,
            reversible=True,
            default_threshold=0.7,
            input_schema={"type": "object"},
        ),
        ToolDecl(
            name="demo.sync_thing",
            description="An external effect that auto-executes at confidence 0.5.",
            effect=ToolEffect.EXTERNAL,
            reversible=False,
            default_threshold=0.5,
            input_schema={"type": "object"},
        ),
        ToolDecl(
            name="demo.ask_thing",
            description="A tool that always asks (requires_confirmation).",
            effect=ToolEffect.CREATE,
            reversible=True,
            requires_confirmation=True,
            default_threshold=0.9,
            input_schema={"type": "object"},
        ),
        ToolDecl(
            name="demo.query_thing",
            description="A query tool (effect none), always auto-executed.",
            effect=ToolEffect.NONE,
            reversible=True,
            default_threshold=0.0,
            input_schema={"type": "object"},
        ),
        ToolDecl(
            name="demo.mail_thing",
            description="A send in the user's name with no requires_confirmation (#1033).",
            effect=ToolEffect.SEND,
            reversible=False,
            default_threshold=0.0,
            input_schema={"type": "object"},
        ),
        ToolDecl(
            name="demo.send_thing",
            description="An external send that always asks and requires a non-empty recipient.",
            effect=ToolEffect.EXTERNAL,
            reversible=False,
            requires_confirmation=True,
            default_threshold=0.9,
            input_schema={
                "type": "object",
                "properties": {"to": {"type": "string", "minLength": 1}},
                "required": ["to"],
                "additionalProperties": False,
            },
        ),
    ),
    resources=(
        ResourceDecl(
            uri_template="demo://blob/{id}",
            name="Blob",
            description="A generic blob.",
            mime_type="text/plain",
        ),
    ),
)


class Backend:
    """A canned PPMA: records requests and returns contract-shaped responses.

    ``accepted`` holds only the messages a 202 accepted, so a failed (503) POST never counts.
    """

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.accepted: list[dict[str, Any]] = []
        self.fail_messages = False
        self.manifest_down = 0
        self.stream_body: bytes = b""

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if path.endswith("/manifest"):
            if self.manifest_down > 0:
                self.manifest_down -= 1
                raise httpx.ConnectError("PPMA is not up yet", request=request)
            receipt = ManifestReceipt(app="demo", version="0.1.0", registered_at=datetime.now(UTC))
            return httpx.Response(200, json=receipt.model_dump(mode="json"))
        if path.endswith("/messages"):
            if self.fail_messages:
                return httpx.Response(503, json={"error": "unavailable", "detail": "", "ids": []})
            self.accepted.extend(json.loads(request.content)["messages"])
            return httpx.Response(202, json={"accepted": [], "duplicates": []})
        if path.endswith("/stream"):
            return httpx.Response(
                200, headers={"content-type": "text/event-stream"}, content=self.stream_body
            )
        return httpx.Response(404, json={"error": "not_found", "detail": "", "ids": []})

    def outcome_posts(self) -> list[dict[str, Any]]:
        """Every accepted ``command.outcome`` envelope, in delivery order."""
        return [m for m in self.accepted if m["type"] == "command.outcome"]

    def event_posts(self) -> list[dict[str, Any]]:
        """Every accepted non-outcome (app) event, in delivery order."""
        return [m for m in self.accepted if m["type"] != "command.outcome"]


def _make_client(backend: Backend) -> ContractClient:
    return ContractClient(
        BASE_URL, TOKEN, space=SPACE, app="demo", transport=httpx.MockTransport(backend.handler)
    )


def _sse(*messages: Message, ids: list[str] | None = None) -> bytes:
    frames = []
    for index, message in enumerate(messages):
        event_id = ids[index] if ids is not None else str(index + 1)
        frames.append(f"id: {event_id}\nevent: command\ndata: {message.model_dump_json()}\n\n")
    return "".join(frames).encode()


@pytest.fixture
def backend() -> Backend:
    return Backend()


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(datetime(2026, 10, 13, 12, 0, 0, tzinfo=UTC))


@pytest.fixture
def command(clock: ManualClock) -> Callable[..., Message]:
    def factory(
        type_: str,
        *,
        args: dict[str, Any] | None = None,
        confidence: float = 0.9,
        expires_in: float = 300.0,
        command_id: str | None = None,
    ) -> Message:
        now = clock.now()
        return Message(
            id=command_id or new_ulid(now),
            kind=Kind.COMMAND,
            type=type_,
            space=SPACE,
            source=Source(app="ppma", app_version="0.1.0"),
            target="demo",
            occurred_at=now,
            expires_at=now + timedelta(seconds=expires_in),
            confidence=confidence,
            rationale="test",
            decision_id=new_ulid(now),
            payload=args or {},
        )

    return factory


@pytest.fixture
def sse() -> Callable[..., bytes]:
    return _sse


@pytest.fixture
async def runtime(
    tmp_path: Path, backend: Backend, clock: ManualClock
) -> AsyncIterator[AppRuntime]:
    client = _make_client(backend)
    app = AppRuntime(DEMO_MANIFEST, client, tmp_path / "runtime.db", clock=clock)
    try:
        yield app
    finally:
        app.close()
        await client.aclose()


@pytest.fixture
async def runtime_factory(
    backend: Backend, clock: ManualClock
) -> AsyncIterator[Callable[..., AppRuntime]]:
    """Build runtimes over an explicit store path (for restart tests); clean them all up."""
    apps: list[AppRuntime] = []
    clients: list[ContractClient] = []

    def build(store_path: Path, *, can_ask: bool = True) -> AppRuntime:
        client = _make_client(backend)
        app = AppRuntime(DEMO_MANIFEST, client, store_path, clock=clock, can_ask=can_ask)
        apps.append(app)
        clients.append(client)
        return app

    try:
        yield build
    finally:
        for app in apps:
            app.close()
        for client in clients:
            await client.aclose()
