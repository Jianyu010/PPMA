"""Shared builders for Commander tests: a seeded in-memory space, manifests, entries, work."""

import itertools
from collections.abc import Callable, Iterable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.core import records
from ppma.core.commander.commander import Commander
from ppma.core.commander.plans import Plan
from ppma.core.commander.wakes import WokeBy, wake_key
from ppma.core.commander.work import work_key
from ppma.core.decisions import Delta
from ppma.core.expiry import ExpiryPolicy
from ppma.core.flow.state import clearance_deltas
from ppma.core.plugins.records import PluginKind, PluginRecord, PluginVersion, plugin_key
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.entry import (
    Claim,
    Entry,
    EventSource,
    Evidence,
    Lifecycle,
    Origin,
    Tier,
    Times,
)
from ppma.hyper_agent.ports.ask import Agent
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.manifest import AppManifest, ToolDecl, ToolEffect

NOW = datetime(2026, 10, 16, 9, 0, tzinfo=UTC)
SPACE = "space1"
HEALTH = "health"
SHELL = "megaentrance"
RECORD_ECG = "health.record_ecg"
DECISION = "01J0000000000000000000DC01"


def clock() -> datetime:
    return NOW


def at(hours: float = 0.0) -> datetime:
    """``NOW`` plus ``hours``."""
    return NOW + timedelta(hours=hours)


def ids(prefix: str = "id") -> Callable[[], str]:
    counter = itertools.count(1)
    return lambda: f"{prefix}{next(counter):04d}"


def health_manifest() -> AppManifest:
    return AppManifest(
        app=HEALTH,
        version="1.0.0",
        display_name="Health",
        tools=[
            ToolDecl(
                name=RECORD_ECG,
                description="Record an ECG reading now.",
                input_schema={"type": "object", "properties": {"lead": {"type": "string"}}},
                effect=ToolEffect.CREATE,
                reversible=False,
            )
        ],
    )


def shell_manifest() -> AppManifest:
    return AppManifest(app=SHELL, version="1.0.0", display_name="Shell")


def entry(
    entry_id: str,
    text: str = "Resting heart rate 92 bpm, above the usual 60",
    *,
    category: str = "situation",
    confidence: float = 0.8,
    until: datetime | None = None,
    retired: bool = False,
) -> Entry:
    """A situation entry with one evidence replica."""
    return Entry(
        entry_id=entry_id,
        category=category,
        claim=Claim(text=text),
        origin=Origin.INFERRED,
        source_app=HEALTH,
        confidence=confidence,
        tier=Tier.SITUATION,
        until=until if until is not None else at(24),
        lifecycle=Lifecycle(state="retired", reason="let go") if retired else Lifecycle(),
        times=Times(first_seen=at(-1), last_seen=at(-1), last_changed=at(-1)),
        evidence=(Evidence(event_id="ev1", at=at(-1), summary="hr 92"),),
        shaped_by=(EventSource(app=HEALTH, type="health.reading"),),
    )


def cleared(
    target: str, labels: Iterable[str] = ("health", "financial", "personal")
) -> list[Delta]:
    """The owner's ``full`` clearance of ``labels`` for ``target`` (ADR-0033), as seed deltas."""
    return [
        delta
        for label in labels
        for delta in clearance_deltas(label, target, "full", at=NOW)
        if delta.value is not None
    ]


def entry_delta(item: Entry) -> Delta:
    return Delta(key=f"surface/entries/{item.entry_id}", value=item.model_dump(mode="json"))


def work_delta(
    work_id: str,
    *,
    about: Iterable[str],
    status: str = "open",
    answer: Any = None,
    kind: str = "command",
    target: str = HEALTH,
    type_: str = RECORD_ECG,
    title: str = "ECG",
    question: str | None = None,
    options: Iterable[str] = (),
    answers_to: Iterable[str] = (),
) -> Delta:
    value: dict[str, Any] = {
        "kind": kind,
        "id": work_id,
        "about": list(about),
        "title": title,
        "issued_at": at(-2).isoformat(),
        "status": status,
        "answer": answer,
        "answered_at": at(-1).isoformat() if answer is not None else None,
        "decision_id": DECISION,
        "expires_at": at(22).isoformat(),
    }
    if kind == "command":
        value["target"] = target
        value["type"] = type_
    else:
        value["goal"] = title
    if question is not None:
        value["question"] = question
    if tuple(options):
        value["options"] = list(options)
    if tuple(answers_to):
        value["answers_to"] = list(answers_to)
    return Delta(key=work_key(work_id), value=value)


