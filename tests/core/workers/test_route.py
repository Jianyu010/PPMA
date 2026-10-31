"""Routing a dispatch to its Worker, and what that changes on it (ADR-0041 point 5, #915)."""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.core.decisions import DispatchRequest
from ppma.core.flow.labels import Labeller
from ppma.core.surface.entry import Entries, EventSource, Link, LinkKind
from ppma.core.surface.identity import WORK_FIELD
from ppma.core.workers import (
    MessageKind,
    WorkerStatus,
    entry_key,
    parse_worker,
    track_key,
    worker_record_key,
)
from ppma.core.workers.route import Routed, partition_for, route
from ppma.core.workers.stats import STATS_KEY
from ppma.hyper_agent.ports.harness import Budget
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from tests.core.surface.helpers import add, core_actor

NOW = datetime(2026, 10, 20, 8, 0, tzinfo=UTC)
SPACE = "me"
ISSUE = "code://github/Jianyu010/PPMA/issues/915"
CODE = EventSource(app="code", type="code.issue_opened")
HEALTH = EventSource(app="health", type="health.weight")
LABELLER = Labeller(
    manifests={}, owner_labels={"code.issue_opened": "general", "health.weight": "health"}
)


def _entries() -> Entries:
    entries: Entries = {}
    add(
        entries,
        core_actor(),
        entry_id="c1",
        category="commitment",
        text="Fix issue 915",
        data={WORK_FIELD: ISSUE},
        confidence=0.9,
    )
    add(entries, core_actor(), entry_id="f1", text="The issue needs a test", confidence=0.9)
    add(entries, core_actor(), entry_id="w1", text="Weight 78 kg", confidence=0.9)
    for entry_id, source in (("c1", CODE), ("f1", CODE), ("w1", HEALTH)):
        entries[entry_id] = entries[entry_id].model_copy(update={"shaped_by": (source,)})
    entries["f1"] = entries["f1"].model_copy(
        update={"links": (Link(kind=LinkKind.ABOUT, to="c1"),)}
    )
    return entries


def _request(work: str | None = ISSUE, about: tuple[str, ...] = ("c1",)) -> DispatchRequest:
    return DispatchRequest(
        title="Fix",
        goal="Fix the bug in issue 915",
        completion_criteria=("tests pass",),
        context=(),
        budget=Budget(max_wall_seconds=60),
        sources=about,
        flow_sources=(CODE,),
        sensitivity=frozenset({"general"}),
        work=work,
    )


async def _commit(state: InMemoryStateStore, changes: dict[str, Any]) -> int:
    result = await state.commit(
        SPACE,
        tuple(StateChange(key, value) for key, value in changes.items()),
        CommitProvenance(actor="test", trigger="t", decision_id=None, basis=(), at=NOW),
    )
    return result.version


async def _route(
    state: InMemoryStateStore,
    request: DispatchRequest,
    entries: Entries,
    dispatch_id: str = "d1",
) -> Routed:
    routed = await route(
        state,
        SPACE,
        request,
        version=await state.version(SPACE),
        entries=entries,
        thresholds={},
        labeller=LABELLER,
        woke=(),
        events=("ev1",),
        decision_id="dec1",
        dispatch_id=dispatch_id,
        at=NOW,
    )
    if routed.deltas:
        await _commit(state, {delta.key: delta.value for delta in routed.deltas})
    return routed


async def _idle(state: InMemoryStateStore) -> None:
    """Mark the issue's Worker idle, as the review step (#916) will."""
    record = await state.get(SPACE, worker_record_key(ISSUE))
    assert record is not None
    idle = parse_worker(record.value).model_copy(
        update={"status": WorkerStatus.IDLE, "running": None, "current": None}
    )
    await _commit(state, {worker_record_key(ISSUE): idle.model_dump(mode="json")})


def test_an_exact_work_id_creates_a_worker_and_starts_its_mission() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=lambda: NOW)
        entries = _entries()
        routed = await _route(state, _request(), entries)
        assert routed.rule == "app_id"
        assert routed.run
        assert routed.request is not None
        assert routed.request.work == ISSUE
        record = await state.get(SPACE, worker_record_key(ISSUE))
        assert record is not None
        worker = parse_worker(record.value)
        assert worker.status is WorkerStatus.RUNNING
        assert worker.running == "d1"
        assert worker.missions == 1
        (base,) = worker.transcript
        assert base.kind is MessageKind.BASE
        assert '"id": "c1"' in base.text
        assert '"id": "f1"' in base.text, "one hop: f1 links to the work"
        assert '"id": "w1"' not in base.text, "health is outside the partition's labels"
        assert worker.current is not None
        assert worker.current.text.startswith("Mission: Fix the bug in issue 915")

    asyncio.run(scenario())


def test_a_second_dispatch_waits_while_the_first_mission_runs() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=lambda: NOW)
        entries = _entries()
        await _route(state, _request(), entries)
        second = await _route(state, _request(), entries, dispatch_id="d2")
        assert not second.run
        assert second.waiting_for == "d1"
        record = await state.get(SPACE, worker_record_key(ISSUE))
        assert record is not None
        worker = parse_worker(record.value)
        assert worker.status is WorkerStatus.PENDING
        assert worker.running == "d1"
        (pending,) = worker.pending
        assert pending.events == ("ev1",)
        assert pending.request["goal"] == "Fix the bug in issue 915"

    asyncio.run(scenario())


