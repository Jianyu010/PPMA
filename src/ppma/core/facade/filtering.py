"""The facade's side of intake filters (ADR-0042, #952): the gate tally and the model-free hold.

``gate_tally`` counts every gate verdict a commit records against the event's patterns, inside
that commit's build, so a filter's root is exactly what the gate said. When a pattern has just
earned a root that no filter covers, the same commit leaves a ``noise_pattern`` wake (one a day at
most): the Commander then decides whether to install a filter, never the Core alone.

``Filtering.hold`` is what the Runtime calls for an event an active filter matches: one commit
with a NOOP-like decision naming the filter (so ``explain`` and recovery read the event as
handled) and the filter's held tally. Every :data:`filters.PROBE_EVERY`-th match is let through
instead, its count committed under a trigger that is not the event, so recovery still owes it. A
filter the user set has no probe: they asked not to hear of those events (#1116).

``Filtering.lift`` is the owner's *Stop filtering* (ADR-0042 Amendment 2, #1149): one decision,
no model call, that applies the same lift op a Commander answer does, so the filter keeps one
copy and only the Committer changes it. The decision names the owner; its released events are
read again like a Commander lift's (recovery owes them until they are).
"""

import asyncio
from collections.abc import Callable, Sequence
from datetime import datetime, timedelta
from typing import Any

from ppma.core import filters
from ppma.core.asking import Cost
from ppma.core.commander.filter_ops import FilterOp, FilterResult
from ppma.core.commander.filter_ops import apply as apply_filters
from ppma.core.commander.wakes import WAKE_PREFIX
from ppma.core.core import FilterLift
from ppma.core.decisions import ActivationDecision, BasisRef, Delta
from ppma.core.facade.commits import Commit, decision
from ppma.core.ingestor.progress import INGEST_PREFIX
from ppma.core.ingestor.progress import parse as parse_progress
from ppma.core.ingestor.proposal import WakeNote
from ppma.core.triggers import EventTrigger
from ppma.storage.ports.read import EventLedgerReader, StateReader
from ppma_contracts.envelope import Message

NOISE_WAKE_EVERY = timedelta(days=1)

OWNER_LIFT_REASON = "the owner stopped this filter in Configure app"
"""``lifted_reason`` of a filter the owner lifted (ADR-0042 Amendment 2)."""


async def gate_tally(
    state: StateReader,
    space: str,
    deltas: Sequence[Delta],
    *,
    now: datetime,
    ids: Callable[[], str],
) -> tuple[Delta, ...]:
    """The pattern tallies (and at most one ``noise_pattern`` wake) for the gate verdicts in
    ``deltas``' progress records. A verdict already on record (a continuation rewriting its
    event's progress) is not counted twice."""
    counted: dict[str, filters.PatternTally] = {}
    crossed: list[str] = []
    probed: list[str] = []
    active: list[filters.IntakeFilter] | None = None
    for item in deltas:
        if not item.key.startswith(INGEST_PREFIX) or item.value is None:
            continue
        progress = parse_progress(dict(item.value))
        if progress is None or progress.gate is None or not progress.gate.patterns:
            continue
        stored = await state.get(space, item.key)
        before = parse_progress(stored.value) if stored is not None else None
        if before is not None and before.gate is not None:
            continue
        noise = progress.gate.verdict == "noise"
        if not noise:
            # A digested event an active filter matches is one of its probes: the kind of event
            # it holds back may matter now, so the Commander is woken over that filter.
            if active is None:
                active = [
                    item
                    for item in (await filters.load_filters(state, space)).values()
                    if item.active
                ]
            probed.extend(
                item.filter_id
                for item in active
                if not item.pinned
                and item.matches(progress.gate.patterns)
                and item.filter_id not in probed
            )
        for pattern in progress.gate.patterns:
            tally = counted.get(pattern)
            if tally is None:
                record = await state.get(space, filters.pattern_key(pattern))
                tally = filters.parse_pattern(record.value) if record is not None else None
            was = tally is not None and tally.rooted()
            tally = filters.tally_update(
                tally, pattern, noise=noise, event_id=progress.event_id, at=now
            )
            counted[pattern] = tally
            if not was and tally.rooted() and pattern not in crossed:
                crossed.append(pattern)
    out = [filters.delta(filters.pattern_key(pattern), tally) for pattern, tally in counted.items()]
    if crossed:
        held = (await filters.load_filters(state, space)).values()
        fresh = [pattern for pattern in crossed if not filters.covered(pattern, held)]
        last = await state.get(space, filters.NOISE_WAKE_KEY)
        at = last.value.get("at") if last is not None else None
        due = not isinstance(at, str) or datetime.fromisoformat(at) <= now - NOISE_WAKE_EVERY
        if fresh and due:
            wake = WakeNote(
                kinds=(filters.NOISE_PATTERN,),
                refs=tuple(f"{filters.PATTERN_REF_PREFIX}{pattern}" for pattern in fresh),
                at=now,
            )
            out.append(Delta(f"{WAKE_PREFIX}{ids()}", wake.model_dump(mode="json")))
            out.append(Delta(filters.NOISE_WAKE_KEY, {"at": now.isoformat()}))
    if probed:
        wake = WakeNote(
            kinds=(filters.FILTER_PROBE,),
            refs=tuple(f"{filters.FILTER_REF_PREFIX}{filter_id}" for filter_id in probed),
            at=now,
        )
        out.append(Delta(f"{WAKE_PREFIX}{ids()}", wake.model_dump(mode="json")))
    return tuple(out)


