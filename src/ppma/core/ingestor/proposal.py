"""The surface proposal: what one Ingestor run wants committed (plan §7, §9.3).

``build`` turns a working copy of the entries into deltas: every created, changed or retired
entry (``surface/entries/<id>``), the ``until`` timer of each situation whose ``until`` was set
or moved (``scheduler/timers/until:<id>``; a retired entry discards its pending timer), the
skeleton nodes merged onto the existing ones (``skeleton/nodes/<id>``), and the wake record
(``surface/wake/<decision_id>``) when the external surface changed, a ``user.request`` came in
or an entry became ``unplaced`` (rule 12, #262). The facade commits them; the Ingestor never
does.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from ppma.core.asking import Cost
from ppma.core.decisions import BasisRef, DecisionKind, Delta, Refusal
from ppma.core.ingestor.applying import OVERWRITE_REASON, USER_REQUEST, Pending, UnplacedEvent
from ppma.core.ingestor.progress import GateCheckpoint
from ppma.core.ingestor.surfaces import Surfaces, entry_key, wake_key
from ppma.core.skeleton.links import node_key, skeleton_deltas
from ppma.core.skeleton.nodes import Node, decision_node, entry_node, event_node
from ppma.core.surface.entry import AwareUtc, Entry
from ppma.core.surface.primitives import Actor
from ppma.core.surface.size import SIZE_KEY, aim_of, complete_record
from ppma.core.surface.verb_types import Applied
from ppma.storage.ports.read import StateReader
from ppma_contracts.base import RESERVED_NAMESPACES
from ppma_contracts.envelope import Message

TIMER_PREFIX = "scheduler/timers/"
UNTIL_KIND = "until"
SURFACE_CHANGE = "surface_change"
USER_REQUEST_WAKE = "user_request"
UNPLACED_WAKE = "unplaced"
UNPLACED_REF_PREFIX = "unplaced:"
"""Wake ref of an entry that became unplaced in this commit: the one wake the Core tells the user
on (rule 12). The Commander's ``wakes.UNPLACED_REF_PREFIX`` reads it."""
EVENT_APP_REF_PREFIX = "from:"
"""Wake ref of an app an event of this commit came in: where the user may be told about it
(ADR-0033 amendment 1). The Commander's ``wakes.EVENT_APP_REF_PREFIX`` reads it."""


def event_app_refs(messages: Iterable[Message]) -> tuple[str, ...]:
    """``from:<app>`` for each app the messages came in, once; never a reserved namespace
    (``ppma``'s own reports name no app the user can be told in)."""
    apps = (
        m.source.app for m in messages if m.source.app and m.source.app not in RESERVED_NAMESPACES
    )
    return tuple(dict.fromkeys(f"{EVENT_APP_REF_PREFIX}{app}" for app in apps))


def until_timer_id(entry_id: str) -> str:
    """``until:<entry_id>``: the one timer of a situation's ``until``."""
    return f"{UNTIL_KIND}:{entry_id}"


def until_timer_key(entry_id: str) -> str:
    """``scheduler/timers/until:<entry_id>``."""
    return f"{TIMER_PREFIX}{until_timer_id(entry_id)}"


class WakeNote(BaseModel):
    """The ``surface/wake/<decision_id>`` record: why the Commander should wake, and on what."""

    model_config = ConfigDict(frozen=True)

    kinds: tuple[str, ...]
    refs: tuple[str, ...]
    at: AwareUtc
    events: tuple[str, ...] = ()
    """The id of each event this commit recorded, once. Separate from ``refs`` because a ref may
    name an entry, a work record or an app, and the durable event-linked receipts of #405 need the
    event ids alone. Absent on records written before it."""


@dataclass(frozen=True)
class Replay:
    """What a run keeps so the facade can re-apply it on fresh entries (no model call)."""

    space: str
    decision_id: str
    caused_by: str
    events: tuple[Message, ...]
    event_summaries: tuple[str, ...]
    pending: tuple[Pending, ...]
    fallback: tuple[Message, Actor] | None
    """A ``user.request`` and the actor the rule 2 fallback acts as, when the rule may apply."""
    wake_kinds: tuple[str, ...]
    basis: tuple[BasisRef, ...]
    cost: Cost
    notes: tuple[str, ...]
    """The rationale lines of the stages that ran (the verb applications add theirs)."""
    extra_basis: Callable[[Surfaces], tuple[BasisRef, ...]] | None = None
    """Basis refs computed over the entries as they stand after applying (trim's ``size``)."""
    may_wake: bool = True
    """False during batch intake: the facade wakes the Commander once when the batch ends."""
    unplaced: tuple[UnplacedEvent, ...] = ()
    """The app events jurisdiction said presuppose something PPMA has no record of (rule 12,
    #262): each is marked on the entries its own event created, and no verb is applied to an
    existing entry for it. One per event of a burst (#859), at most one otherwise."""
    asked: tuple[int, int] | None = None
    """The size and resistance level the run's creating framing was given (#953): set only for
    jurisdiction, burst, batch and intake, and kept across a re-apply."""
    trim_threshold: int | None = None
    """A trimming pass's trigger (the size it passed): once the applications ran, the Core lets
    go of what has run its course itself (``shrink``, #835), and the proposal records the size
    the trim left (``SIZE_KEY``), which moves the next trigger (#953); when that size missed the
    pass's aim, the record also holds its retry time (#1279)."""
    trim_failed: Mapping[str, Any] | None = None
    """For a trim with a failed ask, the ``SIZE_KEY`` value it records instead of its size: the
    last complete trim's result and a retry time, so a failure never moves the trigger (#1148)."""
    trim_waits: bool = True
    """Whether a complete trim that missed its aim records a retry time (#1279). False for a
    rules-only pass, which shrank the surface without a model ask: it keeps the aim (so the
    trigger cannot ratchet up) but must not throttle the cheap rules that just succeeded (F4)."""


