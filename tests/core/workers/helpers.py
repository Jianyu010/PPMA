"""Shared fixtures for the Worker review, compaction and reset tests (#916)."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.core.decisions import DispatchRequest
from ppma.core.flow.labels import Labeller
from ppma.core.surface.entry import Entries, EventSource, Link, LinkKind
from ppma.core.surface.identity import WORK_FIELD
from ppma.core.workers import WorkerRecord, parse_worker, worker_record_key
from ppma.core.workers.review import Review, judge
from ppma.core.workers.route import Routed, route
from ppma.core.workers.settings import COMPACT_FACTOR, COMPACT_FLOOR
from ppma.core.workers.settle import Settled, settle
from ppma.hyper_agent.ports.harness import (
    Budget,
    DispatchOutcome,
    DispatchResult,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from tests.core.surface.helpers import add, core_actor

NOW = datetime(2026, 10, 21, 8, 0, tzinfo=UTC)
SPACE = "me"
ISSUE = "code://github/Jianyu010/PPMA/issues/916"
CODE = EventSource(app="code", type="code.issue_opened")
HEALTH = EventSource(app="health", type="health.weight")
LABELLER = Labeller(
    manifests={}, owner_labels={"code.issue_opened": "general", "health.weight": "health"}
)


def entries() -> Entries:
    found: Entries = {}
    add(
        found,
        core_actor(),
        entry_id="c1",
        category="commitment",
        text="Fix issue 916",
        data={WORK_FIELD: ISSUE},
        confidence=0.9,
    )
    add(found, core_actor(), entry_id="f1", text="The issue needs a test", confidence=0.9)
    add(found, core_actor(), entry_id="w1", text="Weight 78 kg", confidence=0.9)
    for entry_id, source in (("c1", CODE), ("f1", CODE), ("w1", HEALTH)):
        found[entry_id] = found[entry_id].model_copy(update={"shaped_by": (source,)})
    found["f1"] = found["f1"].model_copy(update={"links": (Link(kind=LinkKind.ABOUT, to="c1"),)})
    return found


def request(
    goal: str = "Fix the bug in issue 916", labels: frozenset[str] = frozenset({"general"})
) -> DispatchRequest:
    return DispatchRequest(
        title="Fix",
        goal=goal,
        completion_criteria=("tests pass",),
        context=(),
        budget=Budget(max_wall_seconds=60),
        sources=("c1",),
        flow_sources=(CODE,),
        sensitivity=labels,
        work=ISSUE,
    )


def wider() -> DispatchRequest:
    return replace(request(), sensitivity=frozenset({"general", "health"}))


def result(
    dispatch_id: str,
    *,
    outcome: DispatchOutcome = DispatchOutcome.COMPLETED,
    report: str = "Found the failing branch; wrote a test.",
    note: str | None = "Next: make the test pass.",
    applied: bool | None = True,
    proposed: dict[str, Any] | None = None,
    sent_input: str | None = None,
    engine: str | None = None,
    model: str | None = None,
    trust_generation: int = 0,
) -> DispatchResult:
    return DispatchResult(
        dispatch_id=dispatch_id,
        outcome=outcome,
        report="full report",
        evidence=(),
        artifacts=(),
        log="",
        proposed_delta=proposed,
        usage=Usage(),
        provenance=ModelProvenance(adapter="fake", model=None, at=NOW),
        report_for_worker=report,
        handoff_note=note,
        handoff_applied=applied,
        sent_input=sent_input,
        engine=engine,
        model=model,
        trust_generation=trust_generation,
    )


async def commit(state: InMemoryStateStore, changes: dict[str, Any]) -> int:
    done = await state.commit(
        SPACE,
        tuple(StateChange(key, value) for key, value in changes.items()),
        CommitProvenance(actor="test", trigger="t", decision_id=None, basis=(), at=NOW),
    )
    return done.version


async def dispatch(
    state: InMemoryStateStore,
    dispatch_id: str,
    req: DispatchRequest | None = None,
    *,
    minutes: int = 0,
    compact_factor: float = COMPACT_FACTOR,
    compact_floor: int = COMPACT_FLOOR,
) -> Routed:
    routed = await route(
        state,
        SPACE,
        req or request(),
        version=await state.version(SPACE),
        entries=entries(),
        thresholds={},
        labeller=LABELLER,
        woke=(),
        events=(f"ev-{dispatch_id}",),
        decision_id=f"dec-{dispatch_id}",
        dispatch_id=dispatch_id,
        at=NOW + timedelta(minutes=minutes),
        compact_factor=compact_factor,
        compact_floor=compact_floor,
    )
    if routed.deltas:
        await commit(state, {delta.key: delta.value for delta in routed.deltas})
    return routed


async def review(
    state: InMemoryStateStore,
    dispatch_id: str,
    outcome: DispatchResult | None = None,
    *,
    verdict: Review | None = None,
    next_id: str = "next",
    compact_factor: float = COMPACT_FACTOR,
    compact_floor: int = COMPACT_FLOOR,
) -> Settled | None:
    done = outcome or result(dispatch_id)
    settled = await settle(
        state,
        SPACE,
        ISSUE,
        dispatch_id,
        done,
        verdict or judge(done, skipped=None, changed=("c1",)),
        decision_id=f"rev-{dispatch_id}",
        version=await state.version(SPACE),
        entries=entries(),
        thresholds={},
        labeller=LABELLER,
        next_dispatch_id=next_id,
        at=NOW + timedelta(minutes=30),
        compact_factor=compact_factor,
        compact_floor=compact_floor,
    )
    if settled is not None:
        await commit(state, {delta.key: delta.value for delta in settled.deltas})
    return settled


async def worker(state: InMemoryStateStore) -> WorkerRecord:
    record = await state.get(SPACE, worker_record_key(ISSUE))
    assert record is not None
    return parse_worker(record.value)


def store() -> InMemoryStateStore:
    return InMemoryStateStore(clock=lambda: NOW)
