"""The Worker lifecycle: retirement, idle archive with revival, the cap (ADR-0041 point 8, #917).

A Worker leaves the live set in the commit that closes its work (retirement) or on its idle
timeout (archive); both write a ``worker`` node and delete the live record, so the delta track
prunes past it. A retirement that falls due while a mission runs is owed to its review; an
archived Worker revives by its exact key; a commit that brings a Worker live past the cap
archives the longest idle one.
"""

import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from ppma.core.commander.plan_timers import timer_key
from ppma.core.commit import Committer
from ppma.core.decisions import ActivationDecision, BasisRef, DecisionKind, Delta, DispatchRequest
from ppma.core.flow.labels import Labeller
from ppma.core.history import ENTRIES
from ppma.core.skeleton.links import node_key
from ppma.core.skeleton.nodes import Node, NodeKind
from ppma.core.surface.entry import Entries, EventSource, Link, LinkKind
from ppma.core.surface.identity import WORK_FIELD
from ppma.core.surface.primitives import retire
from ppma.core.triggers import BACKGROUND, TimerTrigger
from ppma.core.workers import (
    MessageKind,
    OwedReason,
    Partition,
    PendingInput,
    TranscriptMessage,
    WorkerRecord,
    WorkerStatus,
    entry_key,
    parse_worker,
    track_key,
    worker_delta,
    worker_record_key,
)
from ppma.core.workers.lifecycle import (
    WORKER_IDLE,
    archive,
    idle_timer_delta,
    idle_timer_id,
    worker_node_id,
)
from ppma.core.workers.review import judge
from ppma.core.workers.route import Routed, route
from ppma.core.workers.settings import CAP, COMPACT_FLOOR, IDLE_AFTER
from ppma.core.workers.settle import settle
from ppma.core.workers.stats import ARCHIVED, RETIRED, STATS_KEY
from ppma.hyper_agent.ports.harness import Budget, DispatchOutcome, DispatchResult
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.flow import Sensitivity
from tests.core.surface.helpers import add, at, core_actor
from tests.runtime import helpers as runtime

NOW = datetime(2026, 10, 21, 8, 0, tzinfo=UTC)
SPACE = "me"
GOAL = "goal"
ISSUE = "code://github/Jianyu010/PPMA/issues/917"
CODE = EventSource(app="code", type="code.issue_opened")
LABELLER = Labeller(manifests={}, owner_labels={"code.issue_opened": "general"})


def entries() -> Entries:
    """A goal entry (key ``entry:g1``) and a commitment on ISSUE (key ISSUE)."""
    found: Entries = {}
    add(
        found,
        core_actor(),
        entry_id="g1",
        category=GOAL,
        text="Ship the worker lifecycle",
        confidence=0.9,
    )
    add(
        found,
        core_actor(),
        entry_id="c1",
        category="commitment",
        text="Fix issue 917",
        data={WORK_FIELD: ISSUE},
        confidence=0.9,
    )
    for entry_id in ("g1", "c1"):
        found[entry_id] = found[entry_id].model_copy(update={"shaped_by": (CODE,)})
    found["g1"] = found["g1"].model_copy(update={"links": (Link(kind=LinkKind.ABOUT, to="c1"),)})
    return found


def request(work: str | None = ISSUE, about: tuple[str, ...] = ("c1",)) -> DispatchRequest:
    return DispatchRequest(
        title="Fix",
        goal="Fix the bug in issue 917",
        completion_criteria=("tests pass",),
        context=(),
        budget=Budget(max_wall_seconds=60),
        sources=about,
        flow_sources=(CODE,),
        sensitivity=frozenset({"general"}),
        work=work,
    )


def result(
    dispatch_id: str, *, outcome: DispatchOutcome = DispatchOutcome.COMPLETED
) -> DispatchResult:
    return DispatchResult(
        dispatch_id=dispatch_id,
        outcome=outcome,
        report="done",
        evidence=(),
        artifacts=(),
        log="",
        proposed_delta=None,
        usage=Usage(),
        provenance=ModelProvenance(adapter="fake", model=None, at=NOW),
        report_for_worker="Found the failing branch; wrote a test.",
    )


