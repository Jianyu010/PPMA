"""Which Worker a dispatch runs on, and what that changes on it (ADR-0041 points 2, 4, 5, 8).

Deterministic Core code, no model asked (ADR-0029 point 4). When the Commander decides a
DISPATCH, :func:`route` reads the space at the decision's version and returns the Worker record
changes to commit with it:

1. **Exact work ID.** The dispatch's ``work`` key names a live Worker in the same partition: it
   is used. One in another partition is reset into the dispatch's partition (point 7), its note
   kept only where the reset's reason and the new labels allow it. An archived Worker with the
   key is revived: compacted (point 6), or reset into this partition when its stored one
   differs (point 7); a retired one never revives.
2. **A unique link.** Otherwise, if the dispatch's bound and waking entries, one link out, reach
   exactly one live Worker in the dispatch's partition, it is used. Two or more, or one in
   another partition, is a conflict: fresh. A link never creates or rebuilds a Worker.
3. **Fresh.** Otherwise a dispatch with a work key creates a Worker; one without stays one-shot.

A Worker runs one mission at a time: a dispatch routed to a running Worker is committed as a
pending input instead of a second mission, and a reset its partition asks for is owed until the
running mission's review (point 8). An idle Worker gets every track delta since its watermark
that its partition's labels cover, each its own message; one they do not cover is withheld, and
the watermark moves past both. A transcript that passes the size threshold is compacted before
the mission starts (point 6). The dispatch's own input is kept on the record (``current``) and
joins the transcript at the mission's review, after the transcript the mission replays. A
commit that brings a Worker live past the space's cap archives the longest idle one, ties by
fewest missions, in the same commit (point 8, #917).
"""

from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

from pydantic import ValidationError

from ppma.core import records
from ppma.core.decisions import Delta, DispatchRequest
from ppma.core.flow.labels import Labeller, entry_sources
from ppma.core.surface import Entries
from ppma.core.surface.entry import Entry, EventSource, LinkKind
from ppma.core.surface.identity import WORK_FIELD
from ppma.core.surface.render import estimate_tokens, render_surface, split
from ppma.core.workers.compact import (
    ENGINE,
    compacted,
    covered,
    over_threshold,
    reset,
    reset_reason,
)
from ppma.core.workers.keys import (
    LIVE_PREFIX,
    TRACK_PREFIX,
    entry_key,
    parse_worker,
    track_sequence,
    worker_delta,
)
from ppma.core.workers.lifecycle import archive, evictable, revive
from ppma.core.workers.model import (
    MessageKind,
    Owed,
    OwedReason,
    Partition,
    PendingInput,
    TranscriptMessage,
    WorkerRecord,
    WorkerStatus,
)
from ppma.core.workers.settings import CAP, COMPACT_FACTOR, COMPACT_FLOOR
from ppma.core.workers.stats import STATS_KEY, counted
from ppma.storage.ports.read import StateReader
from ppma_contracts.flow import Sensitivity

SCOPE_FACTOR = 2
"""The whole external surface is the base when it is within this factor of the scoped set."""

ALL_LABELS = tuple(label for label in Sensitivity if label is not Sensitivity.GENERAL)
"""What an unstamped dispatch counts as: every sensitive label (ADR-0033)."""

type Rule = Literal["app_id", "link", "fresh", "conflict"]


@dataclass(frozen=True, slots=True)
class Routed:
    """What a dispatch does to the Workers: the record changes, and whether a mission starts."""

    rule: Rule
    key: str | None
    """The Worker the dispatch runs on, or waits for; ``None``: a one-shot mission."""
    deltas: tuple[Delta, ...] = ()
    run: bool = True
    """``False``: the Worker is busy, the input waits on it, and no mission starts now."""
    request: DispatchRequest | None = None
    """The dispatch as it runs, its ``work`` set to the Worker it runs on."""
    waiting_for: str | None = None
    """The recorded dispatch whose execution/review keeps this input queued."""