def test_an_idle_worker_gets_the_covered_deltas_and_skips_the_rest() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=lambda: NOW)
        entries = _entries()
        await _route(state, _request(), entries)
        record = await state.get(SPACE, worker_record_key(ISSUE))
        assert record is not None
        idle = parse_worker(record.value).model_copy(
            update={"status": WorkerStatus.IDLE, "running": None, "current": None}
        )
        start = idle.watermark
        await _commit(
            state,
            {
                worker_record_key(ISSUE): idle.model_dump(mode="json"),
                track_key(start + 1): {
                    "text": "Committed change #A",
                    "sources": [CODE.model_dump(mode="json")],
                },
                track_key(start + 2): {
                    "text": "Committed change #B",
                    "sources": [HEALTH.model_dump(mode="json")],
                },
            },
        )
        routed = await _route(state, _request(), entries, dispatch_id="d2")
        assert routed.run
        record = await state.get(SPACE, worker_record_key(ISSUE))
        assert record is not None
        worker = parse_worker(record.value)
        assert [m.text for m in worker.transcript[1:]] == ["Committed change #A"]
        assert worker.transcript[1].sequence == start + 1
        assert worker.watermark >= start + 2, "the withheld delta does not hold the track back"
        assert worker.running == "d2"

    asyncio.run(scenario())


def test_a_unique_link_routes_and_a_conflict_goes_fresh() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=lambda: NOW)
        entries = _entries()
        await _route(state, _request(), entries)
        await _idle(state)
        linked = await _route(state, _request(work=None, about=("f1",)), entries, "d2")
        assert linked.rule == "link"
        assert linked.request is not None
        assert linked.request.work == ISSUE

        other = await _route(state, _request(work=entry_key("f1"), about=("f1",)), entries, "d3")
        assert other.rule == "app_id"
        conflict = await _route(state, _request(work=None, about=("f1",)), entries, "d4")
        assert conflict.rule == "conflict"
        assert [delta.key for delta in conflict.deltas] == [STATS_KEY], "only its count"
        stats = await state.get(SPACE, STATS_KEY)
        assert stats is not None
        assert stats.value["routing"] == {"app_id": 2, "link": 1, "conflict": 1}
        assert conflict.run

    asyncio.run(scenario())


def test_no_work_and_no_link_is_a_one_shot_mission() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=lambda: NOW)
        routed = await _route(state, _request(work=None, about=("w1",)), _entries())
        assert routed.rule == "fresh"
        assert routed.key is None
        assert [delta.key for delta in routed.deltas] == [STATS_KEY]
        assert await state.list(SPACE, prefix="workers/live/") == []
        stats = await state.get(SPACE, STATS_KEY)
        assert stats is not None
        assert stats.value["routing"] == {"fresh": 1}

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "kind", [LinkKind.CONTRADICTS, LinkKind.EVIDENCE_FOR, LinkKind.DERIVED_FROM, LinkKind.PART_OF]
)
def test_a_failure_relation_does_not_queue_an_independent_retry_on_an_old_worker(
    kind: LinkKind,
) -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=lambda: NOW)
        entries = _entries()
        await _route(state, _request(), entries, "old-running")
        entries["f1"] = entries["f1"].model_copy(update={"links": (Link(kind=kind, to="c1"),)})
        retry = await _route(state, _request(work=None, about=("f1",)), entries, "ppt-retry")
        assert retry.run
        assert retry.rule == "fresh"
        assert retry.key is None
        record = await state.get(SPACE, worker_record_key(ISSUE))
        assert record is not None
        worker = parse_worker(record.value)
        assert worker.running == "old-running"
        assert worker.pending == ()

    asyncio.run(scenario())


def test_a_partition_change_rebuilds_an_idle_worker() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=lambda: NOW)
        entries = _entries()
        await _route(state, _request(), entries)
        record = await state.get(SPACE, worker_record_key(ISSUE))
        assert record is not None
        first = parse_worker(record.value)
        idle = first.model_copy(update={"status": WorkerStatus.IDLE, "running": None})
        await _commit(state, {worker_record_key(ISSUE): idle.model_dump(mode="json")})
        wider = replace(_request(), sensitivity=frozenset({"general", "health"}))
        await _route(state, wider, entries, "d2")
        record = await state.get(SPACE, worker_record_key(ISSUE))
        assert record is not None
        rebuilt = parse_worker(record.value)
        assert rebuilt.partition == partition_for(SPACE, wider)
        assert len(rebuilt.transcript) == 1
        assert '"id": "w1"' in rebuilt.transcript[0].text
        assert rebuilt.missions == 2
        assert rebuilt.created_at == first.created_at

    asyncio.run(scenario())


def test_an_entry_with_no_known_source_stays_out_of_a_general_base() -> None:
    async def scenario() -> None:
        state = InMemoryStateStore(clock=lambda: NOW)
        entries = _entries()
        entries["f1"] = entries["f1"].model_copy(update={"shaped_by": ()})
        await _route(state, _request(), entries)
        record = await state.get(SPACE, worker_record_key(ISSUE))
        assert record is not None
        worker = parse_worker(record.value)
        assert '"id": "f1"' not in worker.transcript[0].text
        assert worker.current is not None
        assert [label.value for label in worker.current.labels] == ["general"]

    asyncio.run(scenario())