def worker_of(key: str, *, status: WorkerStatus = WorkerStatus.IDLE) -> WorkerRecord:
    """A live Worker as a routed mission leaves it, on the partition a general dispatch runs in."""
    return WorkerRecord(
        key=key,
        partition=Partition(space=SPACE, labels=(Sensitivity.GENERAL,), engine="roster"),
        transcript=(TranscriptMessage(kind=MessageKind.BASE, text="base"),),
        watermark=0,
        created_at=NOW,
        last_input_at=NOW,
        status=status,
        running="d-running" if status is not WorkerStatus.IDLE else None,
    )


def store() -> InMemoryStateStore:
    return InMemoryStateStore(clock=lambda: NOW)


def committer(state: InMemoryStateStore) -> Committer:
    return Committer(InMemoryEventLedger(clock=lambda: NOW), state, clock=lambda: NOW, workers=True)


async def seed(state: InMemoryStateStore, worker: WorkerRecord) -> None:
    delta = worker_delta(worker)
    await state.commit(
        SPACE,
        (StateChange(delta.key, delta.value),),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )


async def write(state: InMemoryStateStore, deltas: Any) -> None:
    await state.commit(
        SPACE,
        tuple(StateChange(delta.key, delta.value) for delta in deltas),
        CommitProvenance(actor="test", trigger="t", decision_id=None, basis=(), at=NOW),
    )


async def apply(committer: Committer, state: InMemoryStateStore, n: int, changed: list[Any]) -> int:
    """Commit ``changed`` entries through the Committer, as a decision would."""
    decision = ActivationDecision(
        decision_id=f"01JDECISION{n:015d}",
        kind=DecisionKind.UPDATE_STATE,
        rationale="test",
        basis=(BasisRef("trigger", f"t{n}"),),
        deltas=tuple(
            Delta(key=f"{ENTRIES}{entry.entry_id}", value=entry.model_dump(mode="json"))
            for entry in changed
        ),
        expected_version=await state.version(SPACE),
    )
    applied = await committer.apply(SPACE, decision, trigger=f"t{n}")
    return applied.version


async def node_of(state: InMemoryStateStore, key: str) -> Node | None:
    record = await state.get(SPACE, node_key(worker_node_id(key)))
    return Node.model_validate(record.value) if record is not None else None


async def routed(
    state: InMemoryStateStore,
    req: DispatchRequest,
    dispatch_id: str,
    *,
    minutes: int = 0,
    cap: int = CAP,
) -> Routed:
    found = await route(
        state,
        SPACE,
        req,
        version=await state.version(SPACE),
        entries=entries(),
        thresholds={},
        labeller=LABELLER,
        woke=(),
        events=(f"ev-{dispatch_id}",),
        decision_id=f"dec-{dispatch_id}",
        dispatch_id=dispatch_id,
        at=NOW + timedelta(minutes=minutes),
        cap=cap,
    )
    if found.deltas:
        await write(state, found.deltas)
    return found


# ---------------------------------------------------------------- retirement


def test_a_commit_that_closes_the_keyed_entry_retires_its_idle_worker() -> None:
    async def scenario() -> None:
        state = store()
        worker = committer(state)
        key = entry_key("g1")
        await seed(state, worker_of(key))
        found = entries()
        retire(found, core_actor(when=at(1)), "g1", "done")
        await apply(worker, state, 1, [found["g1"]])
        assert await state.get(SPACE, worker_record_key(key)) is None
        node = await node_of(state, key)
        assert node is not None
        assert node.kind is NodeKind.WORKER
        assert node.refs["status"] == "retired"
        assert node.refs["key"] == key
        assert node.summary == f"worker {key}: retired"
        assert node.refs["partition"]
        links = {(link.kind, link.to) for link in node.links}
        assert ("about", "g1") in links, "linked to the work's entry node"
        stats = await state.get(SPACE, STATS_KEY)
        assert stats is not None
        assert stats.value[RETIRED] == {NOW.date().isoformat(): 1}

    asyncio.run(scenario())