def wake_delta(decision_id: str, kinds: Iterable[str], refs: Iterable[str]) -> Delta:
    return Delta(
        key=wake_key(decision_id),
        value={"kinds": list(kinds), "refs": list(refs), "at": NOW.isoformat()},
    )


def plan_delta(plan: Plan) -> Delta:
    return plan.delta()


async def seed(state: InMemoryStateStore, space: str, deltas: Iterable[Delta]) -> None:
    """Write deltas as a test commit (never through the Core)."""
    provenance = CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW)
    changes = [StateChange(key=d.key, value=d.value) for d in deltas]
    if changes:
        await state.commit(space, changes, provenance)


async def seed_system(
    state: InMemoryStateStore,
    manifests: Iterable[AppManifest] = (),
    *,
    usage: Mapping[str, str] | None = None,
    guide: str | None = None,
) -> None:
    """Register manifests and plug-ins directly in ``SYSTEM_SPACE``."""
    deltas = [
        Delta(key=records.manifest_key(m.app), value=m.model_dump(mode="json")) for m in manifests
    ]
    for app, text in (usage or {}).items():
        deltas.append(_plugin(PluginKind.USAGE, app, {"text": text}, app))
    if guide is not None:
        deltas.append(_plugin(PluginKind.GUIDE, "guide", {"text": guide}, "config"))
    await seed(state, records.SYSTEM_SPACE, deltas)


def _plugin(kind: PluginKind, name: str, body: dict[str, Any], by: str) -> Delta:
    record = PluginRecord(
        kind=kind,
        name=name,
        namespace=None if kind is PluginKind.GUIDE else by,
        version=1,
        body=body,
        registered_by=by,
        history=(PluginVersion(version=1, at=NOW),),
    )
    return Delta(key=plugin_key(kind, name), value=record.model_dump(mode="json"))


def commander(
    state: InMemoryStateStore,
    agent: Agent,
    *,
    mission_seconds: int = 600,
    menu_reading: bool = False,
) -> Commander:
    return Commander(
        state,
        agent,
        PluginRegistry(state),
        clock=clock,
        ids=ids("plan"),
        expiry=ExpiryPolicy(),
        mission_seconds=mission_seconds,
        menu_reading=menu_reading,
    )


def woke(kinds: Iterable[str] = ("surface_change",), refs: Iterable[str] = ("s1",)) -> WokeBy:
    return WokeBy(kinds=tuple(kinds), refs=tuple(refs))


def decide(
    *,
    review: str = "Heart rate is high; record an ECG.",
    commands: list[dict[str, Any]] | None = None,
    dispatch: dict[str, Any] | None = None,
    plans: list[dict[str, Any]] | None = None,
    unmet: list[str] | None = None,
    silence: str | None = None,
) -> dict[str, Any]:
    """A ``command.decide`` answer in the prompts doc's shape."""
    return {
        "review": review,
        "commands": commands or [],
        "dispatch": dispatch,
        "plans": plans or [],
        "unmet": unmet or [],
        "silence": silence,
    }


def command(
    target: str = HEALTH,
    type_: str = RECORD_ECG,
    args: dict[str, Any] | None = None,
    *,
    about: Iterable[str] = ("s1",),
    confidence: float = 0.8,
    expires_at: str | None = None,
) -> dict[str, Any]:
    return {
        "target": target,
        "type": type_,
        "args": {"lead": "I"} if args is None else args,
        "about": list(about),
        "confidence": confidence,
        "reason": "high heart rate",
        "expires_at": expires_at,
    }