async def owed_rereads(state: StateReader, space: str) -> set[str]:
    """The events lifted filters read again that have no progress record yet (a crash cut the
    hand-off): recovery owes them like any unhandled event (ADR-0042)."""
    owed: set[str] = set()
    for item in (await filters.load_filters(state, space)).values():
        for event_id in item.released:
            if await state.get(space, f"{INGEST_PREFIX}{event_id}") is None:
                owed.add(event_id)
    return owed


class _FilterGone(Exception):
    """The filter was lifted before the hold could commit: the event goes on to the gate."""


class Filtering:
    """Reads the active filters and records holds (no model call anywhere)."""

    def __init__(
        self, commit: Commit, ledger: EventLedgerReader, *, ids: Callable[[], str]
    ) -> None:
        self._commit = commit
        self._ledger = ledger
        self._ids = ids
        self._holding: dict[tuple[str, str], tuple[asyncio.Lock, int]] = {}
        """One hold at a time per filter: the probe choice and the tally commit are one step."""

    async def active(self, space: str) -> tuple[filters.IntakeFilter, ...]:
        """The filters holding events back in ``space`` now."""
        found = await filters.load_filters(self._commit.state, space)
        return tuple(item for item in found.values() if item.active)

    async def hold(
        self, space: str, seq: int, message: Message, filter_id: str
    ) -> filters.HoldResult:
        """Hold ``message`` back under ``filter_id``: ``held``, ``probe`` (it goes to the gate) or
        ``gone`` (the filter is lifted or gone, so another filter may still hold it).

        Whether it is the probe is read before the commit (the trigger depends on it: a probe's
        event must stay owed), so holds on one filter run one at a time and two matches never
        both take the probe."""
        key = (space, filter_id)
        lock, users = self._holding.get(key, (asyncio.Lock(), 0))
        self._holding[key] = (lock, users + 1)
        try:
            async with lock:
                return await self._hold(space, seq, message, filter_id)
        finally:
            lock, users = self._holding[key]
            if users <= 1:
                del self._holding[key]  # no one else waits: a lifted filter leaves no lock
            else:
                self._holding[key] = (lock, users - 1)

    async def _hold(
        self, space: str, seq: int, message: Message, filter_id: str
    ) -> filters.HoldResult:
        state = self._commit.state
        record = await state.get(space, filters.active_key(filter_id))
        item = filters.parse_filter(record.value) if record is not None else None
        if item is None or not item.active:
            return "gone"
        stored = await state.get(space, filters.held_key(filter_id))
        probe = not item.pinned and filters.is_probe(
            filters.parse_held(stored.value) if stored is not None else None
        )
        decision_id = self._ids()
        reason = (
            f"probe of intake filter {filter_id}: {message.id} goes to the gate"
            if probe
            else f"held back by intake filter {filter_id} ({item.match}): {item.reason}"
        )

        async def build(version: int) -> ActivationDecision:
            # At the commit's version: a lift committed first means no hold (the event is queued),
            # and a lift committed after this one is stale and rebuilt, releasing this event.
            live = await state.get(space, filters.active_key(filter_id))
            now_filter = filters.parse_filter(live.value) if live is not None else None
            if now_filter is None or not now_filter.active:
                raise _FilterGone
            current = await state.get(space, filters.held_key(filter_id))
            tally = filters.held_update(
                filters.parse_held(current.value) if current is not None else None,
                filter_id,
                event_id=message.id,
                seq=seq,
                at=self._commit.clock(),
                probe=probe,
            )
            return decision(
                decision_id,
                rationale=reason,
                basis=(
                    BasisRef("filter", filter_id),
                    BasisRef("event", message.id),
                    Cost().basis(),
                ),
                deltas=(filters.delta(filters.held_key(filter_id), tally),),
                expected_version=version,
            )

        try:
            await self._commit.apply(
                space,
                build,
                trigger=f"filter-probe:{message.id}" if probe else message.id,
                causation_id=message.id,
                correlation_id=message.correlation_id,
            )
        except _FilterGone:
            return "gone"
        return "probe" if probe else "held"

    async def lift(self, space: str, filter_id: str, *, reread: int = 0) -> FilterLift | None:
        """Lift ``filter_id`` on the owner's word and read its newest ``reread`` held events
        again (at most :data:`filters.MAX_REREAD`); ``None`` when it is not active.

        No model call: the owner's own word needs no Commander, and a user's pinned filter is
        lifted this way too (invariant 11 keeps learning from lifting it, not its owner)."""
        state = self._commit.state
        decision_id = self._ids()
        op = FilterOp(
            op="lift",
            filter_id=filter_id,
            reason=OWNER_LIFT_REASON,
            reread=max(0, min(reread, filters.MAX_REREAD)),
        )
        lifted = FilterResult()

        async def build(version: int) -> ActivationDecision:
            nonlocal lifted
            record = await state.get(space, filters.active_key(filter_id))
            found = filters.parse_filter(record.value) if record is not None else None
            if found is None or not found.active:
                raise _FilterGone
            lifted = await apply_filters(
                state, space, (op,), decision_id=decision_id, now=self._commit.clock()
            )
            again = len(lifted.released)
            return decision(
                decision_id,
                rationale=(
                    f"the owner stopped intake filter {filter_id} ({found.match}) in Configure app"
                    + (f", reading {again} held event(s) again" if again else "")
                ),
                basis=(
                    BasisRef("owner", f"filter:{filter_id}"),
                    BasisRef("filter", filter_id),
                    Cost().basis(),
                ),
                deltas=lifted.deltas,
                expected_version=version,
            )

        try:
            await self._commit.apply(space, build, trigger=f"filter-lift:{filter_id}")
        except _FilterGone:
            return None
        return FilterLift(decision_id, await self.released(space, lifted.released))

    async def report(self, space: str) -> list[dict[str, Any]]:
        """Every filter of ``space``, active first, with what it held: the owner's answer to
        "why did PPMA not read X?" (``GET /_local/filters``). ``holds`` and ``except`` are its
        match and exceptions in the user's words, as Configure app shows them (#1149)."""
        state = self._commit.state
        found = await filters.load_filters(state, space)
        held = await filters.load_held(state, space)
        rows: list[dict[str, Any]] = []
        for item in sorted(found.values(), key=lambda item: (not item.active, item.filter_id)):
            tally = held.get(item.filter_id)
            rows.append(
                {
                    **item.model_dump(mode="json"),
                    "holds": filters.describe(item.match),
                    "except": [filters.describe(pattern) for pattern in item.exceptions],
                    "held": tally.model_dump(mode="json") if tally is not None else None,
                }
            )
        return rows

    async def released(self, space: str, event_ids: Sequence[str]) -> tuple[EventTrigger, ...]:
        """The held events a lift reads again, oldest first, as ordinary event triggers."""
        found: list[EventTrigger] = []
        for event_id in event_ids:
            entry = await self._ledger.get(space, event_id)
            if entry is not None:
                found.append(EventTrigger(space=space, seq=entry.seq, message=entry.message))
        return tuple(sorted(found, key=lambda trigger: trigger.seq))