def test_a_commit_that_closes_a_commitment_retires_the_worker_of_its_work_uri() -> None:
    async def scenario() -> None:
        state = store()
        worker = committer(state)
        ran = worker_of(ISSUE).model_copy(update={"dispatches": ("d1", "d2")})
        await seed(state, ran)
        found = entries()
        retire(found, core_actor(when=at(1)), "c1", "closed in code")
        await apply(worker, state, 1, [found["c1"]])
        assert await state.get(SPACE, worker_record_key(ISSUE)) is None
        node = await node_of(state, ISSUE)
        assert node is not None
        links = {(link.kind, link.to) for link in node.links}
        assert ("about", "c1") in links, "linked to the commitment it served"
        assert ("ran", "d1") in links, "linked to its missions"
        assert ("ran", "d2") in links, "linked to every mission it ran"

    asyncio.run(scenario())


def test_a_retirement_owed_while_a_mission_runs_applies_at_its_review() -> None:
    async def scenario() -> None:
        state = store()
        worker = committer(state)
        busy = worker_of(ISSUE, status=WorkerStatus.RUNNING).model_copy(
            update={
                "running": "d1",
                "dispatches": ("d1",),
                "pending": (
                    PendingInput(
                        events=("ev-d2",),
                        decision_id="dec-d2",
                        request={"goal": "also this"},
                        at=NOW + timedelta(minutes=1),
                    ),
                ),
            }
        )
        await seed(state, busy)
        found = entries()
        retire(found, core_actor(when=at(1)), "c1", "closed in code")
        await apply(worker, state, 1, [found["c1"]])
        # Running: nothing changes its transcript — the retirement waits for the review.
        record = await state.get(SPACE, worker_record_key(ISSUE))
        assert record is not None
        waiting = parse_worker(record.value)
        assert waiting.status is WorkerStatus.RUNNING
        assert [owed.reason for owed in waiting.owed] == [OwedReason.RETIRED]
        assert await node_of(state, ISSUE) is None

        settled = await settle(
            state,
            SPACE,
            ISSUE,
            "d1",
            result("d1"),
            judge(result("d1"), skipped=None, changed=("c1",)),
            decision_id="rev-d1",
            version=await state.version(SPACE),
            entries=entries(),
            thresholds={},
            labeller=LABELLER,
            next_dispatch_id="next",
            at=NOW + timedelta(minutes=30),
            compact_factor=2.0,
            compact_floor=COMPACT_FLOOR,
        )
        assert settled is not None
        assert settled.request is None, "a retiring Worker starts no next mission"
        assert settled.applied == ("retired",)
        await write(state, settled.deltas)
        assert await state.get(SPACE, worker_record_key(ISSUE)) is None
        node = await node_of(state, ISSUE)
        assert node is not None
        assert node.refs["status"] == "retired"
        assert "accepted" in node.refs["verdicts"], "the review's verdict is on the node"
        wake = await state.get(SPACE, "surface/wake/rev-d1")
        assert wake is not None, "the pending input goes back to the Commander as a wake"
        assert wake.value["refs"] == ["dec-d2"]
        stats = await state.get(SPACE, STATS_KEY)
        assert stats is not None
        assert stats.value[RETIRED] == {(NOW + timedelta(minutes=30)).date().isoformat(): 1}

    asyncio.run(scenario())


# ---------------------------------------------------------------- the track


async def _seed_two(state: InMemoryStateStore) -> WorkerRecord:
    """The ISSUE Worker (watermark 0) and a staying one past it, so a prune is observable."""
    staying = worker_of("code://x/staying").model_copy(update={"watermark": 99})
    await seed(state, worker_of(ISSUE))
    await seed(state, staying)
    return staying


def test_a_retired_worker_no_longer_holds_the_delta_track_back() -> None:
    async def scenario() -> None:
        state = store()
        worker = committer(state)
        staying = await _seed_two(state)
        found = entries()
        first = await apply(worker, state, 1, [found["c1"]])
        assert await state.get(SPACE, track_key(first)) is not None
        assert first <= staying.watermark
        # The same commit that retires the entry retires the Worker, so the track prunes past
        # the record the Worker's watermark used to hold.
        retire(found, core_actor(when=at(1)), "c1", "closed in code")
        await apply(worker, state, 2, [found["c1"]])
        gone = await state.get(SPACE, track_key(first))
        assert gone is None, "the retired Worker holds nothing back"

    asyncio.run(scenario())


