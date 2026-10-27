"""Offline fixtures: a fake AnkiConnect, a durable SDK runtime and a connector (#1002)."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from ppma_bridge.client import ContractClient
from ppma_bridge.local import DEFAULT_SPACE
from ppma_bridge.sdk import AppRuntime

from ppma_anki import tools as anki_tools
from ppma_anki.client import AnkiConnect
from ppma_anki.connector import Connector
from ppma_anki.manifest import APP, VERSION, manifest
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

from .fake_anki import FakeAnki


def revlog_id(days_ago: float = 0.0) -> int:
    """A revlog id (epoch milliseconds) this long before now."""
    return int((datetime.now(UTC) - timedelta(days=days_ago)).timestamp() * 1000)


@dataclass
class Harness:
    """Everything a test needs to drive one connector instance."""

    runtime: AppRuntime
    connector: Connector
    fake: FakeAnki
    anki: AnkiConnect
    contract: ContractClient


@contextmanager
def harness(
    tmp_path: Path,
    decks: Sequence[str] = ("Default",),
    *,
    fake: FakeAnki | None = None,
    allow_writes: bool = False,
    poll_seconds: float = 0.01,
    window_days: int = 14,
    lapse_threshold: int = 2,
    max_reviews: int = 500,
) -> Iterator[Harness]:
    """Open one runtime and connector over ``tmp_path`` and close them afterwards."""
    fake = fake if fake is not None else FakeAnki()
    contract = ContractClient(
        "http://127.0.0.1:8765",
        "unpaired",
        space=DEFAULT_SPACE,
        app=APP,
        app_version=VERSION,
        trust_env=False,
    )
    runtime = AppRuntime(manifest(allow_writes=allow_writes), contract, tmp_path / "app.db")
    anki = AnkiConnect(transport=fake.transport())
    connector = Connector(
        runtime,
        anki,
        decks,
        poll_seconds=poll_seconds,
        window_days=window_days,
        lapse_threshold=lapse_threshold,
        max_reviews=max_reviews,
    )
    anki_tools.register(runtime, connector, allow_writes=allow_writes)
    try:
        yield Harness(runtime, connector, fake, anki, contract)
    finally:
        runtime.close()
        asyncio.run(anki.aclose())
        asyncio.run(contract.aclose())


def outbox(runtime: AppRuntime) -> list[dict[str, Any]]:
    """Return the queued messages as AnkiConnect-agnostic dictionaries."""
    with runtime.transaction() as conn:
        return [json.loads(row[0]) for row in conn.execute("SELECT payload FROM outbox")]


def command(type_: str, payload: dict[str, Any], *, confidence: float | None = 0.9) -> Message:
    """Build one owner-initiated app command addressed to this connector."""
    now = datetime.now(UTC)
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=type_,
        space=DEFAULT_SPACE,
        source=Source(app="ppma", app_version="0"),
        target=APP,
        occurred_at=now,
        expires_at=now + timedelta(minutes=5),
        confidence=confidence,
        rationale="the owner approved this Anki action",
        decision_id=new_ulid(),
        payload=payload,
    )


def sync(connector: Connector) -> int:
    """Run one poll without making the test thread an event loop."""
    return asyncio.run(connector.sync_once())
