"""Shared wiring for runtime tests: a fully-real Runtime on the fake agent plus stream helpers.

Each test builds a fresh Runtime over fresh in-memory stores and a (scriptable) ``FakeAgent``,
so the component tests exercise the real object graph under the asyncio backend without any
model or network call.
"""

from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import anyio

from ppma.bootstrap.wiring import wire_core
from ppma.common.mission_protocol import MissionInbox
from ppma.core.calibration import FixedCalibrator
from ppma.core.commit import Committer
from ppma.core.expiry import ExpiryPolicy
from ppma.core.facade import EpistemicCore
from ppma.core.views import Views
from ppma.core.workers.settings import WorkerSettings
from ppma.hyper_agent.adapters.agents.fake import FakeAgent, block_value
from ppma.hyper_agent.ports.ask import AskRequest
from ppma.hyper_agent.ports.harness import Harness
from ppma.missions.sandbox import Sandbox
from ppma.runtime.ingress.router import Router
from ppma.runtime.service import Runtime
from ppma.runtime.timers.activation import ParkingSleep, default_sleep
from ppma.storage.adapters.memory import (
    InMemoryEventLedger,
    InMemoryStateStore,
    in_memory_storage,
)
from ppma.storage.ports.read import LedgerEntry, StateRecord
from ppma_contracts.envelope import Kind, Message, ResourceRef, Source
from ppma_contracts.ids import new_ulid


def utcnow() -> datetime:
    return datetime.now(UTC)


def extract_text(request: AskRequest) -> dict[str, Any]:
    """An extract answer with one ``fact`` whose text is the event payload's ``text`` or ``title``.

    The fake agent's built-in default names the event type instead; the runtime tests want to
    see what the user said come back through ``about_me``.
    """
    record = _text_record(request)
    return {"records": [record], "other_categories": []}


def intake_text(request: AskRequest) -> dict[str, Any]:
    """An intake answer with the same one ``fact`` :func:`extract_text` gives, observed once
    (#858: a ``user.*`` event is asked once, so the user's words still come back through
    ``about_me``)."""
    return {
        "records": [_text_record(request)],
        "other_categories": [],
        "apply": [
            {
                "verb": "observe",
                "args": {"record": 0, "confidence": 0.6},
                "reason": "fake agent: observe each record",
            }
        ],
        "deviations": [],
    }


def _text_record(request: AskRequest) -> dict[str, Any]:
    """One ``fact`` record whose text is the event payload's ``text`` or ``title``."""
    event = block_value(request, "EVENT")
    payload = event.get("payload", {}) if isinstance(event, dict) else {}
    text = None
    if isinstance(payload, dict):
        text = payload.get("text") or payload.get("title")
    kind = event.get("type", "event") if isinstance(event, dict) else "event"
    return {"category": "fact", "text": str(text or kind), "data": {}, "asserted": False}


def fake_agent(
    script: Mapping[str, Any] | None = None, *, clock: Callable[[], datetime] = utcnow
) -> FakeAgent:
    """A ``FakeAgent`` that extracts the event's text; ``script`` adds or overrides tasks."""
    return FakeAgent(
        {"ingest.extract": extract_text, "ingest.intake": intake_text, **(script or {})},
        clock=clock,
    )


@dataclass
class Built:
    """A fully-wired Runtime on the fake agent plus handles on its stores for assertions."""

    runtime: Runtime
    core: EpistemicCore
    ledger: InMemoryEventLedger
    state: InMemoryStateStore
    views: Views
    agent: FakeAgent
    router: Router
    committer: Committer | None = None
    """The committer this Runtime was built over; ``None`` when a test built one itself."""