def test_an_archived_worker_no_longer_holds_the_delta_track_back() -> None:
    async def scenario() -> None:
        state = store()
        worker = committer(state)
        staying = await _seed_two(state)
        found = entries()
        first = await apply(worker, state, 1, [found["c1"]])
        assert first <= staying.watermark
        deltas = await archive(state, SPACE, worker_of(ISSUE), at=NOW, entries=found)
        decision = ActivationDecision(
            decision_id="01JDECISION000000000000002",
            kind=DecisionKind.UPDATE_STATE,
            rationale="archive",
            basis=(BasisRef("trigger", "t2"),),
            deltas=tuple(deltas),
            expected_version=await state.version(SPACE),
        )
        await worker.apply(SPACE, decision, trigger="t2")
        assert await state.get(SPACE, worker_record_key(ISSUE)) is None
        gone = await state.get(SPACE, track_key(first))
        assert gone is None, "an archived Worker holds nothing back"

    asyncio.run(scenario())


# ---------------------------------------------------------------- the idle timer


def test_a_commit_that_gives_a_worker_a_new_input_re_arms_its_idle_timer() -> None:
    async def scenario() -> None:
        state = store()
        worker = committer(state)
        older = worker_of(ISSUE).model_copy(update={"last_input_at": NOW - timedelta(days=30)})
        await seed(state, older)
        fresh = older.model_copy(update={"last_input_at": NOW})
        decision = ActivationDecision(
            decision_id="01JDECISION000000000000001",
            kind=DecisionKind.UPDATE_STATE,
            rationale="an input",
            basis=(BasisRef("trigger", "t1"),),
            deltas=(worker_delta(fresh),),
            expected_version=await state.version(SPACE),
        )
        await worker.apply(SPACE, decision, trigger="t1")
        timer = await state.get(SPACE, timer_key(idle_timer_id(ISSUE)))
        assert timer is not None
        assert timer.value["status"] == "pending"
        assert timer.value["payload"]["kind"] == WORKER_IDLE
        assert datetime.fromisoformat(str(timer.value["due_at"])) == NOW + IDLE_AFTER
        # A commit that writes no new input (the review) leaves the timer alone.
        again = ActivationDecision(
            decision_id="01JDECISION000000000000002",
            kind=DecisionKind.UPDATE_STATE,
            rationale="no input",
            basis=(BasisRef("trigger", "t2"),),
            deltas=(worker_delta(fresh.model_copy(update={"rejected_in_row": 1})),),
            expected_version=await state.version(SPACE),
        )
        await worker.apply(SPACE, again, trigger="t2")
        after = await state.get(SPACE, timer_key(idle_timer_id(ISSUE)))
        assert after is not None
        assert after.value["due_at"] == timer.value["due_at"]

    asyncio.run(scenario())


async def _fire_idle_timer(built: Any, key: str, *, version: int) -> Any:
    record = await built.state.get(SPACE, timer_key(idle_timer_id(key)))
    assert record is not None
    trigger = TimerTrigger(
        space=SPACE,
        timer_id=idle_timer_id(key),
        fired_at=runtime.utcnow(),
        payload={
            "kind": WORKER_IDLE,
            "key": key,
            "timer_key": record.key,
            "timer_version": version,
        },
    )
    return await built.core.handle(trigger, BACKGROUND)


