"""After a mission's review: what its Worker owes, then the next mission (ADR-0041 point 8).

:func:`settle` reads the Worker at the review's version. Only the Worker running that very
dispatch is touched. The review is appended to the transcript the mission ran on first; then, in
the ADR's order, an owed retirement wins (applied by the lifecycle, #917), else one reset if any
is owed, else one compaction if owed; then, if inputs are pending, one next mission starts with
each of them appended in ledger order, the newest as its input.

A reset's target partition is not stored: it is the next pending dispatch's, or the Worker's own
when nothing waits. A pending dispatch in another partition is itself a reset reason.
"""

from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from ppma.core import records
from ppma.core.decisions import Delta, DispatchRequest
from ppma.core.flow.labels import Labeller
from ppma.core.surface import Entries
from ppma.core.workers.compact import compacted, due, repartition, reset, reset_reason
from ppma.core.workers.keys import parse_worker, worker_delta, worker_record_key
from ppma.core.workers.lifecycle import retire
from ppma.core.workers.model import OwedReason, PendingInput, WorkerStatus
from ppma.core.workers.review import Review, reviewed
from ppma.core.workers.route import (
    begin,
    bound_of,
    partition_for,
    preference,
    prepared,
    render_base,
    render_input,
)
from ppma.core.workers.stats import counted
from ppma.hyper_agent.ports.harness import DispatchResult
from ppma.storage.ports.read import StateReader


@dataclass(frozen=True, slots=True)
class Settled:
    """The review's Worker changes, and the next mission it starts, if any."""

    key: str
    deltas: tuple[Delta, ...]
    applied: tuple[str, ...] = ()
    """What was applied, for the decision's rationale: ``reset (drift)``, ``compacted (size)``."""
    request: DispatchRequest | None = None
    """The next mission, run on this Worker."""
    decisions: tuple[str, ...] = ()
    """The decisions whose pending inputs the next mission serves."""


def _union(requests: Sequence[DispatchRequest]) -> frozenset[str] | None:
    labels: frozenset[str] = frozenset()
    for request in requests:
        if request.sensitivity is None:
            return None
        labels |= request.sensitivity
    return labels


def merged(
    pending: Sequence[PendingInput],
) -> tuple[list[DispatchRequest], DispatchRequest | None]:
    """The pending dispatches in ledger order, and the one mission that serves them all.

    The newest dispatch, with every dispatch's entries, sources and tools: its labels are every
    label any of them carries (``None``, every sensitive label, if one is unstamped). An input
    that no longer parses is dropped; with none left there is no next mission."""
    ordered = sorted(pending, key=lambda item: item.at)
    requests = [request for item in ordered if (request := records.dispatch_request(item.request))]
    if not requests:
        return [], None
    return requests, replace(
        requests[-1],
        sources=tuple(dict.fromkeys(s for request in requests for s in request.sources)),
        flow_sources=tuple(dict.fromkeys(s for r in requests for s in r.flow_sources)),
        tool_scope=tuple(sorted({t for request in requests for t in request.tool_scope})),
        sensitivity=_union(requests),
    )


def _named(verb: str, reasons: Sequence[OwedReason]) -> str:
    return f"{verb} ({', '.join(sorted({reason.value for reason in reasons}))})"


