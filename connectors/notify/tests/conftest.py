"""Offline fixtures for the notify connector: a fake PPMA, a manual clock and a ``FakeAsker``.

No network, no real time and no dialogs: ``httpx.MockTransport`` stands in for PPMA,
``ManualClock`` for the wall clock, and ``tmp_path`` for the store and the briefs directory.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime, ManualClock
from ppma_bridge.sdk.dialogs import NoAnswer, Why
from ppma_notify.app import NotifyApp
from ppma_notify.manifest import MANIFEST

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.manifest import ManifestReceipt

BASE_URL = "https://ppma.test"
TOKEN = "dev"
SPACE = "me"
START = datetime(2026, 10, 18, 12, 0, 0, tzinfo=UTC)

CommandFactory = Callable[..., Message]


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


class FakeAsker:
    """An in-memory :class:`~ppma_bridge.sdk.dialogs.Asker`: records calls, replays answers."""

    def __init__(self) -> None:
        self.notifications: list[tuple[str, str, str]] = []
        self.whys: list[Why | None] = []
        self.calls: list[tuple[str, str, list[str] | None, float]] = []
        self.queue: list[str | NoAnswer | None] = []
        self.on_ask: Callable[[], None] | None = None

    def _next(self) -> str | None:
        if self.on_ask is not None:
            self.on_ask()
        item = self.queue.pop(0) if self.queue else NoAnswer("nothing queued")
        if isinstance(item, NoAnswer):
            raise item
        return item

    async def notify(self, title: str, body: str, *, kind: str = "update", app: Any = None) -> None:
        self.notifications.append((title, body, kind))

    async def choose(
        self, heading: str, prompt: str, choices: Any, timeout_s: float, **kw: Any
    ) -> str | None:
        self.calls.append(("choose", heading, [c.label for c in choices], timeout_s))
        self.whys.append(kw.get("why"))
        return self._next()

    async def text(self, heading: str, prompt: str, timeout_s: float, **kw: Any) -> str | None:
        self.calls.append(("text", heading, None, timeout_s))
        self.whys.append(kw.get("why"))
        return self._next()

    async def pick(
        self, heading: str, prompt: str, choices: Any, timeout_s: float, **kw: Any
    ) -> str | None:
        self.calls.append(("pick", heading, [c.label for c in choices], timeout_s))
        self.whys.append(kw.get("why"))
        return self._next()


class Backend:
    """A canned PPMA: records the messages each successful ``POST /messages`` carried."""

    def __init__(self) -> None:
        self.accepted: list[dict[str, Any]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/manifest"):
            receipt = ManifestReceipt(
                app=MANIFEST.app, version=MANIFEST.version, registered_at=datetime.now(UTC)
            )
            return httpx.Response(200, json=receipt.model_dump(mode="json"))
        if request.url.path.endswith("/messages"):
            self.accepted.extend(json.loads(request.content)["messages"])
            return httpx.Response(202, json={"accepted": [], "duplicates": []})
        return httpx.Response(404, json={"error": "not_found", "detail": "", "ids": []})

    def outcome_posts(self) -> list[dict[str, Any]]:
        """Every accepted ``command.outcome`` envelope, in delivery order."""
        return [message for message in self.accepted if message["type"] == "command.outcome"]


@dataclass
class Harness:
    """Everything one notify-connector test drives."""

    runtime: AppRuntime
    app: NotifyApp
    asker: FakeAsker
    backend: Backend
    clock: ManualClock
    data_dir: Path


@pytest.fixture
def backend() -> Backend:
    return Backend()


@pytest.fixture
def clock() -> ManualClock:
    return ManualClock(START)


@pytest.fixture
def command(clock: ManualClock) -> CommandFactory:
    def factory(
        type_: str,
        *,
        args: dict[str, Any] | None = None,
        expires_in: float = 300.0,
        confidence: float = 1.0,
    ) -> Message:
        now = clock.now()
        return Message(
            id=new_ulid(now),
            kind=Kind.COMMAND,
            type=type_,
            space=SPACE,
            source=Source(app="ppma", app_version="0.1.0"),
            target=MANIFEST.app,
            occurred_at=now,
            expires_at=now + timedelta(seconds=expires_in),
            confidence=confidence,
            rationale="test",
            decision_id=new_ulid(now),
            payload=args or {},
        )

    return factory


@pytest.fixture
async def harness(tmp_path: Path, backend: Backend, clock: ManualClock) -> AsyncIterator[Harness]:
    client = ContractClient(
        BASE_URL,
        TOKEN,
        space=SPACE,
        app=MANIFEST.app,
        transport=httpx.MockTransport(backend.handler),
    )
    runtime = AppRuntime(MANIFEST, client, tmp_path / "app.db", clock=clock)
    asker = FakeAsker()
    app = NotifyApp(runtime, asker, tmp_path, clock)
    try:
        yield Harness(runtime, app, asker, backend, clock, tmp_path)
    finally:
        runtime.close()
        await client.aclose()
