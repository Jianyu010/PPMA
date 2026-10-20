"""The Worker lifecycle: retirement, the idle archive with revival, and the cap (ADR-0041 point 8).

A Worker leaves the live set two ways, and both leave a ``worker`` skeleton node — its key and
status, the handoff note, the verdict texts of its transcript and its partition, and on an
archive the whole record JSON, so an exact key can revive it — while the live record is deleted,
so a gone Worker holds no delta back:

- **retirement**, in the very commit that closes the work (a goal or commitment entry retired or
  reached, or an ``app.holder`` report closing the commitment whose ``work`` URI is the key). A
  running or pending Worker is never touched under its mission: the retirement is owed
  (:class:`Owed`, reason ``retired``) and :func:`ppma.core.workers.settle.settle` applies it at
  the mission's review. A pending input on a retiring Worker goes back to the Commander as an
  ordinary wake;
- **archive**, when no input arrived for the idle timeout (a committed ``worker_idle`` timer,
  reconciled after a restart like any other) or when a commit brings a Worker live past the
  space's cap. A running or pending Worker is never archived; over the cap the longest idle
  goes first, ties by fewest missions.
"""

import json
import logging
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from ppma.core.commander.plan_timers import timer_key, timer_record
from ppma.core.decisions import Delta
from ppma.core.history import ENTRIES
from ppma.core.ingestor.proposal import WakeNote
from ppma.core.ingestor.surfaces import wake_key
from ppma.core.skeleton.links import node_key
from ppma.core.skeleton.nodes import ABOUT, RAN, Node, NodeKind, SkeletonLink, merge
from ppma.core.surface.entry import Entries, Entry
from ppma.core.surface.identity import WORK_FIELD
from ppma.core.workers.keys import (
    ENTRY_SCHEME,
    LIVE_PREFIX,
    entry_key,
    parse_worker,
    work_key,
    worker_delta,
    worker_record_key,
)
from ppma.core.workers.model import MessageKind, Owed, OwedReason, WorkerRecord, WorkerStatus
from ppma.core.workers.settings import WorkerSettings
from ppma.core.workers.stats import STATS_KEY, counted
from ppma.storage.ports.read import StateReader

logger = logging.getLogger(__name__)

WORKER_IDLE = "worker_idle"
"""Timer payload kind of a Worker's idle timeout (ADR-0041 point 8)."""

RETIRED = "retired"
ARCHIVED = "archived"
"""The statuses a ``worker`` node carries; a Worker with either has no live record."""

WORKER_RETIRED_WAKE = "worker_retired"
"""The wake kind that hands a retiring Worker's pending inputs back to the Commander."""

type Change = tuple[str, Mapping[str, Any] | None]
"""A state change the Committer is about to write: its key and new value (``None`` deletes)."""

_KEY_REF = "key"
_STATUS_REF = "status"
_NOTE_REF = "handoff_note"
_VERDICTS_REF = "verdicts"
_PARTITION_REF = "partition"
_RECORD_REF = "record"


def worker_node_id(key: str) -> str:
    """``worker:<key>``: the skeleton node id of one Worker."""
    return f"worker:{key}"


def idle_timer_id(key: str) -> str:
    """``worker_idle:<key>``: the idle timer of one Worker."""
    return f"{WORKER_IDLE}:{key}"


def idle_timer_delta(key: str, due_at: datetime) -> Delta:
    """The (re-)armed idle timer of one Worker, due at ``due_at``."""
    return timer_record(idle_timer_id(key), due_at, "pending", {"kind": WORKER_IDLE, "key": key})


def _work_entries(entries: Entries, key: str) -> list[str]:
    """The entry nodes the work names: the keyed entry, or the commitments carrying its URI."""
    if key.startswith(ENTRY_SCHEME):
        return [key.removeprefix(ENTRY_SCHEME)]
    return sorted(
        entry.entry_id
        for entry in entries.values()
        if str(entry.claim.data.get(WORK_FIELD, "")).strip() == key
    )


def _verdict_texts(worker: WorkerRecord) -> list[str]:
    return [message.text for message in worker.transcript if message.kind is MessageKind.VERDICT]


def worker_node(worker: WorkerRecord, *, status: str, at: datetime, entries: Entries) -> Node:
    """The skeleton node of a Worker leaving the live set (ADR-0041 point 8).

    Linked to the work's entry node(s) and to each mission (dispatch) it ran; ``refs`` carry the
    key, the status, the handoff note, the verdict texts and the partition as JSON, and on an
    archive the whole record, so a revival can rebuild it. The node stays as history."""
    links = tuple(
        SkeletonLink(kind=ABOUT, to=entry_id) for entry_id in _work_entries(entries, worker.key)
    )
    links += tuple(SkeletonLink(kind=RAN, to=dispatch_id) for dispatch_id in worker.dispatches)
    refs = {
        _KEY_REF: worker.key,
        _STATUS_REF: status,
        _VERDICTS_REF: json.dumps(_verdict_texts(worker)),
        _PARTITION_REF: json.dumps(worker.partition.model_dump(mode="json")),
    }
    if worker.handoff_note is not None:
        refs[_NOTE_REF] = worker.handoff_note.text
    if status == ARCHIVED:
        refs[_RECORD_REF] = json.dumps(worker.model_dump(mode="json"))
    return Node(
        node_id=worker_node_id(worker.key),
        kind=NodeKind.WORKER,
        summary=f"worker {worker.key}: {status}",
        at=at,
        links=links,
        refs=refs,
    )