@pytest.mark.anyio
async def test_the_idle_timer_archives_an_overdue_worker_exactly_once(tmp_path: Path) -> None:
    """Timer reconciliation after a restart archives overdue Workers exactly once."""
    built = runtime.build_runtime(tmp_path, workers=True)
    overdue = worker_of(ISSUE).model_copy(update={"last_input_at": NOW - timedelta(days=30)})
    await seed(built.state, overdue)
    armed = idle_timer_delta(ISSUE, overdue.last_input_at + IDLE_AFTER)
    await built.state.commit(
        SPACE,
        (StateChange(armed.key, armed.value),),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )
    try:
        record = await built.state.get(SPACE, timer_key(idle_timer_id(ISSUE)))
        assert record is not None
        handled = await _fire_idle_timer(built, ISSUE, version=record.version)
        assert "archived" in handled.decision.rationale
        assert await built.state.get(SPACE, worker_record_key(ISSUE)) is None
        node = await node_of(built.state, ISSUE)
        assert node is not None
        assert node.refs["status"] == "archived"
        revived = parse_worker(json.loads(str(node.refs["record"])))
        assert revived.key == ISSUE
        stats = await built.state.get(SPACE, STATS_KEY)
        assert stats is not None
        assert sum(stats.value[ARCHIVED].values()) == 1
        # The fire is settled: firing the same timer again does nothing.
        timer = await built.state.get(SPACE, timer_key(idle_timer_id(ISSUE)))
        assert timer is not None
        assert timer.value["status"] == "completed"
        again = await _fire_idle_timer(built, ISSUE, version=record.version)
        assert again.decision.kind.value == "noop"
        stats = await built.state.get(SPACE, STATS_KEY)
        assert stats is not None
        assert sum(stats.value[ARCHIVED].values()) == 1, "archived exactly once"
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_running_worker_is_never_archived_by_its_idle_timer(tmp_path: Path) -> None:
    built = runtime.build_runtime(tmp_path, workers=True)
    busy = worker_of(ISSUE, status=WorkerStatus.RUNNING).model_copy(
        update={"last_input_at": NOW - timedelta(days=30)}
    )
    await seed(built.state, busy)
    armed = idle_timer_delta(ISSUE, busy.last_input_at + IDLE_AFTER)
    await built.state.commit(
        SPACE,
        (StateChange(armed.key, armed.value),),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )
    try:
        record = await built.state.get(SPACE, timer_key(idle_timer_id(ISSUE)))
        assert record is not None
        handled = await _fire_idle_timer(built, ISSUE, version=record.version)
        assert "re-armed" in handled.decision.rationale
        after = await built.state.get(SPACE, worker_record_key(ISSUE))
        assert after is not None
        assert parse_worker(after.value).status is WorkerStatus.RUNNING
        assert await node_of(built.state, ISSUE) is None
        timer = await built.state.get(SPACE, timer_key(idle_timer_id(ISSUE)))
        assert timer is not None
        assert timer.value["status"] == "pending"
    finally:
        await built.runtime.stop()


# ---------------------------------------------------------------- revival


async def _archived(state: InMemoryStateStore, key: str) -> None:
    """Seed ``key``'s Worker, then archive it as the idle timer would (#917)."""
    await seed(state, worker_of(key))
    deltas = await archive(state, SPACE, worker_of(key), at=NOW, entries=entries())
    await write(state, deltas)


def test_an_archived_worker_is_revived_by_its_exact_key_and_compacted_in_the_partition() -> None:
    async def scenario() -> None:
        state = store()
        await _archived(state, ISSUE)
        assert await state.get(SPACE, worker_record_key(ISSUE)) is None
        found = await routed(state, request(), "d2")
        assert found.rule == "app_id"
        assert found.run
        record = await state.get(SPACE, worker_record_key(ISSUE))
        assert record is not None
        worker = parse_worker(record.value)
        assert worker.running == "d2"
        assert len(worker.transcript) == 1, "compacted onto a new base before its next input"
        stats = await state.get(SPACE, STATS_KEY)
        assert stats is not None
        assert stats.value["compactions"] == {OwedReason.REVIVAL.value: 1}
        # The node stays as history.
        node = await node_of(state, ISSUE)
        assert node is not None
        assert node.refs["status"] == "archived"

    asyncio.run(scenario())


