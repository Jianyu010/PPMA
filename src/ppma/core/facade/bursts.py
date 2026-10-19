"""App-event bursts (#859): the per-space registry of events preparing outside the ingest lock.

A plain app event's gate and extract run before the space's ingest lock, so app events that
arrive together are judged by one jurisdiction ask. Each eligible event registers here as
``preparing`` (with its ledger ``seq``) before it starts preparing, then ``ready`` once its
``Prepared`` exists — or ``final`` when the gate called it noise (or a stage failed for good),
which its own call commits alone and which never joins a burst. The first caller to take the
ingest lock gathers every ``ready`` event of the space whose ``seq`` is lower than the lowest
``seq`` still ``preparing``, in ``seq`` order, at most ``BURST_MAX``, marks them ``taken`` and
judges them as one burst; a caller whose own event is not among them (a lower one is still
preparing, or the burst is full) releases the lock and waits for the registry to change, so a
later event is never judged before an earlier one of the same space. A member another holder
took awaits that holder's ``Handled`` through its future: an event is never handled twice.

Every change happens under one ``asyncio.Condition`` per space and bumps a version, so a waiter
that released the ingest lock before a change can never miss it. The gather itself runs under
the ingest lock: only one caller gathers at a time, and only a gather turns ``ready`` into
``taken``.
"""

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass, field

from ppma.core.core import Handled
from ppma.core.ingestor.ingestor import Prepared
from ppma.core.ingestor.proposal import SurfaceProposal

BURST_MAX = 8
"""How many prepared events one jurisdiction ask judges at most (#859)."""

PREPARING = "preparing"
READY = "ready"
TAKEN = "taken"
FINAL = "final"
"""Noise from the gate, or a stage that failed for good: committed alone, never a member."""
DONE = "done"
"""Judged and committed: the member's future is resolved with its burst's ``Handled``."""


@dataclass
class Member:
    """One event's registration in its space's burst registry (#859)."""

    event_id: str
    seq: int
    state: str = PREPARING
    prepared: Prepared | None = None
    """The event's gate and extract results, set when it becomes ``ready``."""
    final: SurfaceProposal | None = None
    """The final proposal a ``final`` member commits alone (kept for the record, never burst)."""
    handled: asyncio.Future[Handled] = field(default_factory=asyncio.Future)
    """Resolved with the event's ``Handled`` once a holder judged it; never by its own call."""


class Bursts:
    """The per-space registry of app events preparing outside the ingest lock (#859)."""

    def __init__(self) -> None:
        self._spaces: dict[str, dict[str, Member]] = {}
        self._conditions: dict[str, asyncio.Condition] = {}
        self._versions: dict[str, int] = {}

    # ----------------------------------------------------------- an event's own call
    async def register(self, space: str, event_id: str, seq: int) -> None:
        """Register the event as ``preparing``, before its gate and extract start."""
        async with self._condition(space):
            self._space(space)[event_id] = Member(event_id=event_id, seq=seq)
            self._bump(space)

    async def ready(self, space: str, event_id: str, prepared: Prepared) -> None:
        """The event's prepare finished: it can join a burst."""
        async with self._condition(space):
            member = self._space(space)[event_id]
            member.prepared = prepared
            member.state = READY
            self._bump(space)

    async def final(self, space: str, event_id: str, proposal: SurfaceProposal) -> None:
        """The event needs no jurisdiction (noise, or a stage failed for good): its own call
        commits the proposal alone under the lock; no burst takes it, and it blocks nobody."""
        async with self._condition(space):
            member = self._space(space)[event_id]
            member.final = proposal
            member.state = FINAL
            self._bump(space)

    async def discard(self, space: str, event_id: str) -> None:
        """Take the event out of the registry: its prepare raised, or it is handled."""
        async with self._condition(space):
            if self._space(space).pop(event_id, None) is not None:
                self._bump(space)

    async def discard_if_ready(self, space: str, event_id: str) -> None:
        """Take the event out unless a holder has it (``taken``/``done``) or it went ``final``:
        those belong to the holder, or to the call that will commit them alone."""
        async with self._condition(space):
            member = self._space(space).get(event_id)
            if member is not None and member.state == READY:
                del self._space(space)[event_id]
                self._bump(space)

    # ----------------------------------------------------------- the holder, under the ingest lock
    def taken_by_other(self, space: str, event_id: str) -> asyncio.Future[Handled] | None:
        """The future of an event another holder's burst took or settled, or ``None``.

        Called under the ingest lock, where only a gather turns ``ready`` into ``taken``, so
        the answer cannot change while the caller holds the lock.
        """
        member = self._spaces.get(space, {}).get(event_id)
        if member is None or member.state not in (TAKEN, DONE):
            return None
        return member.handled

    async def take(self, space: str, own_event_id: str) -> tuple[list[Member], Member | None, int]:
        """Mark and return the members one holder judges together with ``own_event_id``, the
        lower event it must wait for (``None`` when it goes ahead) and the registry version it
        saw. Called under the ingest lock.

        The members are the ``ready`` events of the space whose ``seq`` is lower than the
        lowest ``seq`` still ``preparing``, in ``seq`` order, at most ``BURST_MAX``: no member
        outruns an event still preparing, and a caller whose own event is not among them waits.
        """
        async with self._condition(space):
            members = self._space(space)
            own = members.get(own_event_id)
            if own is None or own.state != READY:
                state = own.state if own is not None else "gone"
                raise AssertionError(f"burst gather for {own_event_id!r} found it {state}")
            preparing = sorted(
                (m for m in members.values() if m.state == PREPARING), key=lambda m: m.seq
            )
            ready = sorted((m for m in members.values() if m.state == READY), key=lambda m: m.seq)
            threshold = preparing[0].seq if preparing else None
            eligible = [m for m in ready if threshold is None or m.seq < threshold]
            taken = eligible[:BURST_MAX]
            if not any(member is own for member in taken):
                blocker = preparing[0] if preparing else (taken[-1] if taken else own)
                return [], blocker, self._versions[space]
            for member in taken:
                member.state = TAKEN
            self._bump(space)
            return taken, None, self._versions[space]

    async def settle(self, space: str, members: Sequence[Member], handled: Handled) -> None:
        """Resolve every judged member's future with its ``Handled``; each member's own call
        takes it out of the registry afterwards."""
        async with self._condition(space):
            for member in members:
                member.state = DONE
                if not member.handled.done():
                    member.handled.set_result(handled)
            self._bump(space)

    async def release(self, space: str, members: Sequence[Member]) -> None:
        """Give members back to ``ready``, as if no holder had taken them (#859 failures)."""
        async with self._condition(space):
            for member in members:
                if member.state == TAKEN:
                    member.state = READY
            self._bump(space)

    # ----------------------------------------------------------- waiting, outside the lock
    async def changed(self, space: str, seen: int) -> None:
        """Wait until the registry changed after version ``seen``.

        Every change comes from a live call — a prepare finishing, a holder settling or
        releasing, a call removing its own event — so a waiter is always woken eventually.
        """
        async with self._condition(space):
            while self._versions[space] == seen:
                await self._condition(space).wait()

    # ----------------------------------------------------------- internals
    def _space(self, space: str) -> dict[str, Member]:
        return self._spaces.setdefault(space, {})

    def _condition(self, space: str) -> asyncio.Condition:
        return self._conditions.setdefault(space, asyncio.Condition())

    def _bump(self, space: str) -> None:
        """Note a change (under the condition's lock) and wake every waiter."""
        self._versions[space] = self._versions.get(space, 0) + 1
        self._conditions[space].notify_all()
