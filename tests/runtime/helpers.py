"""Shared wiring for runtime tests: a fully-real Runtime on the fake agent plus stream helpers.

Each test builds a fresh Runtime over fresh in-memory stores and a (scriptable) ``FakeAgent``,
so the component tests exercise the real object graph under the asyncio backend without any
model or network call.
"""

from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio

from ppma.bootstrap.v0 import wire_v0
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.expiry import ExpiryPolicy
from ppma.core.v0 import EpistemicCoreV0
from ppma.core.views import Views
from ppma.hyper_agent.adapters.agents.fake import FakeAgent, block_value
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.harness import Harness
from ppma.missions.sandbox import Sandbox
from ppma.runtime.ingress.router import Router
from ppma.runtime.service import Runtime
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import LedgerEntry, StateRecord
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid


def utcnow() -> datetime:
    return datetime.now(UTC)


def extract_text(request: AskRequest) -> dict[str, Any]:
    """An extract answer with one ``fact`` whose text is the event payload's ``text`` or ``title``.

    The fake agent's built-in default names the event type instead; the runtime tests want to
    see what the user said come back through ``about_me``.
    """
    event = block_value(request, "EVENT")
    payload = event.get("payload", {}) if isinstance(event, dict) else {}
    text = None
    if isinstance(payload, dict):
        text = payload.get("text") or payload.get("title")
    kind = event.get("type", "event") if isinstance(event, dict) else "event"
    record = {"category": "fact", "text": str(text or kind), "data": {}, "asserted": False}
    return {"records": [record], "other_categories": []}


def fake_agent(
    script: Mapping[str, Any] | None = None, *, clock: Callable[[], datetime] = utcnow
) -> FakeAgent:
    """A ``FakeAgent`` that extracts the event's text; ``script`` adds or overrides tasks."""
    return FakeAgent({"ingest.extract": extract_text, **(script or {})}, clock=clock)


@dataclass
class Built:
    """A fully-wired Runtime on the fake agent plus handles on its stores for assertions."""

    runtime: Runtime
    core: EpistemicCoreV0
    ledger: InMemoryEventLedger
    state: InMemoryStateStore
    views: Views
    agent: FakeAgent
    router: Router


def build_runtime(
    root: Path,
    *,
    agent: FakeAgent | None = None,
    harness: Harness | None = None,
    expiry: ExpiryPolicy | None = None,
    expiry_grace: timedelta = timedelta(seconds=60),
    clock: Callable[[], datetime] = utcnow,
) -> Built:
    """Wire the real Core + Runtime over fresh in-memory stores and the fake agent.

    ``agent`` is the (scripted) ``FakeAgent`` behind every model question; ``expiry`` overrides
    the Core's command-deadline policy; ``expiry_grace`` is the Runtime's extra wait before a
    command-expiry timer fires (ADR-0011).
    """
    ledger = InMemoryEventLedger(clock=clock)
    state = InMemoryStateStore(clock=clock)
    committer = Committer(ledger, state, clock=clock)
    fake = agent if agent is not None else fake_agent(clock=clock)
    wired = wire_v0(
        committer,
        state,
        ledger,
        fake,
        calibrator=FixedCalibrator(),
        clock=clock,
        ids=new_ulid,
        expiry=expiry,
    )
    runtime = Runtime(
        wired.core,
        wired.router,
        ledger,
        harness or wired.harness,
        Sandbox(root),
        clock=clock,
        state=state,
        recovery_spaces=(),
        expiry_grace=expiry_grace,
    )
    return Built(
        runtime=runtime,
        core=wired.core,
        ledger=ledger,
        state=state,
        views=wired.views,
        agent=fake,
        router=wired.router,
    )


def event(
    space: str,
    type_: str,
    *,
    app: str = "notes",
    payload: Mapping[str, Any] | None = None,
    message_id: str | None = None,
) -> Message:
    """Build an inbound event message (kind=event) from an app."""
    return Message(
        id=message_id or new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space=space,
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=datetime.now(UTC),
        payload=dict(payload or {}),
    )


async def collect_until(
    stream: AsyncIterator[LedgerEntry],
    predicate: Callable[[LedgerEntry], bool],
    *,
    timeout: float = 5.0,
) -> list[LedgerEntry]:
    """Collect entries from ``stream`` until ``predicate`` matches (or ``fail_after`` fires)."""
    entries: list[LedgerEntry] = []
    with anyio.fail_after(timeout):
        async for entry in stream:
            entries.append(entry)
            if predicate(entry):
                return entries
    return entries


async def await_decisions(state: InMemoryStateStore, space: str) -> list[StateRecord]:
    """Poll until at least one decision record exists, then return them all."""
    with anyio.fail_after(5.0):
        while True:
            records = list(await state.list(space, prefix="decisions/"))
            if records:
                return records
            await anyio.sleep(0.01)