def test_an_archived_worker_reviving_into_another_partition_is_reset() -> None:
    async def scenario() -> None:
        state = store()
        await _archived(state, ISSUE)
        wider = replace(request(), sensitivity=frozenset({"general", "health"}))
        found = await routed(state, wider, "d2")
        assert found.run
        record = await state.get(SPACE, worker_record_key(ISSUE))
        assert record is not None
        worker = parse_worker(record.value)
        assert "health" in {label.value for label in worker.partition.labels}
        assert len(worker.transcript) == 1
        stats = await state.get(SPACE, STATS_KEY)
        assert stats is not None
        assert stats.value["resets"] == {OwedReason.PARTITION.value: 1}

    asyncio.run(scenario())


# ---------------------------------------------------------------- the cap


def test_over_the_cap_the_longest_idle_worker_goes_then_the_fewest_missions() -> None:
    async def scenario() -> None:
        state = store()
        stale_many = worker_of("code://x/stale-many").model_copy(
            update={"last_input_at": NOW - timedelta(days=9), "missions": 5}
        )
        stale_few = worker_of("code://x/stale-few").model_copy(
            update={"last_input_at": NOW - timedelta(days=9), "missions": 1}
        )
        recent = worker_of("code://x/recent").model_copy(
            update={"last_input_at": NOW - timedelta(days=1), "missions": 9}
        )
        busy = worker_of(ISSUE, status=WorkerStatus.RUNNING)
        for worker in (stale_many, stale_few, recent, busy):
            await seed(state, worker)
        # Four live; the cap is four, so the commit that brings a fifth archives the longest
        # idle one, ties broken by fewest missions — never a running or pending Worker.
        found = await routed(state, request(work="code://x/new"), "d1", cap=4)
        assert found.run
        assert await state.get(SPACE, worker_record_key("code://x/stale-few")) is None, (
            "fewest missions breaks the idle tie"
        )
        for key in ("code://x/stale-many", "code://x/recent", ISSUE):
            assert await state.get(SPACE, worker_record_key(key)) is not None, "never a busy one"
        node = await node_of(state, "code://x/stale-few")
        assert node is not None
        assert node.refs["status"] == "archived"
        stats = await state.get(SPACE, STATS_KEY)
        assert stats is not None
        assert stats.value[ARCHIVED] == {NOW.date().isoformat(): 1}
        # The new Worker is live, not refused.
        assert await state.get(SPACE, worker_record_key("code://x/new")) is not None

    asyncio.run(scenario())


# ---------------------------------------------------------------- review fixes


def test_a_prior_stats_delta_is_folded_in_without_counting_the_stored_counts_twice() -> None:
    from collections import Counter

    from ppma.core.workers.stats import counted

    async def scenario() -> None:
        state = store()
        stored = Delta(key=STATS_KEY, value={"resets": {"partition": 3}})
        await write(state, [stored])
        prior = await counted(state, SPACE, resets=Counter((OwedReason.PARTITION,)))
        merged = await counted(state, SPACE, archived=Counter({"2026-10-21": 1}), prior=prior)
        assert merged is not None
        assert merged.value is not None
        assert merged.value["resets"] == {"partition": 4}
        assert merged.value[ARCHIVED] == {"2026-10-21": 1}

    asyncio.run(scenario())


def test_a_retirement_wake_joins_the_closing_decisions_own_wake() -> None:
    async def scenario() -> None:
        state = store()
        worker = committer(state)
        busy = worker_of(ISSUE).model_copy(
            update={
                "pending": (
                    PendingInput(events=("e2",), decision_id="dec-d2", request={}, at=NOW),
                ),
            }
        )
        await seed(state, busy)
        found = entries()
        retire(found, core_actor(when=at(1)), "c1", "closed in code")
        decision_id = "01JDECISION000000000000009"
        own = Delta(
            key=f"surface/wake/{decision_id}",
            value={"kinds": ["surface_change"], "refs": ["c1"], "at": NOW.isoformat()},
        )
        decision = ActivationDecision(
            decision_id=decision_id,
            kind=DecisionKind.UPDATE_STATE,
            rationale="closed",
            basis=(BasisRef("trigger", "t9"),),
            deltas=(Delta(key=f"{ENTRIES}c1", value=found["c1"].model_dump(mode="json")), own),
            expected_version=await state.version(SPACE),
        )
        await worker.apply(SPACE, decision, trigger="t9")
        wake = await state.get(SPACE, own.key)
        assert wake is not None
        assert set(wake.value["kinds"]) == {"surface_change", "worker_retired"}
        assert set(wake.value["refs"]) == {"c1", "dec-d2"}

    asyncio.run(scenario())


