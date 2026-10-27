"""Shared builders for Ingestor tests: a fixed clock, counted ids, messages, seeded state."""

import itertools
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.core.decisions import Delta
from ppma.core.ingestor import Ingestor, SurfaceProposal
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.entry import Claim, Entry, Evidence, Origin, Tier, Times
from ppma.core.surface.layout import SurfaceLayouts
from ppma.core.surface.size import DEFAULT_TRIM_THRESHOLD
from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import Kind, Message, ResourceRef, Source

SPACE = "space1"
NOW = datetime(2026, 10, 16, 9, 0, tzinfo=UTC)
DECISION = "01J0000000000000000000DC01"
EVENT = "01J0000000000000000000EV01"
EVENT2 = "01J0000000000000000000EV02"
EVENT3 = "01J0000000000000000000EV03"


def clock() -> datetime:
    return NOW


def at(hours: float = 0.0) -> datetime:
    return NOW + timedelta(hours=hours)


def ids() -> Callable[[], str]:
    counter = itertools.count(1)
    return lambda: f"e{next(counter):04d}"


def message(
    *,
    message_id: str = EVENT,
    kind: str = "diet.meal_logged",
    app: str = "diet",
    payload: Mapping[str, Any] | None = None,
    occurred_at: datetime = NOW,
    resources: Iterable[ResourceRef] = (),
) -> Message:
    return Message(
        id=message_id,
        kind=Kind.EVENT,
        type=kind,
        space=SPACE,
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=occurred_at,
        payload=dict(payload if payload is not None else {"kcal": 1200, "meal": "lunch"}),
        resources=list(resources),
    )


def user_request(text: str = "Plan my week", *, message_id: str = EVENT) -> Message:
    return message(
        message_id=message_id, kind="user.request", app="megaentrance", payload={"text": text}
    )


def entry(
    entry_id: str,
    *,
    category: str = "fact",
    text: str = "Weight 78.4 kg",
    data: Mapping[str, Any] | None = None,
    origin: Origin = Origin.EXTRACTED,
    source_app: str | None = None,
    confidence: float = 0.8,
    tier: Tier = Tier.SITUATION,
    until: datetime | None = None,
    evidence: tuple[Evidence, ...] = (),
) -> Entry:
    return Entry(
        entry_id=entry_id,
        category=category,
        claim=Claim(text=text, data=dict(data or {})),
        origin=origin,
        source_app=source_app,
        confidence=confidence,
        tier=tier,
        until=until,
        times=Times(first_seen=at(-24), last_seen=at(-24), last_changed=at(-24)),
        evidence=evidence,
    )


async def write(state: InMemoryStateStore, space: str, changes: Iterable[Delta]) -> None:
    provenance = CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW)
    await state.commit(space, [StateChange(key=d.key, value=d.value) for d in changes], provenance)


async def seed(state: InMemoryStateStore, *entries: Entry, timers: bool = True) -> None:
    """Store entries (and the pending ``until`` timer of each situation with one)."""
    deltas = [Delta(f"surface/entries/{e.entry_id}", e.model_dump(mode="json")) for e in entries]
    if timers:
        for e in entries:
            if e.until is not None and e.active:
                deltas.append(
                    Delta(
                        f"scheduler/timers/until:{e.entry_id}",
                        {
                            "timer_id": f"until:{e.entry_id}",
                            "due_at": e.until.isoformat(),
                            "status": "pending",
                            "payload": {"kind": "until", "entry_id": e.entry_id},
                        },
                    )
                )
    await write(state, SPACE, deltas)


def build(
    script: Mapping[str, Any] | None = None,
    *,
    state: InMemoryStateStore | None = None,
    size_base: int = DEFAULT_TRIM_THRESHOLD,
    layouts: SurfaceLayouts | None = None,
) -> tuple[Ingestor, FakeAgent, InMemoryStateStore]:
    """An Ingestor over a FakeAgent and an in-memory state (``layouts`` wired when given)."""
    store = state if state is not None else InMemoryStateStore(clock=clock)
    agent = FakeAgent(script, clock=clock)
    registry = PluginRegistry(store)
    ingestor = Ingestor(
        store, agent, registry, clock=clock, ids=ids(), size_base=size_base, layouts=layouts
    )
    return ingestor, agent, store


def delta(proposal: SurfaceProposal, key: str) -> Mapping[str, Any]:
    """The value of the one delta with ``key``."""
    found = [d for d in proposal.deltas if d.key == key]
    assert len(found) == 1, f"{key!r}: {[d.key for d in proposal.deltas]}"
    value = found[0].value
    assert value is not None
    return value


def keys(proposal: SurfaceProposal, prefix: str) -> list[str]:
    return sorted(d.key for d in proposal.deltas if d.key.startswith(prefix))


def entries_of(proposal: SurfaceProposal) -> dict[str, Entry]:
    return {
        d.key.removeprefix("surface/entries/"): Entry.model_validate(d.value)
        for d in proposal.deltas
        if d.key.startswith("surface/entries/") and d.value is not None
    }


def tasks(agent: FakeAgent) -> list[str]:
    return [request.task for request in agent.requests]


def gate(
    verdict: str = "digest",
    categories: Iterable[str] = ("fact",),
    reason: str = "r",
    *,
    fast: bool = False,
) -> Any:
    return {"verdict": verdict, "categories": list(categories), "reason": reason, "fast": fast}


def extract(*records: Mapping[str, Any], other: Iterable[str] = ()) -> Any:
    return {"records": list(records), "other_categories": list(other)}


def record(
    category: str = "fact", text: str = "Lunch of 1200 kcal", *, asserted: bool = False, **data: Any
) -> dict[str, Any]:
    return {"category": category, "text": text, "data": data, "asserted": asserted}


def jurisdiction(*apply: Mapping[str, Any], deviations: Iterable[str] = ()) -> Any:
    return {"apply": list(apply), "deviations": list(deviations)}


def intake(
    *records: Mapping[str, Any],
    apply: Iterable[Mapping[str, Any]] = (),
    deviations: Iterable[str] = (),
    other: Iterable[str] = (),
) -> Any:
    """One ``ingest.intake`` answer (#858): records and applications in one."""
    return {
        "records": list(records),
        "other_categories": list(other),
        "apply": list(apply),
        "deviations": list(deviations),
    }


def observe(
    record_index: int = 0, confidence: float = 0.7, *, reason: str = "new", **args: Any
) -> dict[str, Any]:
    return {
        "verb": "observe",
        "args": {"record": record_index, "confidence": confidence, **args},
        "reason": reason,
    }