async def _node_delta(state: StateReader, space: str, node: Node) -> Delta:
    """The node's delta, merged onto what the space already holds (links accumulate)."""
    existing = await state.get(space, node_key(node.node_id))
    before = None
    if existing is not None:
        try:
            before = Node.model_validate(existing.value)
        except ValidationError:
            logger.warning("a stored skeleton node does not parse: %s", existing.key)
    return Delta(key=node_key(node.node_id), value=merge(before, node).model_dump(mode="json"))


async def _discard_idle_timer(
    state: StateReader, space: str, key: str, at: datetime
) -> list[Delta]:
    """Discard the Worker's pending idle timer, if one is armed."""
    timer = await state.get(space, timer_key(idle_timer_id(key)))
    if timer is not None and timer.value.get("status") == "pending":
        return [
            Delta(
                key=timer.key,
                value={**timer.value, "status": "discarded", "discarded_at": at.isoformat()},
            )
        ]
    return []


async def retire(
    state: StateReader,
    space: str,
    worker: WorkerRecord,
    *,
    at: datetime,
    decision_id: str,
    entries: Entries,
    own_wake: Mapping[str, Any] | None = None,
) -> list[Delta]:
    """Retire one Worker: its node, the live record deleted, its idle timer discarded, and its
    pending inputs handed back to the Commander as an ordinary wake, joined onto ``own_wake``
    (the wake record the same decision already writes, if any).

    The stats count is the caller's, committed with these deltas in the same decision."""
    deltas = [
        await _node_delta(
            state, space, worker_node(worker, status=RETIRED, at=at, entries=entries)
        ),
        Delta(key=worker_record_key(worker.key), value=None),
    ]
    deltas.extend(await _discard_idle_timer(state, space, worker.key, at))
    if worker.pending:
        note = WakeNote(
            kinds=(WORKER_RETIRED_WAKE,),
            refs=tuple(item.decision_id for item in worker.pending),
            at=at,
        )
        deltas.append(_joined_wake(wake_key(decision_id), note, own_wake))
    return deltas


def _joined_wake(key: str, note: WakeNote, own: Mapping[str, Any] | None) -> Delta:
    """``note`` joined onto the decision's own wake at ``key``, if it already writes one: one
    commit, one wake record, nothing it said lost."""
    if own is not None:
        try:
            before = WakeNote.model_validate(own)
        except ValidationError:
            before = None
        if before is not None:
            note = before.model_copy(
                update={
                    "kinds": tuple(dict.fromkeys((*before.kinds, *note.kinds))),
                    "refs": tuple(dict.fromkeys((*before.refs, *note.refs))),
                }
            )
    return Delta(key=key, value=note.model_dump(mode="json"))


async def archive(
    state: StateReader,
    space: str,
    worker: WorkerRecord,
    *,
    at: datetime,
    entries: Entries,
    timer_fired: bool = False,
) -> list[Delta]:
    """Archive one Worker: the same node with the whole record, the live record deleted, its
    idle timer discarded — unless ``timer_fired``: that timer is the one being handled, and its
    handler alone writes the fired record (#973 F8).

    The stats count is the caller's, committed with these deltas in the same decision."""
    timer = [] if timer_fired else await _discard_idle_timer(state, space, worker.key, at)
    return [
        await _node_delta(
            state, space, worker_node(worker, status=ARCHIVED, at=at, entries=entries)
        ),
        Delta(key=worker_record_key(worker.key), value=None),
        *timer,
    ]


async def revive(state: StateReader, space: str, key: str) -> WorkerRecord | None:
    """The archived Worker of ``key``, rebuilt from its node; ``None`` when there is none.

    A retired Worker never revives: only a node with status ``archived`` carries the record."""
    record = await state.get(space, node_key(worker_node_id(key)))
    if record is None:
        return None
    try:
        node = Node.model_validate(record.value)
    except ValidationError:
        return None
    if node.kind is not NodeKind.WORKER or node.refs.get(_STATUS_REF) != ARCHIVED:
        return None
    try:
        return parse_worker(json.loads(str(node.refs[_RECORD_REF])))
    except (KeyError, ValueError, ValidationError):
        logger.warning("the archived worker node of %s does not parse; it cannot revive", key)
        return None


def evictable(live: Iterable[WorkerRecord], *, keep: str | None = None) -> WorkerRecord | None:
    """The Worker a commit over the cap archives: the longest idle, ties by fewest missions;
    never a running or pending one, never ``keep`` (the Worker this commit brings live)."""
    idle = [worker for worker in live if worker.status is WorkerStatus.IDLE and worker.key != keep]
    if not idle:
        return None
    return min(idle, key=lambda worker: (worker.last_input_at, worker.missions))