def partition_for(
    space: str, request: DispatchRequest, preferred: Partition | None = None
) -> Partition:
    """The partition a dispatch runs in: its space, labels and tool scope.

    ``preferred`` is the Worker's own partition when the dispatch is routed to one: its engine,
    model and trust generation carry over as the preference the roster may keep, so an unchanged
    engine compares equal and does not reset (ADR-0041 point 7, #1006). A new Worker gets the
    placeholder engine, filled in by its first mission's review.
    """
    return Partition(
        space=space,
        labels=_request_labels(request),
        engine=preferred.engine if preferred is not None else ENGINE,
        model=preferred.model if preferred is not None else None,
        tool_scope=tuple(sorted(request.tool_scope)),
        trust_generation=preferred.trust_generation if preferred is not None else 0,
    )


def same_scope(one: Partition, other: Partition) -> bool:
    """Whether two partitions name the same space, labels and tool scope, ignoring the engine.

    Routing matches a Worker to a dispatch before the roster has picked an engine: the engine,
    model and trust generation are a preference, not part of what the dispatch asks for.
    """
    return (one.space, one.labels, one.tool_scope) == (
        other.space,
        other.labels,
        other.tool_scope,
    )


def preference(partition: Partition) -> tuple[str | None, int | None]:
    """The opaque engine identity and trust generation to hand the roster (point 7).

    Both are ``None`` for the placeholder: no mission has run on this partition yet. The
    generation travels beside the engine, never inside it, so the Core can report a re-pin of
    the same engine as ``trust`` and a switch of engine as ``model`` (#1054).
    """
    if partition.engine == ENGINE:
        return None, None
    return partition.engine, partition.trust_generation


def _labels(labeller: Labeller, sources: Iterable[EventSource]) -> tuple[Sensitivity, ...]:
    return tuple(Sensitivity(label) for label in labeller.sensitivity(sources))


def _neighbours(entries: Entries, ids: Iterable[str], *, routing: bool = False) -> set[str]:
    """``ids`` plus every entry one link away, in either direction."""
    start = {entry_id for entry_id in ids if entry_id in entries}
    found = set(start)
    for entry_id in start:
        found.update(
            link.to
            for link in entries[entry_id].links
            if link.to in entries and (not routing or link.kind is LinkKind.ABOUT)
        )
    for entry in entries.values():
        if any(
            link.to in start and (not routing or link.kind is LinkKind.ABOUT)
            for link in entry.links
        ):
            found.add(entry.entry_id)
    return found


def _keys_of(entries: Entries, ids: Iterable[str]) -> set[str]:
    """The Worker keys these entries name: ``entry:<id>`` and a commitment's work URI."""
    keys: set[str] = set()
    for entry_id in ids:
        entry = entries.get(entry_id)
        if entry is None:
            continue
        keys.add(entry_key(entry_id))
        uri = entry.claim.data.get(WORK_FIELD)
        if isinstance(uri, str) and uri.strip():
            keys.add(uri.strip())
    return keys


def bound_of(entries: Entries, key: str) -> list[str]:
    """The entries a Worker's key names, to scope its base when no dispatch names them."""
    return sorted(entry_id for entry_id in entries if key in _keys_of(entries, (entry_id,)))


def render_base(
    entries: Entries,
    thresholds: Mapping[str, float],
    labeller: Labeller,
    partition: Partition,
    bound: Iterable[str],
    *,
    version: int,
) -> TranscriptMessage:
    """The base: the external entries linked to the work plus one hop (point 2).

    The whole external surface when it is small (within ``SCOPE_FACTOR`` of the scoped set).
    An entry whose labels the partition does not cover is left out, never summarised."""
    external, _ = split(entries.values(), thresholds, {})
    on_surface = {entry.entry_id: entry for entry in external}
    scoped = _neighbours(entries, bound) & on_surface.keys()
    chosen = set(on_surface) if len(on_surface) <= SCOPE_FACTOR * max(len(scoped), 1) else scoped
    kept: list[Entry] = []
    sources: set[EventSource] = set()
    for entry_id in sorted(chosen):
        # Nothing traceable counts as every sensitive label (ADR-0033), never as none (#949 F1).
        found = entry_sources(entries, (entry_id,)) or frozenset({EventSource()})
        if covered(_labels(labeller, found), partition):
            kept.append(on_surface[entry_id])
            sources |= found
    text = (
        f"What PPMA holds about this work, as of change #{version} (later messages say what "
        f"changed since):\n{render_surface(kept, {})}"
    )
    return TranscriptMessage(
        kind=MessageKind.BASE,
        text=text,
        sources=tuple(sorted(sources, key=_source_order)),
        labels=_labels(labeller, sources),
    )


