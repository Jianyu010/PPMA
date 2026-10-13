"""Shared wiring for runtime tests: a fully-real, fake-backed Runtime plus stream helpers.

Each test builds a fresh Runtime over fresh in-memory stores and fake adapters, so the component
tests exercise the real object graph under the asyncio backend without any model or network call.
"""

from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio

from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.core import EpistemicCore
from ppma.core.deliberation import Deliberation
from ppma.core.expiry import ExpiryPolicy
from ppma.core.gate import Gate
from ppma.core.views import Views
from ppma.hyper_agent.adapters.harnesses.fake import FakeHarness
from ppma.hyper_agent.adapters.models.fake import FakeDecider, FakeGenerator
from ppma.hyper_agent.ports.harness import Harness
from ppma.missions.sandbox import Sandbox
from ppma.runtime.ingress.router import Router
from ppma.runtime.service import Runtime
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import LedgerEntry, StateRecord
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid


@dataclass
class Built:
    """A fully-wired fake Runtime plus handles on its stores for assertions."""

    runtime: Runtime
    core: EpistemicCore
    ledger: InMemoryEventLedger
    state: InMemoryStateStore
    views: Views


def build_runtime(
    root: Path,
    *,
    harness: Harness | None = None,
    expiry: ExpiryPolicy | None = None,
    expiry_grace: timedelta = timedelta(seconds=60),
) -> Built:
    """Wire the real Core + Runtime over fresh in-memory stores and fake adapters.

    ``expiry`` overrides the Core's command-deadline policy; ``expiry_grace`` is the Runtime's
    extra wait before a command-expiry timer fires (ADR-0011).
    """
    ledger = InMemoryEventLedger()
    state = InMemoryStateStore()
    committer = Committer(ledger, state)
    gate = Gate(state)
    deliberation = Deliberation(FakeGenerator(), state, gate)
    core = EpistemicCore(deliberation, gate, FixedCalibrator(), committer, expiry=expiry)
    router = Router(FakeDecider())
    runtime = Runtime(
        core,
        router,
        ledger,
        harness or FakeHarness(),
        Sandbox(root),
        expiry_grace=expiry_grace,
    )
    return Built(runtime=runtime, core=core, ledger=ledger, state=state, views=Views(state))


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