async def _entries(state: StateReader, space: str, changes: Sequence[Change] = ()) -> Entries:
    """The space's entries as this commit will leave them, so a node links what it names."""
    found: Entries = {}
    for record in await state.list(space, prefix=ENTRIES):
        if (entry := _entry(record.value)) is not None:
            found[entry.entry_id] = entry
    for key, value in changes:
        if key.startswith(ENTRIES) and (entry := _entry(value)) is not None:
            found[entry.entry_id] = entry
    return found


def _entry(value: Mapping[str, Any] | None) -> Entry | None:
    if value is None:
        return None
    try:
        return Entry.model_validate(value)
    except ValidationError:
        return None


async def _closed_keys(
    state: StateReader,
    space: str,
    changes: Sequence[Change],
    stored: Mapping[str, Mapping[str, Any] | None] | None = None,
) -> set[str]:
    """The Worker keys this commit's entry changes close (retire or reach, ADR-0041 point 8)."""
    keys: set[str] = set()
    for key, value in changes:
        if not key.startswith(ENTRIES):
            continue
        entry_id = key.removeprefix(ENTRIES)
        if stored is not None and key in stored:
            before = stored[key]
        else:
            record = await state.get(space, key)
            before = record.value if record is not None else None
        old, new = _entry(before), _entry(value)
        if new is not None and new.active:
            continue
        if old is not None and not old.active:
            continue  # already retired before this commit; this change did not close it
        keys.add(entry_key(entry_id))
        for candidate in (old, new):
            if candidate is None:
                continue
            uri = candidate.claim.data.get(WORK_FIELD)
            if isinstance(uri, str) and uri.strip():
                try:
                    keys.add(work_key(uri.strip()))
                except ValueError:
                    logger.warning("a commitment carries no work URI: %r", uri)
    return keys


async def lifecycle_deltas(
    state: StateReader,
    space: str,
    changes: Sequence[Change],
    *,
    at: datetime,
    decision_id: str,
    settings: WorkerSettings,
    stored: Mapping[str, Mapping[str, Any] | None] | None = None,
) -> list[Delta]:
    """What the lifecycle adds to a commit over ``changes`` (the Committer's hook, #917):

    - every live Worker written with a new ``last_input_at`` gets its idle timer re-armed;
    - each live Worker whose work this commit closes is retired (idle) or owed a retirement
      (running or pending, applied at its mission's review), with its stats count.

    The stats delta is one, merged with any stats delta already among ``changes``."""
    deltas: list[Delta] = []
    closed = await _closed_keys(state, space, changes, stored)
    for key, value in changes:
        if not key.startswith(LIVE_PREFIX) or value is None:
            continue
        try:
            written = parse_worker(value)
        except ValidationError:
            continue
        if written.key in closed:
            continue  # it leaves the live set in this commit: no timer outlives it (#973 F2)
        record = await state.get(space, key)
        before = _parse_live(record.value) if record is not None else None
        if before is not None and before.last_input_at == written.last_input_at:
            continue
        deltas.append(idle_timer_delta(written.key, written.last_input_at + settings.idle_after))
    if closed:
        # The live Workers as this commit leaves them: one it writes is retired as written.
        values: dict[str, Mapping[str, Any] | None] = {
            record.key: record.value for record in await state.list(space, prefix=LIVE_PREFIX)
        }
        values.update((key, value) for key, value in changes if key.startswith(LIVE_PREFIX))
        live = [
            found
            for value in values.values()
            if value is not None and (found := _parse_live(value)) is not None
        ]
        entries = await _entries(state, space, changes)
        own_wake = next((value for key, value in changes if key == wake_key(decision_id)), None)
        retired: Counter[str] = Counter()
        for worker in live:
            if worker.key not in closed:
                continue
            if worker.status is WorkerStatus.IDLE:
                gone = await retire(
                    state,
                    space,
                    worker,
                    at=at,
                    decision_id=decision_id,
                    entries=entries,
                    own_wake=own_wake,
                )
                # The next retirement joins this one's wake too: one record names every input
                # handed back (#973 F9).
                own_wake = next(
                    (delta.value for delta in gone if delta.key == wake_key(decision_id)),
                    own_wake,
                )
                deltas.extend(gone)
                retired[at.date().isoformat()] += 1
            else:
                # Nothing changes a running Worker's transcript: the retirement waits for its
                # review (ADR-0041 point 8).
                owed = worker.model_copy(
                    update={"owed": (*worker.owed, Owed(reason=OwedReason.RETIRED, at=at))}
                )
                deltas.append(worker_delta(owed))
        if retired:
            prior = next(
                (
                    Delta(key=STATS_KEY, value=change[1])
                    for change in changes
                    if change[0] == STATS_KEY
                ),
                None,
            )
            stats = await counted(state, space, retired=retired, prior=prior)
            if stats is not None:
                deltas.append(stats)
    return deltas


def _parse_live(value: object) -> WorkerRecord | None:
    try:
        return parse_worker(value)
    except ValidationError:
        return None