async def settle(
    state: StateReader,
    space: str,
    key: str,
    dispatch_id: str,
    result: DispatchResult,
    review: Review,
    *,
    decision_id: str,
    version: int,
    entries: Entries,
    thresholds: Mapping[str, float],
    labeller: Labeller,
    next_dispatch_id: str,
    at: datetime,
    compact_factor: float,
    compact_floor: int,
) -> Settled | None:
    """The Worker changes of ``dispatch_id``'s review; ``None`` if no Worker runs it.

    ``decision_id`` is the review's own decision: an owed retirement's pending inputs go back to
    the Commander as its wake."""
    record = await state.get(space, worker_record_key(key))
    if record is None:
        return None
    worker = parse_worker(record.value)
    if worker.running != dispatch_id:
        return None
    pending = worker.pending
    worker = reviewed(
        worker,
        result,
        review,
        version=version,
        at=at,
        compact_factor=compact_factor,
        compact_floor=compact_floor,
    )
    dispatch = await state.get(space, records.dispatch_key(dispatch_id))
    task_id = dispatch.value.get("mission_task_id") if dispatch else None
    task = await state.get(space, "mission_tasks/" + str(task_id)) if task_id else None
    if task and task.value.get("lifecycle") in ("pausing", "paused", "revoked"):
        # Keep the reviewed checkpoint and pending work without undoing an owner stop.
        return Settled(key=key, deltas=(worker_delta(worker),))
    # What the roster actually ran is written back to the partition (ADR-0041 point 7): a
    # different engine, model or trust generation than the stored one resets the Worker. The
    # partition's first real engine is filled in, never a reset.
    rebuilt, repartition_reason = repartition(
        worker.partition,
        engine=result.engine,
        model=result.model,
        trust_generation=result.trust_generation,
    )
    worker = worker.model_copy(update={"partition": rebuilt})
    owed = due(worker.owed)
    if owed.retire:
        # The retirement that fell due while the mission ran: the Worker leaves the live set in
        # this, the review's commit, with the review on its transcript (#917). Nothing else
        # applies to a Worker that is going, and its pending inputs go back to the Commander.
        deltas = await retire(state, space, worker, at=at, decision_id=decision_id, entries=entries)
        counted_delta = await counted(state, space, retired=Counter({at.date().isoformat(): 1}))
        if counted_delta is not None:
            deltas.append(counted_delta)
        return Settled(key=key, deltas=tuple(deltas), applied=("retired",))
    requests: list[DispatchRequest] = []
    run: DispatchRequest | None = None
    if pending:
        requests, run = merged(pending)
    partition = (
        partition_for(space, run, preferred=worker.partition)
        if run is not None
        else worker.partition
    )
    resets = list(owed.resets)
    if repartition_reason is not None:
        resets.append(repartition_reason)
    if partition != worker.partition:
        resets.append(reset_reason(worker.partition, partition))
    bound = [e for e in run.sources if e in entries] if run is not None else bound_of(entries, key)
    applied: list[str] = []
    stats: Delta | None = None
    if resets or owed.compactions:
        base = render_base(entries, thresholds, labeller, partition, bound, version=version)
        if resets:
            worker = reset(worker, partition, base, resets, version=version)
            applied.append(_named("reset", resets))
            if owed.compactions:
                applied.append(_named("compaction folded in", owed.compactions))
            # A reset is a compaction too: every owed reason is counted (#962 F2).
            stats = await counted(
                state, space, resets=Counter(resets), compactions=Counter(owed.compactions)
            )
        else:
            worker = compacted(worker, base, version=version)
            applied.append(_named("compacted", owed.compactions))
            stats = await counted(state, space, compactions=Counter(owed.compactions))
    worker = worker.model_copy(update={"owed": (), "pending": (), "status": WorkerStatus.IDLE})
    if run is None:
        done = (worker_delta(worker), *((stats,) if stats is not None else ()))
        return Settled(key=key, deltas=done, applied=tuple(applied))
    worker, grown = await prepared(
        state,
        space,
        worker,
        partition,
        version=version,
        entries=entries,
        thresholds=thresholds,
        labeller=labeller,
        bound=bound,
        compact_factor=compact_factor,
        compact_floor=compact_floor,
    )
    if grown is not None:
        # A reset or compaction already applied above leaves nothing for ``prepared`` to do.
        stats = grown
        applied.append(_named("compacted", (OwedReason.SIZE,)))
    started = begin(
        worker,
        requests[-1],
        inputs=[render_input(request) for request in requests[:-1]],
        dispatch_id=next_dispatch_id,
        version=version,
        at=at,
    )
    preferred_engine, preferred_generation = preference(partition)
    return Settled(
        key=key,
        deltas=(worker_delta(started), *((stats,) if stats is not None else ())),
        applied=tuple(applied),
        request=replace(
            run,
            work=key,
            preferred_engine=preferred_engine,
            preferred_trust_generation=preferred_generation,
        ),
        decisions=tuple(
            dict.fromkeys(item.decision_id for item in sorted(pending, key=lambda p: p.at))
        ),
    )
