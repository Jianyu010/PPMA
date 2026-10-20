"""Which Worker a dispatch runs on, and what that changes on it (ADR-0041 points 2, 4, 5, 8).

Deterministic Core code, no model asked (ADR-0029 point 4). When the Commander decides a
DISPATCH, :func:`route` reads the space at the decision's version and returns the Worker record
changes to commit with it:

1. **Exact work ID.** The dispatch's ``work`` key names a live Worker in the same partition: it
   is used. One in another partition is rebuilt for the dispatch's partition (a reset; the
   handoff note and owed operations arrive with the review step, #916).
2. **A unique link.** Otherwise, if the dispatch's bound and waking entries, one link out, reach
   exactly one live Worker in the dispatch's partition, it is used. Two or more, or one in
   another partition, is a conflict: fresh. A link never creates or rebuilds a Worker.
3. **Fresh.** Otherwise a dispatch with a work key creates a Worker; one without stays one-shot.

A Worker runs one mission at a time: a dispatch routed to a running Worker is committed as a
pending input instead of a second mission. An idle Worker gets every track delta since its
watermark that its partition's labels cover, each its own message; one they do not cover is
withheld, and the watermark moves past both. The dispatch's own input is kept on the record
(``current``) and joins the transcript at the mission's review, after the transcript the
mission replays.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Literal

from pydantic import ValidationError

from ppma.core import records
from ppma.core.decisions import Delta, DispatchRequest
from ppma.core.flow.labels import Labeller, entry_sources
from ppma.core.surface import Entries
from ppma.core.surface.entry import Entry, EventSource
from ppma.core.surface.identity import WORK_FIELD
from ppma.core.surface.render import estimate_tokens, render_surface, split
from ppma.core.workers.keys import (
    LIVE_PREFIX,
    TRACK_PREFIX,
    entry_key,
    parse_worker,
    track_sequence,
    worker_delta,
)
from ppma.core.workers.model import (
    MessageKind,
    Partition,
    PendingInput,
    TranscriptMessage,
    WorkerRecord,
    WorkerStatus,
)
from ppma.storage.ports.read import StateReader
from ppma_contracts.flow import Sensitivity

ENGINE = "roster"
"""The partition's engine: the Core never picks one, HyperAgent's roster does (#855). Pinning the
engine and model a Worker ran on comes with the roster's preference (ADR-0041 point 7)."""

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


def partition_for(space: str, request: DispatchRequest) -> Partition:
    """The partition a dispatch runs in: its space, labels and tool scope."""
    return Partition(
        space=space,
        labels=_request_labels(request),
        engine=ENGINE,
        tool_scope=tuple(sorted(request.tool_scope)),
    )


def _labels(labeller: Labeller, sources: Iterable[EventSource]) -> tuple[Sensitivity, ...]:
    return tuple(Sensitivity(label) for label in labeller.sensitivity(sources))


def _covered(labels: Iterable[Sensitivity], partition: Partition) -> bool:
    allowed = {*partition.labels, Sensitivity.GENERAL}
    return all(label in allowed for label in labels)


def _neighbours(entries: Entries, ids: Iterable[str]) -> set[str]:
    """``ids`` plus every entry one link away, in either direction."""
    start = {entry_id for entry_id in ids if entry_id in entries}
    found = set(start)
    for entry_id in start:
        found.update(link.to for link in entries[entry_id].links if link.to in entries)
    for entry in entries.values():
        if any(link.to in start for link in entry.links):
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
    external, _ = split(entries.values(), thresholds)
    on_surface = {entry.entry_id: entry for entry in external}
    scoped = _neighbours(entries, bound) & on_surface.keys()
    chosen = set(on_surface) if len(on_surface) <= SCOPE_FACTOR * max(len(scoped), 1) else scoped
    kept: list[Entry] = []
    sources: set[EventSource] = set()
    for entry_id in sorted(chosen):
        # Nothing traceable counts as every sensitive label (ADR-0033), never as none (#949 F1).
        found = entry_sources(entries, (entry_id,)) or frozenset({EventSource()})
        if _covered(_labels(labeller, found), partition):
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


async def _deltas_since(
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
        if not _covered(labels, partition):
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
    created_at: datetime | None = None,
    missions: int = 0,
) -> WorkerRecord:
    return WorkerRecord(
        key=key,
        partition=partition,
        transcript=(base,),
        base_tokens=estimate_tokens(base.text),
        watermark=version,
        created_at=created_at or at,
        last_input_at=at,
        missions=missions,
    )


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
) -> Routed:
    """Route one dispatch at the decision's ``version`` (module docstring)."""
    partition = partition_for(space, request)
    live = await _live(state, space)
    bound = [entry_id for entry_id in request.sources if entry_id in entries]
    worker: WorkerRecord | None = None
    rule: Rule
    if request.work is not None:
        rule = "app_id"
        worker = live.get(request.work)
        key = request.work
    else:
        reached = _keys_of(entries, _neighbours(entries, (*bound, *woke))) & live.keys()
        same = [key for key in reached if live[key].partition == partition]
        if len(reached) == 1 and len(same) == 1:
            rule, key, worker = "link", same[0], live[same[0]]
        else:
            return Routed(rule="conflict" if reached else "fresh", key=None, request=request)
    running = replace(request, work=key)
    if worker is not None and worker.status is not WorkerStatus.IDLE:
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
            }
        )
        return Routed(rule=rule, key=key, deltas=(worker_delta(waiting),), run=False)
    if worker is None or worker.partition != partition:
        base = render_base(entries, thresholds, labeller, partition, bound, version=version)
        worker = _create(
            key,
            partition,
            base,
            version=version,
            at=at,
            created_at=worker.created_at if worker is not None else None,
            missions=worker.missions if worker is not None else 0,
        )
        added: list[TranscriptMessage] = []
    else:
        added = await _deltas_since(state, space, worker.watermark, version, labeller, partition)
    started = worker.appended(*added, at=at).model_copy(
        update={
            "watermark": max(worker.watermark, version),
            "status": WorkerStatus.RUNNING,
            "running": dispatch_id,
            "current": render_input(request),
            "missions": worker.missions + 1,
        }
    )
    return Routed(rule=rule, key=key, deltas=(worker_delta(started),), request=running)