def build_runtime(
    root: Path,
    *,
    agent: FakeAgent | None = None,
    harness: Harness | None = None,
    expiry: ExpiryPolicy | None = None,
    clock: Callable[[], datetime] = utcnow,
    fast_events: bool = False,
    workers: bool = False,
    worker_settings: WorkerSettings | None = None,
    parking: bool = False,
    missions: bool = True,
    missions_inbox: MissionInbox | None = None,
) -> Built:
    """Wire the real Core + Runtime over fresh in-memory stores and the fake agent.

    ``agent`` is the (scripted) ``FakeAgent`` behind every model question; ``expiry`` overrides
    the Core's command-deadline policy (its ``grace`` delays the committed expiry timer, ADR-0011);
    ``fast_events`` is the bootstrap's ``PPMA_FAST_EVENTS`` switch (#405, off); ``workers`` its
    ``PPMA_WORKERS`` switch (ADR-0041, off); ``worker_settings`` its Workers tunables;
    ``parking`` sleeps timers on a ``ParkingSleep`` as the bootstrap does, so ``settle`` treats a
    command's pending expiry as idle. ``missions_inbox`` is the Missions peer the outbox sends
    through; without one the Runtime composes no outbox sender, exactly as the bootstrap does
    when no peer is wired (§15), so ``runtime.mission_delivery`` is ``None``. ``missions`` is
    whether the Runtime is composed for missions at all: the bootstrap always passes the committer,
    so the registration drain runs there, while a test that wants a Runtime with no mission
    consumer passes ``missions=False``.
    """
    ledger, state, boundary = in_memory_storage(clock=clock)
    committer = Committer(
        ledger,
        state,
        clock=clock,
        workers=workers,
        worker_settings=worker_settings,
        boundary=boundary,
    )
    fake = agent if agent is not None else fake_agent(clock=clock)
    wired = wire_core(
        committer,
        state,
        ledger,
        fake,
        calibrator=FixedCalibrator(),
        clock=clock,
        ids=new_ulid,
        expiry=expiry,
        fast_events=fast_events,
    )
    sleeper = ParkingSleep() if parking else None
    parked = sleeper.parked if sleeper is not None else (lambda task: False)
    runtime = Runtime(
        wired.core,
        wired.router,
        ledger,
        harness or wired.harness,
        Sandbox(root),
        clock=clock,
        state=state,
        sleep=sleeper if sleeper is not None else default_sleep,
        parked=parked,
        mission_committer=committer if missions else None,
        mission_inbox=missions_inbox,
    )
    return Built(
        runtime=runtime,
        core=wired.core,
        ledger=ledger,
        state=state,
        views=wired.views,
        agent=fake,
        committer=committer,
        router=wired.router,
    )


def event(
    space: str,
    type_: str,
    *,
    app: str = "notes",
    payload: Mapping[str, Any] | None = None,
    message_id: str | None = None,
    resources: Sequence[ResourceRef] = (),
) -> Message:
    """Build an inbound event message (kind=event) from an app.

    ``resources`` is the envelope's own field for the app-owned content the event refers to; a
    matcher reads a ``work_uri`` clause from it, so a test that needs one adds it here rather than
    duplicating an identity field into the payload.
    """
    return Message(
        id=message_id or new_ulid(),
        kind=Kind.EVENT,
        type=type_,
        space=space,
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=datetime.now(UTC),
        payload=dict(payload or {}),
        resources=list(resources),
    )


def issued_command(
    space: str,
    type_: str,
    target: str,
    *,
    at: datetime | None = None,
    payload: Mapping[str, Any] | None = None,
) -> Message:
    """Build an issued command (kind=command) from PPMA, the shape ``core.commit`` appends."""
    moment = at if at is not None else datetime.now(UTC)
    return Message(
        id=new_ulid(),
        kind=Kind.COMMAND,
        type=type_,
        space=space,
        source=Source(app="ppma", app_version="0.0.0"),
        target=target,
        occurred_at=moment,
        payload=dict(payload or {}),
        confidence=0.9,
        rationale="test: a command PPMA issued",
        decision_id=new_ulid(),
        expires_at=moment + timedelta(minutes=5),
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