def _source_order(source: EventSource) -> tuple[str, str, str]:
    label = source.owner_label.value if source.owner_label is not None else ""
    return (source.app or "", source.type or "", label)


def render_input(request: DispatchRequest) -> TranscriptMessage:
    """The dispatch as a transcript input: what the mission was asked, without ``NOW``."""
    lines = [f"Mission: {request.goal}"]
    lines.extend(f"- done when: {item}" for item in request.completion_criteria)
    lines.extend(f"- context ({item.ref}): {item.content}" for item in request.context)
    if request.deadline is not None:
        lines.append(f"- deadline: {request.deadline.isoformat()}")
    return TranscriptMessage(
        kind=MessageKind.INPUT,
        text="\n".join(lines),
        sources=tuple(sorted(request.flow_sources, key=_source_order)),
        labels=_request_labels(request),
    )


def _request_labels(request: DispatchRequest) -> tuple[Sensitivity, ...]:
    """What the dispatch was cleared for; unstamped counts as every sensitive label (#949 F1)."""
    if request.sensitivity is None:
        return ALL_LABELS
    return tuple(Sensitivity(label) for label in request.sensitivity)


async def _live(state: StateReader, space: str) -> dict[str, WorkerRecord]:
    live: dict[str, WorkerRecord] = {}
    for record in await state.list(space, prefix=LIVE_PREFIX):
        try:
            worker = parse_worker(record.value)
        except ValidationError:
            continue
        live[worker.key] = worker
    return live


async def deltas_since(
    state: StateReader, space: str, after: int, upto: int, labeller: Labeller, partition: Partition
) -> list[TranscriptMessage]:
    """Track deltas in ``(after, upto]`` the partition covers, in sequence order."""
    found: list[tuple[int, TranscriptMessage]] = []
    for record in await state.list(space, prefix=TRACK_PREFIX):
        number = track_sequence(record.key)
        if number is None or not after < number <= upto:
            continue
        sources = [EventSource.model_validate(item) for item in record.value.get("sources", [])]
        labels = _labels(labeller, sources or (EventSource(),))
        if not covered(labels, partition):
            continue
        found.append(
            (
                number,
                TranscriptMessage(
                    kind=MessageKind.DELTA,
                    text=str(record.value["text"]),
                    sequence=number,
                    sources=tuple(sorted(sources, key=_source_order)),
                    labels=labels,
                ),
            )
        )
    return [message for _, message in sorted(found, key=lambda item: item[0])]


def _create(
    key: str,
    partition: Partition,
    base: TranscriptMessage,
    *,
    version: int,
    at: datetime,
) -> WorkerRecord:
    return WorkerRecord(
        key=key,
        partition=partition,
        transcript=(base,),
        base_tokens=estimate_tokens(base.text),
        watermark=version,
        created_at=at,
        last_input_at=at,
    )


def begin(
    worker: WorkerRecord,
    request: DispatchRequest,
    *,
    inputs: Sequence[TranscriptMessage] = (),
    dispatch_id: str,
    version: int,
    at: datetime,
) -> WorkerRecord:
    """``worker`` running ``request``'s mission: ``inputs`` (earlier pending inputs) appended,
    the request's own input kept as ``current`` until the review."""
    return worker.appended(*inputs, at=at).model_copy(
        update={
            "watermark": max(worker.watermark, version),
            "status": WorkerStatus.RUNNING,
            "running": dispatch_id,
            "current": render_input(request),
            "missions": worker.missions + 1,
            "dispatches": (*worker.dispatches, dispatch_id),
        }
    )