@dataclass(frozen=True)
class SurfaceProposal:
    """What one Ingestor run wants committed; the facade commits it (plan §7)."""

    deltas: tuple[Delta, ...]
    rationale: str
    basis: tuple[BasisRef, ...]
    cost: Cost
    changed: tuple[str, ...]
    external_changed: bool
    wake: WakeNote | None
    skipped: str | None = None
    replay: Replay | None = None
    gate: GateCheckpoint | None = None
    """The checkpoint a run that stopped at the gate just produced (#405), for the durable
    progress record. Carried on the proposal because only the Ingestor sees the gate. A
    continuation does not restamp it: the record it writes keeps the checkpoint already on
    file (the facade merges), so a re-apply that drops this field changes nothing."""
    fast: bool = False
    """This run stopped at the gate: the full ingestion is owed as a continuation (#405)."""
    refusal: Refusal | None = None
    """Structured engine identity/level/missing labels/task, only for a NotClearedError (#559)."""


def skipped(
    reason: str,
    *,
    basis: Iterable[BasisRef],
    cost: Cost,
    refusal: Refusal | None = None,
) -> SurfaceProposal:
    """A proposal for a stage that failed for good: recorded, nothing applied (spec §15)."""
    return SurfaceProposal(
        deltas=(),
        rationale=f"skipped: {reason}",
        basis=(*basis, *cost.refs()),
        cost=cost,
        changed=(),
        external_changed=False,
        wake=None,
        skipped=reason,
        refusal=refusal,
    )


def _timer_delta(entry: Entry, until: datetime) -> Delta:
    return Delta(
        key=until_timer_key(entry.entry_id),
        value={
            "timer_id": until_timer_id(entry.entry_id),
            "due_at": until.isoformat(),
            "status": "pending",
            "payload": {"kind": UNTIL_KIND, "entry_id": entry.entry_id},
        },
    )


async def _timer_deltas(
    state: StateReader, space: str, surfaces: Surfaces, changed: Sequence[str]
) -> list[Delta]:
    """Set or move the ``until`` timer of each changed situation; discard it when it is gone."""
    deltas: list[Delta] = []
    for entry_id in changed:
        before = surfaces.before.get(entry_id)
        after = surfaces.entries[entry_id]
        live_until = after.until if after.active else None
        if live_until is not None:
            if before is None or not before.active or before.until != live_until:
                deltas.append(_timer_delta(after, live_until))
            continue
        record = await state.get(space, until_timer_key(entry_id))
        if record is not None and record.value.get("status") == "pending":
            deltas.append(Delta(key=record.key, value={**record.value, "status": "discarded"}))
    return deltas


async def _existing_nodes(state: StateReader, space: str, ids: Iterable[str]) -> dict[str, Node]:
    found: dict[str, Node] = {}
    for node_id in ids:
        record = await state.get(space, node_key(node_id))
        if record is None:
            continue
        try:
            found[node_id] = Node.model_validate(record.value)
        except ValidationError:
            continue
    return found


NEW_REASON_PREFIXES = ("new:", "new：")  # noqa: RUF001  (the full-width colon is intended)
"""How a creating application says why no existing entry fits (#953): the top resistance level's
framing asks the model to begin that reason with ``new:``; the full-width colon is accepted too."""


def _new_reason(reason: str) -> bool:
    """Whether a creating application gave the ``new:`` reason (#697): the admission criterion
    the top resistance level asks for, recorded so its compliance is measurable."""
    return reason.strip().casefold().startswith(NEW_REASON_PREFIXES)