def test_a_closing_commit_retires_a_worker_as_that_same_commit_leaves_it() -> None:
    async def scenario() -> None:
        state = store()
        worker = committer(state)
        await seed(state, worker_of(ISSUE))
        found = entries()
        retire(found, core_actor(when=at(1)), "c1", "closed in code")
        written = worker_of(ISSUE).model_copy(update={"missions": 5, "dispatches": ("d9",)})
        decision = ActivationDecision(
            decision_id="01JDECISION000000000000010",
            kind=DecisionKind.UPDATE_STATE,
            rationale="closed",
            basis=(BasisRef("trigger", "t10"),),
            deltas=(
                Delta(key=f"{ENTRIES}c1", value=found["c1"].model_dump(mode="json")),
                worker_delta(written),
            ),
            expected_version=await state.version(SPACE),
        )
        await worker.apply(SPACE, decision, trigger="t10")
        assert await state.get(SPACE, worker_record_key(ISSUE)) is None
        node = await node_of(state, ISSUE)
        assert node is not None
        assert ("ran", "d9") in {(link.kind, link.to) for link in node.links}

    asyncio.run(scenario())


def test_a_commit_that_writes_and_retires_a_worker_arms_no_idle_timer() -> None:
    async def scenario() -> None:
        state = store()
        worker = committer(state)
        found = entries()
        retire(found, core_actor(when=at(1)), "c1", "closed in code")
        decision = ActivationDecision(
            decision_id="01JDECISION000000000000011",
            kind=DecisionKind.UPDATE_STATE,
            rationale="created and closed",
            basis=(BasisRef("trigger", "t11"),),
            deltas=(
                Delta(key=f"{ENTRIES}c1", value=found["c1"].model_dump(mode="json")),
                worker_delta(worker_of(ISSUE)),
            ),
            expected_version=await state.version(SPACE),
        )
        await worker.apply(SPACE, decision, trigger="t11")
        assert await state.get(SPACE, worker_record_key(ISSUE)) is None
        assert await state.get(SPACE, timer_key(idle_timer_id(ISSUE))) is None

    asyncio.run(scenario())


def test_a_corrupt_stored_worker_does_not_abort_a_commit_that_writes_it() -> None:
    async def scenario() -> None:
        state = store()
        worker = committer(state)
        await write(state, [Delta(key=worker_record_key(ISSUE), value={"key": ISSUE})])
        decision = ActivationDecision(
            decision_id="01JDECISION000000000000012",
            kind=DecisionKind.UPDATE_STATE,
            rationale="rewrite",
            basis=(BasisRef("trigger", "t12"),),
            deltas=(worker_delta(worker_of(ISSUE)),),
            expected_version=await state.version(SPACE),
        )
        await worker.apply(SPACE, decision, trigger="t12")
        assert await state.get(SPACE, timer_key(idle_timer_id(ISSUE))) is not None

    asyncio.run(scenario())


@pytest.mark.anyio
async def test_an_idle_timer_on_a_corrupt_worker_record_is_discarded(tmp_path: Path) -> None:
    built = runtime.build_runtime(tmp_path, workers=True)
    armed = idle_timer_delta(ISSUE, NOW - timedelta(days=1))
    await built.state.commit(
        SPACE,
        (
            StateChange(worker_record_key(ISSUE), {"key": ISSUE}),
            StateChange(armed.key, armed.value),
        ),
        CommitProvenance(actor="test", trigger="seed", decision_id=None, basis=(), at=NOW),
    )
    try:
        record = await built.state.get(SPACE, timer_key(idle_timer_id(ISSUE)))
        assert record is not None
        handled = await _fire_idle_timer(built, ISSUE, version=record.version)
        assert "no longer live" in handled.decision.rationale
        timer = await built.state.get(SPACE, timer_key(idle_timer_id(ISSUE)))
        assert timer is not None
        assert timer.value["status"] == "discarded"
    finally:
        await built.runtime.stop()