async def prepared(
    state: StateReader,
    space: str,
    worker: WorkerRecord,
    partition: Partition,
    *,
    version: int,
    entries: Entries,
    thresholds: Mapping[str, float],
    labeller: Labeller,
    bound: Iterable[str],
    compact_factor: float,
    compact_floor: int,
) -> tuple[WorkerRecord, Delta | None]:
    """An idle ``worker`` ready for an input in ``partition``: reset into it if it differs, else
    every covered delta since its watermark appended, then compacted if that passes the size
    threshold. With it, the stats record counting a reset or compaction, if one was applied."""
    bound = tuple(bound)
    if worker.partition != partition:
        base = render_base(entries, thresholds, labeller, partition, bound, version=version)
        reason = reset_reason(worker.partition, partition)
        stats = await counted(state, space, resets=Counter((reason,)))
        return reset(worker, partition, base, (reason,), version=version), stats
    added = await deltas_since(state, space, worker.watermark, version, labeller, partition)
    grown = worker.appended(*added).model_copy(update={"watermark": max(worker.watermark, version)})
    if over_threshold(grown, compact_factor, compact_floor):
        base = render_base(entries, thresholds, labeller, partition, bound, version=version)
        stats = await counted(state, space, compactions=Counter((OwedReason.SIZE,)))
        return compacted(grown, base, version=version), stats
    return grown, None


async def route(
    state: StateReader,
    space: str,
    request: DispatchRequest,
    *,
    version: int,
    entries: Entries,
    thresholds: Mapping[str, float],
    labeller: Labeller,
    woke: Sequence[str],
    events: Sequence[str],
    decision_id: str,
    dispatch_id: str,
    at: datetime,
    compact_factor: float = COMPACT_FACTOR,
    compact_floor: int = COMPACT_FLOOR,
    cap: int = CAP,
) -> Routed:
    """Route one dispatch at the decision's ``version`` (module docstring), and count its rule
    in ``workers/stats`` in the same commit (ADR-0041 point 10, #918)."""
    routed = await _route(
        state,
        space,
        request,
        version=version,
        entries=entries,
        thresholds=thresholds,
        labeller=labeller,
        woke=woke,
        events=events,
        decision_id=decision_id,
        dispatch_id=dispatch_id,
        at=at,
        compact_factor=compact_factor,
        compact_floor=compact_floor,
        cap=cap,
    )
    prior = next((delta for delta in routed.deltas if delta.key == STATS_KEY), None)
    stats = await counted(state, space, routing=Counter((routed.rule,)), prior=prior)
    assert stats is not None  # a routing count is always something to count
    rest = tuple(delta for delta in routed.deltas if delta.key != STATS_KEY)
    return replace(routed, deltas=(*rest, stats))