def _growth(
    surfaces: Surfaces,
    replay: Replay,
    changed: Sequence[str],
    applied: Sequence[Applied] = (),
) -> tuple[BasisRef, ...]:
    """``size``: the size and level a creating framing was given, what the run added and changed,
    and the size it left (#953). The measure of resistance: the add/update ratio per level and
    the size over time read from these. Runs with no such framing record none; a trim records
    its own size (``extra_basis``).

    ``model_created`` and ``new_reason`` (#697) count the entries a model-written verb created
    and how many of those gave the ``new:`` reason the top level asks for; entries the Core's
    own rules create (rule 2's fallback, rule 12's marking, rule 18's corrections, holding) are
    in ``created`` but in neither, so the two numbers measure admission, not the Core's writes.
    A creation the Core turned into the app's own update (``OVERWRITE_REASON``) is the Core's
    write too: the model faced no admission question.
    """
    if replay.asked is None:
        return ()
    before, level = replay.asked
    created = sum(1 for entry_id in changed if entry_id not in surfaces.before)
    # A creation the Core turned into the app's own update is the Core's write, not the model's.
    model_items = [item for item in applied if not item.reason.startswith(OVERWRITE_REASON)]
    model_created = sum(len(item.created) for item in model_items)
    new_reason = sum(len(item.created) for item in model_items if _new_reason(item.reason))
    value = (
        f"before={before} level={level} after={surfaces.size()} "
        f"created={created} changed={len(changed) - created} "
        f"model_created={model_created} new_reason={new_reason}"
    )
    return (BasisRef("size", value),)


async def build(
    state: StateReader,
    surfaces: Surfaces,
    replay: Replay,
    *,
    now: datetime,
    rationale: str,
    used: Sequence[str],
    relied_on: Sequence[str],
    extra_deltas: tuple[Delta, ...] = (),
    applied: Sequence[Applied] = (),
) -> SurfaceProposal:
    """The proposal for the working copy as it stands after the applications.

    ``extra_deltas`` are record deltas a deterministic rule adds beside the entries (the stream
    outage record, #603): committed with the proposal, never applied to the working copy.
    ``applied`` are the model verb applications, for the admission counts the ``size`` ref
    records (#697).
    """
    changed = surfaces.changed_ids()
    deltas: list[Delta] = [
        Delta(key=entry_key(entry_id), value=surfaces.entries[entry_id].model_dump(mode="json"))
        for entry_id in changed
    ]
    deltas.extend(await _timer_deltas(state, replay.space, surfaces, changed))
    deltas.extend(extra_deltas)
    if replay.trim_threshold is not None:
        # #953: what a complete trim left moves the next trigger, so it is not repeated every
        # commit; a trim with a failed ask leaves the trigger and waits to retry (#1148).
        failed = replay.trim_failed
        size = (
            dict(failed)
            if failed is not None
            # #1279: a pass that could not reach its aim (half the trigger) waits to run again.
            else complete_record(
                surfaces.size(),
                now,
                aim=aim_of(replay.trim_threshold),
                wait=replay.trim_waits,
            )
        )
        deltas.append(Delta(key=SIZE_KEY, value=size))

    nodes: list[Node] = [
        event_node(message, summary, at=message.occurred_at)
        for message, summary in zip(replay.events, replay.event_summaries, strict=True)
    ]
    nodes.extend(entry_node(surfaces.entries[entry_id]) for entry_id in changed)
    nodes.append(
        decision_node(
            replay.decision_id,
            DecisionKind.UPDATE_STATE.value,
            rationale,
            at=now,
            caused_by=replay.caused_by,
            produced=changed,
            used=used,
            relied_on=relied_on,
        )
    )
    existing = await _existing_nodes(state, replay.space, (node.node_id for node in nodes))
    deltas.extend(skeleton_deltas(nodes, existing=existing))

    external_changed = any(
        surfaces.is_external(surfaces.entries[entry_id])
        or (entry_id in surfaces.before and surfaces.is_external(surfaces.before[entry_id]))
        for entry_id in changed
    )
    kinds: list[str] = []
    if external_changed:
        kinds.append(SURFACE_CHANGE)
    if any(message.type == USER_REQUEST for message in replay.events):
        kinds.append(USER_REQUEST_WAKE)
    newly_unplaced = [
        entry_id
        for entry_id in changed
        if surfaces.entries[entry_id].is_unplaced
        and (entry_id not in surfaces.before or surfaces.before[entry_id].unplaced is None)
    ]
    if newly_unplaced:
        kinds.append(UNPLACED_WAKE)
    kinds.extend(kind for kind in replay.wake_kinds if kind not in kinds)
    wake: WakeNote | None = None
    if kinds and replay.may_wake:
        refs = (
            *changed,
            *(message.id for message in replay.events),
            *(f"{UNPLACED_REF_PREFIX}{entry_id}" for entry_id in newly_unplaced),
            *event_app_refs(replay.events),
        )
        wake = WakeNote(
            kinds=tuple(kinds),
            refs=refs,
            at=now,
            events=tuple(dict.fromkeys(message.id for message in replay.events)),
        )
        deltas.append(Delta(key=wake_key(replay.decision_id), value=wake.model_dump(mode="json")))

    basis = (
        *replay.basis,
        *_growth(surfaces, replay, changed, applied),
        *(BasisRef("memory", entry_id) for entry_id in changed),
        *(BasisRef("plugin", ref) for ref in used),
        *(replay.extra_basis(surfaces) if replay.extra_basis is not None else ()),
        *replay.cost.refs(),
    )
    return SurfaceProposal(
        deltas=tuple(deltas),
        rationale=rationale,
        basis=basis,
        cost=replay.cost,
        changed=changed,
        external_changed=external_changed,
        wake=wake,
        replay=replay,
    )