def test_a_lowered_cap_archives_down_to_it_never_a_busy_worker() -> None:
    async def scenario() -> None:
        state = store()
        olds = [
            worker_of(f"code://x/old{i}").model_copy(
                update={"last_input_at": NOW - timedelta(days=9 - i)}
            )
            for i in range(3)
        ]
        for worker in (*olds, worker_of(ISSUE, status=WorkerStatus.RUNNING)):
            await seed(state, worker)
        await routed(state, request(work="code://x/new"), "d1", cap=2)
        for old in olds:
            assert await state.get(SPACE, worker_record_key(old.key)) is None
        assert await state.get(SPACE, worker_record_key(ISSUE)) is not None
        assert await state.get(SPACE, worker_record_key("code://x/new")) is not None
        stats = await state.get(SPACE, STATS_KEY)
        assert stats is not None
        assert stats.value[ARCHIVED] == {NOW.date().isoformat(): 3}

    asyncio.run(scenario())


@pytest.mark.anyio
async def test_the_idle_archive_writes_its_fired_timer_once(tmp_path: Path) -> None:
    built = runtime.build_runtime(tmp_path, workers=True)
    overdue = worker_of(ISSUE).model_copy(update={"last_input_at": NOW - timedelta(days=30)})
    await seed(built.state, overdue)
    armed = idle_timer_delta(ISSUE, overdue.last_input_at + IDLE_AFTER)
    await write(built.state, [armed])
    try:
        record = await built.state.get(SPACE, timer_key(idle_timer_id(ISSUE)))
        assert record is not None
        handled = await _fire_idle_timer(built, ISSUE, version=record.version)
        keys = [delta.key for delta in handled.decision.deltas]
        assert keys.count(record.key) == 1
        timer = await built.state.get(SPACE, record.key)
        assert timer is not None
        assert timer.value["status"] == "completed"
    finally:
        await built.runtime.stop()


@pytest.mark.anyio
async def test_a_mission_report_on_a_corrupt_worker_record_is_not_reviewed(tmp_path: Path) -> None:
    from ppma.core import records
    from ppma.core.triggers import DispatchResultTrigger

    built = runtime.build_runtime(tmp_path, workers=True)
    await write(
        built.state,
        [
            Delta(key=worker_record_key(ISSUE), value={"key": ISSUE}),
            Delta(
                key=records.dispatch_key("d1"),
                value={
                    "status": "reviewing",
                    "title": "Fix",
                    **records.dispatch_request_fields(request()),
                },
            ),
        ],
    )
    try:
        trigger = DispatchResultTrigger(
            space=SPACE, dispatch_id="d1", decision_id="dec", result=result("d1")
        )
        handled = await built.core.handle(trigger, BACKGROUND)
        assert handled.decision.dispatch is None
        stored = await built.state.get(SPACE, worker_record_key(ISSUE))
        assert stored is not None
        assert stored.value == {"key": ISSUE}
    finally:
        await built.runtime.stop()


def test_one_commit_retiring_two_workers_hands_back_every_pending_input() -> None:
    async def scenario() -> None:
        state = store()
        worker = committer(state)
        for key, decision in ((ISSUE, "dec-a"), (entry_key("c1"), "dec-b")):
            await seed(
                state,
                worker_of(key).model_copy(
                    update={
                        "pending": (
                            PendingInput(events=(), decision_id=decision, request={}, at=NOW),
                        )
                    }
                ),
            )
        found = entries()
        retire(found, core_actor(when=at(1)), "c1", "closed in code")
        n = await apply(worker, state, 13, [found["c1"]])
        assert n
        wake = await state.get(SPACE, "surface/wake/01JDECISION000000000000013")
        assert wake is not None
        assert set(wake.value["refs"]) == {"dec-a", "dec-b"}

    asyncio.run(scenario())