async def _route(
    state: StateReader,
    space: str,
    request: DispatchRequest,
    *,
    version: int,
    entries: Entries,
    thresholds: Mapping[str, float],
    labeller: Labeller,
    woke: Sequence[str],
    events: Sequence[str],
    decision_id: str,
    dispatch_id: str,
    at: datetime,
    compact_factor: float = COMPACT_FACTOR,
    compact_floor: int = COMPACT_FLOOR,
    cap: int = CAP,
) -> Routed:
    """Route one dispatch at the decision's ``version`` (module docstring)."""
    scope = partition_for(space, request)
    live = await _live(state, space)
    bound = [entry_id for entry_id in request.sources if entry_id in entries]
    worker: WorkerRecord | None = None
    rule: Rule
    if request.work is not None:
        rule = "app_id"
        worker = live.get(request.work)
        key = request.work
    else:
        # A failure can contradict a broad goal without being the same work. Only ABOUT
        # expresses work affinity; other relations still inform the rendered base.
        reached = (
            _keys_of(entries, _neighbours(entries, (*bound, *woke), routing=True)) & live.keys()
        )
        same = [key for key in reached if same_scope(live[key].partition, scope)]
        if len(reached) == 1 and len(same) == 1:
            rule, key, worker = "link", same[0], live[same[0]]
        else:
            return Routed(rule="conflict" if reached else "fresh", key=None, request=request)
    revived = False
    if worker is None:
        # An archived Worker with the exact key revives (ADR-0041 point 8): compacted into this
        # partition, or reset into it; a retired one never revives. The node stays as history.
        worker = await revive(state, space, key)
        revived = worker is not None
    # The Worker's engine, model and trust generation carry over as the roster's preference
    # (point 7): a dispatch to a new Worker keeps the placeholder, filled in by its first review.
    target = scope if worker is None else partition_for(space, request, preferred=worker.partition)
    preferred_engine, preferred_generation = preference(target)
    running = replace(
        request,
        work=key,
        preferred_engine=preferred_engine,
        preferred_trust_generation=preferred_generation,
    )
    if worker is not None and worker.status is not WorkerStatus.IDLE:
        owed = worker.owed
        if worker.partition != target:
            # Nothing changes a running Worker's transcript: the reset waits for its review.
            owed = (*owed, Owed(reason=reset_reason(worker.partition, target), at=at))
        waiting = worker.model_copy(
            update={
                "status": WorkerStatus.PENDING,
                "pending": (
                    *worker.pending,
                    PendingInput(
                        events=tuple(events),
                        decision_id=decision_id,
                        request=records.dispatch_request_fields(running),
                        at=at,
                    ),
                ),
                "owed": owed,
            }
        )
        return Routed(
            rule=rule,
            key=key,
            deltas=(worker_delta(waiting),),
            run=False,
            waiting_for=worker.running,
        )
    stats: Delta | None = None
    created = False
    if worker is None:
        base = render_base(entries, thresholds, labeller, target, bound, version=version)
        worker = _create(key, target, base, version=version, at=at)
        created = True
    elif revived:
        # A revival is compacted before its next input (ADR-0041 point 6), or reset into this
        # partition when it differs (point 7): its old deltas may already be pruned.
        base = render_base(entries, thresholds, labeller, target, bound, version=version)
        if worker.partition != target:
            reason = reset_reason(worker.partition, target)
            worker = reset(worker, target, base, (reason,), version=version)
            stats = await counted(state, space, resets=Counter((reason,)))
        else:
            worker = compacted(worker, base, version=version)
            stats = await counted(state, space, compactions=Counter((OwedReason.REVIVAL,)))
    else:
        worker, stats = await prepared(
            state,
            space,
            worker,
            target,
            version=version,
            entries=entries,
            thresholds=thresholds,
            labeller=labeller,
            bound=bound,
            compact_factor=compact_factor,
            compact_floor=compact_floor,
        )
    archived: list[Delta] = []
    if created or revived:
        # Over the cap the longest idle go, ties by fewest missions, down to the cap (a lowered
        # cap included, #973 F7) — never a running or pending Worker, never the one this commit
        # brings live (ADR-0041 point 8).
        remaining = {k: w for k, w in live.items() if k != key}
        evicted = 0
        while len(remaining) + 1 > cap:
            victim = evictable(remaining.values(), keep=key)
            if victim is None:
                break
            archived.extend(await archive(state, space, victim, at=at, entries=entries))
            del remaining[victim.key]
            evicted += 1
        if evicted:
            merged = await counted(
                state, space, archived=Counter({at.date().isoformat(): evicted}), prior=stats
            )
            if merged is not None:
                archived.append(merged)
                stats = None  # its counts are folded into the archive's one stats record
    started = begin(worker, request, dispatch_id=dispatch_id, version=version, at=at)
    deltas = (worker_delta(started), *archived, *((stats,) if stats is not None else ()))
    return Routed(rule=rule, key=key, deltas=deltas, request=running)
