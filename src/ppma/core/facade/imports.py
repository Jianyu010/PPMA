"""Import sessions and batch intake (spec §6.5 and §6.6; plan §9.1, §12 deviation 7).

An ``import.started`` opens a session: its record, an idle timer, and an in-memory flag the v0
router reads so the apps' events recorded meanwhile are held (no lane). ``import.finished`` (or
the idle timer) closes it: the members are the app events recorded between the session's start
and its close, chunked once and stored on the session record, then ingested one chunk per commit
with the chunk count written alongside, so a lane retry resumes where it stopped. Each chunk's
commit is followed by the ordinary post-entry hooks (the ``about_me`` announcement, the size
check; rules 6 and 7). The chunk's commit records those hooks as owed (``hooks_owed``: its trigger
and version), so a close a restart interrupted between the two runs them first (#373). The last
commit closes the session, discards the idle timer and leaves one
``batch_finished`` wake record. The close holds the space's ingest lock throughout, but between
two chunk commits it lets urgent work (a user's request or answer) in first and then goes on
ahead of the other waiters (``between_chunks``, #688), so a user waits one chunk, not the import.
"""

import logging
from collections.abc import Awaitable, Callable, Sequence
from datetime import timedelta
from typing import Any
from urllib.parse import unquote

from ppma.core.asking import Cost
from ppma.core.commander.plan_timers import timer_record
from ppma.core.commit import emitted_id
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, BasisRef, Delta
from ppma.core.facade.commits import Commit, decision
from ppma.core.facade.timers import wake_delta
from ppma.core.history import EVIDENCE
from ppma.core.ingestor.ingestor import Ingestor
from ppma.core.ingestor.proposal import SurfaceProposal
from ppma.core.surface.chunking import DEFAULT_TARGET_CHARS, chunk
from ppma.core.triggers import TimerTrigger
from ppma.storage.ports.read import EventLedgerReader, LedgerEntry
from ppma_contracts.envelope import Message
from ppma_contracts.standard import (
    COMMAND_OUTCOME,
    IMPORT_FINISHED,
    IMPORT_STARTED,
    PPMA_IMPORT_FINISHED,
    PPMA_IMPORT_PROGRESS,
    ImportStartedPayload,
)

logger = logging.getLogger(__name__)

IMPORTS_PREFIX = "imports/"
IMPORT_IDLE = "import_idle"
PAGE = 200


LATE_OPEN = "the import session was already opened by its finish"
"""The rationale of the NOOP a late ``import.started`` records when its finish, handled first,
already opened the session: scheduling, not a decision (#384)."""


def import_key(import_id: str) -> str:
    """``imports/<import_id>``."""
    return f"{IMPORTS_PREFIX}{import_id}"


def idle_timer_id(import_id: str) -> str:
    """``import_idle:<import_id>``."""
    return f"{IMPORT_IDLE}:{import_id}"


def is_member(message: Message) -> bool:
    """An app event an open session holds: not a user event, an outcome or a session marker.

    ``import.item`` (material with no app event type: a file, a note) is a member like any app
    event; only ``import.started`` and ``import.finished`` mark the session itself.
    """
    return (
        message.source.app != "ppma"
        and not message.type.startswith("user.")
        and message.type != COMMAND_OUTCOME
        and message.type not in (IMPORT_STARTED, IMPORT_FINISHED)
    )


class Imports:
    """Import sessions for the facade: open, hold, close, batch-ingest."""

    def __init__(
        self,
        commit: Commit,
        ingestor: Ingestor,
        ledger: EventLedgerReader,
        *,
        ids: Callable[[], str],
        idle: timedelta = timedelta(minutes=10),
        target_chars: int = DEFAULT_TARGET_CHARS,
        after_entries: Callable[[str, Handled, str], Awaitable[Handled]] | None = None,
        owed_hooks: Callable[[str, int, str], Awaitable[None]] | None = None,
        between_chunks: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        self._commit = commit
        self._ingestor = ingestor
        self._ledger = ledger
        self._ids = ids
        self._idle = idle
        self._target_chars = target_chars
        # ``(space, handled, trigger)``: the facade's post-entry hooks, run after each chunk.
        self._after_entries = after_entries
        # ``(space, version, trigger)``: the same hooks for a chunk commit a restart cut off.
        self._owed_hooks = owed_hooks
        # ``(space)``: called between two chunk commits, so a waiting user goes first (#688).
        self._between_chunks = between_chunks
        self._open: dict[str, str] = {}
        # Session markers recorded but not handled yet, by ``(space, import_id)``: the start's
        # message and ledger position, and the finishes (#384). A finish that is handled first
        # opens its session from here, and a recorded finish keeps a late start from reopening.
        self._starts: dict[tuple[str, str], tuple[Message, int]] = {}
        self._finishes: set[tuple[str, str]] = set()

    # ------------------------------------------------------------------ the flag
    def is_open(self, space: str) -> bool:
        """Whether ``space`` has an open session (the router holds its app events)."""
        return space in self._open

    def open_id(self, space: str) -> str | None:
        """The open session's id, or ``None``."""
        return self._open.get(space)

    def note_recorded(self, message: Message, *, seq: int) -> None:
        """Track the session from the ledger append itself (before any handle runs)."""
        import_id = str(message.payload.get("import_id", ""))
        if message.type == IMPORT_STARTED:
            self._open[message.space] = import_id
            self._starts[(message.space, import_id)] = (message, seq)
        elif message.type == IMPORT_FINISHED:
            # A finish for another id (stale, mistyped) leaves the open session holding.
            self._release(message.space, import_id)
            self._finishes.add((message.space, import_id))

    def _release(self, space: str, import_id: str) -> None:
        """Drop the open flag when it is ``import_id``'s; another session's stays."""
        if self._open.get(space) == import_id:
            self._open.pop(space, None)

    async def restore(self, space: str) -> None:
        """Rebuild the flag from state after a restart."""
        for record in await self._commit.state.list(space, prefix=IMPORTS_PREFIX):
            if record.value.get("status") == "open" and not record.value.get("chunks"):
                self._open[space] = record.key.removeprefix(IMPORTS_PREFIX)

    async def resume_interrupted(self, space: str) -> None:
        """Make an import whose close a restart interrupted resume at once (no model call).

        Its record is still ``open`` but already holds its chunks: the close had begun. Its idle
        timer is set due now, so the scheduler fires it on start and ``idle`` resumes the close
        from the last committed chunk. One commit for all such imports of ``space``.
        """
        now = self._commit.clock()
        deltas: list[Delta] = []
        resumed: list[str] = []
        for record in await self._commit.state.list(space, prefix=IMPORTS_PREFIX):
            if record.value.get("status") != "open" or not record.value.get("chunks"):
                continue
            import_id = record.key.removeprefix(IMPORTS_PREFIX)
            resumed.append(import_id)
            deltas.append(
                timer_record(
                    idle_timer_id(import_id),
                    now,
                    "pending",
                    {"kind": IMPORT_IDLE, "import_id": import_id},
                )
            )
        if deltas:
            await self._small_commit(
                space,
                deltas,
                rationale=f"resume interrupted import(s) {', '.join(resumed)} after a restart",
                trigger="restart",
                basis=tuple(BasisRef("import", import_id) for import_id in resumed),
            )

    # ------------------------------------------------------------------ open
    async def started(self, space: str, message: Message, *, seq: int) -> Handled:
        """Open the session: its record and the idle timer (one commit). A session that already
        has a record (its finish ran first and opened it, #384) is left as it is."""
        payload = ImportStartedPayload.model_validate(message.payload)
        key = (space, payload.import_id)
        existing = await self._commit.state.get(space, import_key(payload.import_id))
        if existing is not None:
            late = await self._small_commit(
                space,
                [],
                rationale=LATE_OPEN,
                trigger=message.id,
                basis=(BasisRef("event", message.id), BasisRef("import", payload.import_id)),
            )
            self._starts.pop(key, None)
            return late
        now = self._commit.clock()
        if key not in self._finishes:  # its finish is recorded: app events are not members
            self._open[space] = payload.import_id
        value: dict[str, Any] = {
            "status": "open",
            "source": payload.source,
            "expected": payload.expected,
            "started_seq": seq,
            "started_app": message.source.app,
            "started_at": now.isoformat(),
            "closed_at": None,
            "chunks": [],
            "chunks_done": 0,
            "events": 0,
            "entries_created": 0,
            "failures": [],
            "hooks_owed": None,
        }
        deltas = [
            Delta(key=import_key(payload.import_id), value=value),
            timer_record(
                idle_timer_id(payload.import_id),
                now + self._idle,
                "pending",
                {"kind": IMPORT_IDLE, "import_id": payload.import_id},
            ),
        ]
        decision_id = self._ids()

        async def build(version: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale=f"import session {payload.import_id} opened ({payload.source})",
                basis=(
                    BasisRef("event", message.id),
                    BasisRef("import", payload.import_id),
                    Cost().basis(),
                ),
                deltas=deltas,
                expected_version=version,
            )

        opened = await self._commit.apply(
            space,
            build,
            trigger=message.id,
            causation_id=message.id,
            correlation_id=message.correlation_id,
        )
        self._starts.pop(key, None)  # only once the open is committed: a retry still finds it
        return opened

    # ------------------------------------------------------------------ close
    async def finished(self, space: str, message: Message, *, seq: int) -> Handled:
        """``import.finished``: close the session at this message's ledger position."""
        import_id = str(message.payload.get("import_id", ""))
        self._release(space, import_id)
        key = (space, import_id)
        opening = self._starts.get(key)
        if opening is not None and opening[1] < seq:
            # Its ``import.started`` is recorded but not handled yet (the lock serialises the
            # two, it does not order them): open the session first (#384).
            await self.started(space, opening[0], seq=opening[1])
        closed = await self.close(
            space, import_id, close_seq=seq, trigger=message.id, causation=message
        )
        # Forgotten only on success: a retried finish (or a late start) still sees it.
        self._finishes.discard(key)
        return closed

    async def idle(self, trigger: TimerTrigger) -> Handled:
        """The idle timer: re-arm while members keep arriving, else close at the ledger head."""
        space = trigger.space
        import_id = str(trigger.payload.get("import_id", ""))
        record = await self._commit.state.get(space, import_key(import_id))
        key = trigger.payload.get("timer_key")
        fired = await self._commit.state.get(space, key) if isinstance(key, str) else None
        if (
            record is not None
            and record.value.get("status") == "open"
            and record.value.get("chunks")
        ):
            # The close had begun before a restart: resume it from the last committed chunk.
            self._release(space, import_id)
            return await self.close(
                space,
                import_id,
                close_seq=await self._ledger.head(space) + 1,
                trigger=f"timer:{trigger.timer_id}",
                causation=None,
            )
        if record is None or record.value.get("status") != "open":
            deltas = (
                [
                    Delta(
                        key=fired.key,
                        value=self._commit.timer_done(
                            dict(fired.value), status="discarded", at=self._commit.clock()
                        ),
                    )
                ]
                if fired is not None
                else []
            )
            return await self._small_commit(
                space,
                deltas,
                rationale=f"stale idle timer for import {import_id}",
                trigger=f"timer:{trigger.timer_id}",
            )
        head = await self._ledger.head(space)
        newest = await self._newest_member(
            space, started_seq=int(record.value["started_seq"]), head=head
        )
        now = self._commit.clock()
        if newest is not None and now - newest.recorded_at < self._idle:
            due = newest.recorded_at + self._idle
            deltas = [
                timer_record(
                    idle_timer_id(import_id),
                    due,
                    "pending",
                    {"kind": IMPORT_IDLE, "import_id": import_id},
                )
            ]
            return await self._small_commit(
                space,
                deltas,
                rationale=f"import {import_id} still receiving; idle timer re-armed",
                trigger=f"timer:{trigger.timer_id}",
            )
        self._release(space, import_id)
        return await self.close(
            space,
            import_id,
            close_seq=head + 1,
            trigger=f"timer:{trigger.timer_id}",
            causation=None,
        )

    async def fail(self, space: str, import_id: str, reason: str) -> None:
        """Close a session whose batch failed for good, so nothing stays held (plan §9.1)."""
        record = await self._commit.state.get(space, import_key(import_id))
        if record is None or record.value.get("status") != "open":
            return
        self._release(space, import_id)
        value = {**record.value, "status": "failed", "closed_at": self._commit.clock().isoformat()}
        value["failures"] = [*list(record.value.get("failures", [])), reason]
        timer = await self._commit.state.get(space, f"scheduler/timers/{idle_timer_id(import_id)}")
        deltas = [Delta(key=record.key, value=value)]
        if timer is not None and timer.value.get("status") == "pending":
            deltas.append(
                Delta(
                    key=timer.key,
                    value=self._commit.timer_done(
                        dict(timer.value), status="discarded", at=self._commit.clock()
                    ),
                )
            )
        await self._small_commit(
            space,
            deltas,
            rationale=f"import {import_id} failed: {reason}",
            trigger=f"import:{import_id}",
        )
        await self._finished_event(space, import_id, value)

    # ------------------------------------------------------------------ batch
    async def close(
        self, space: str, import_id: str, *, close_seq: int, trigger: str, causation: Message | None
    ) -> Handled:
        """Chunk the members once, ingest one chunk per commit (resumable), then close."""
        record = await self._commit.state.get(space, import_key(import_id))
        if record is None:
            decision_id = self._ids()
            return await self._small_commit(
                space,
                [],
                rationale=f"no import session {import_id}",
                trigger=trigger,
                decision_id=decision_id,
            )
        value = dict(record.value)
        if value.get("status") != "open":
            return await self._small_commit(
                space,
                [],
                rationale=f"import {import_id} is already {value.get('status')}",
                trigger=trigger,
            )
        chunks: list[list[str]] = [list(ids) for ids in value.get("chunks", [])]
        if not chunks:
            members = await self._members(space, int(value["started_seq"]), close_seq, import_id)
            chunks = [
                [message.id for message in part]
                for part in chunk(members, target_chars=self._target_chars)
            ]
            value["chunks"] = chunks
            value["events"] = len(members)
        done = int(value.get("chunks_done", 0))
        if "touched_entries" not in value:
            # Only pre-upgrade interrupted sessions need the historical scan, once.
            value["touched_entries"] = (
                sorted(await self._touched(space, chunks[:done])) if done else []
            )
        owed = value.get("hooks_owed")
        if isinstance(owed, dict) and self._owed_hooks is not None:
            # The previous attempt committed a chunk and stopped before its hooks ran (#373).
            await self._owed_hooks(space, int(owed["version"]), str(owed["trigger"]))
        value["hooks_owed"] = None
        handled: Handled | None = None
        for index in range(done, len(chunks)):
            if index > done and self._between_chunks is not None:
                # Every chunk before this one is committed: a user waiting on the space's lock
                # goes in now, not after the whole import (#688).
                await self._between_chunks(space)
            messages = await self._messages(space, chunks[index])
            decision_id = self._ids()
            proposal = await self._ingestor.ingest_chunk(
                space, messages, import_id=import_id, decision_id=decision_id
            )
            value["chunks_done"] = index + 1
            if proposal.skipped is not None:
                value["failures"] = [
                    *list(value.get("failures", [])),
                    f"chunk {index + 1}: {proposal.skipped}",
                ]
                handled = await self._small_commit(
                    space,
                    [Delta(key=record.key, value=dict(value))],
                    rationale=(
                        f"could not ingest chunk {index + 1} of import {import_id} "
                        f"because {proposal.skipped}"
                    ),
                    trigger=trigger,
                    decision_id=decision_id,
                )
                await self._commit.committer.failure_event(
                    space, trigger=trigger, reason=proposal.skipped, decision_id=decision_id
                )
            else:
                handled = await self._chunk_commit(
                    space,
                    proposal,
                    record.key,
                    value,
                    decision_id=decision_id,
                    trigger=trigger,
                    owes_hooks=self._after_entries is not None,
                )
                if self._after_entries is not None:
                    handled = await self._after_entries(space, handled, trigger)
                # Persisted by the next chunk's commit or the close.
                value["hooks_owed"] = None
            await self._commit.committer.emit(
                space,
                PPMA_IMPORT_PROGRESS,
                {"import_id": import_id, "chunks_done": index + 1, "chunks_total": len(chunks)},
                target=str(value.get("started_app") or "") or None,
                message_id=emitted_id(f"import:{import_id}", PPMA_IMPORT_PROGRESS, index),
            )
        value["status"] = "closed"
        value["closed_at"] = self._commit.clock().isoformat()
        # Counted from state, not from this run: a resumed close must not forget the chunks a
        # previous attempt committed (plan §9.1 rule 1).
        created = len(value["touched_entries"])
        value["entries_created"] = created
        decision_id = self._ids()
        deltas = [
            Delta(key=record.key, value=dict(value)),
            wake_delta(decision_id, ("batch_finished",), (import_id,), self._commit.clock()),
        ]
        timer = await self._commit.state.get(space, f"scheduler/timers/{idle_timer_id(import_id)}")
        if timer is not None and timer.value.get("status") == "pending":
            deltas.append(
                Delta(
                    key=timer.key,
                    value=self._commit.timer_done(
                        dict(timer.value), status="discarded", at=self._commit.clock()
                    ),
                )
            )
        handled = await self._small_commit(
            space,
            deltas,
            rationale=f"import {import_id} finished: {len(chunks)} chunk(s), {created} entries",
            trigger=trigger,
            decision_id=decision_id,
            basis=(BasisRef("import", import_id),),
            causation=causation,
        )
        await self._finished_event(space, import_id, value)
        return handled

    async def _touched(self, space: str, chunks: Sequence[Sequence[str]]) -> set[str]:
        """How many entries carry evidence from the session's events (created or reinforced)."""
        members = {message_id for part in chunks for message_id in part}
        entries = await self._commit.entries(space)
        touched = {
            entry.entry_id
            for entry in entries.values()
            if any(replica.event_id in members for replica in entry.evidence)
        }
        for record in await self._commit.state.list(space, prefix=EVIDENCE):
            if record.value["event_id"] in members:
                # The first component is escaped, so an id containing '/' stays isolated.
                touched.add(unquote(record.key.removeprefix(EVIDENCE).split("/", 1)[0]))
        return touched

    async def _chunk_commit(
        self,
        space: str,
        proposal: SurfaceProposal,
        session_key: str,
        session: dict[str, Any],
        *,
        decision_id: str,
        trigger: str,
        owes_hooks: bool,
    ) -> Handled:
        """Commit one chunk's proposal with the session record; reapply on a newer version.

        With ``owes_hooks`` and an entry change the session record names the hooks this commit
        owes: its trigger and the version it commits (one more than the version it is built on).
        """
        current = proposal
        prior_touched = set(session["touched_entries"])

        async def build(version: int) -> ActivationDecision:
            nonlocal current
            if current.replay is not None and version != await self._commit.state.version(space):
                current = await self._ingestor.reapply(
                    current, fresh=await self._commit.entries(space)
                )
            # Only a commit that changes entries owes hooks, as in ``Events.after_entries``.
            touched = any(delta.key.startswith("surface/entries/") for delta in current.deltas)
            members = {message_id for part in session["chunks"] for message_id in part}
            session["touched_entries"] = sorted(
                prior_touched
                | {
                    delta.key.removeprefix("surface/entries/")
                    for delta in current.deltas
                    if delta.key.startswith("surface/entries/")
                    and delta.value is not None
                    and any(
                        replica["event_id"] in members
                        for replica in delta.value.get("evidence", [])
                    )
                }
            )
            owed = {"trigger": trigger, "version": version + 1} if owes_hooks and touched else None
            record = Delta(key=session_key, value={**session, "hooks_owed": owed})
            return decision(
                decision_id,
                rationale=current.rationale,
                basis=current.basis,
                deltas=(*current.deltas, record),
                expected_version=version,
            )

        return await self._commit.apply(space, build, trigger=trigger, attempts=3)

    async def _finished_event(self, space: str, import_id: str, value: dict[str, Any]) -> None:
        await self._commit.committer.emit(
            space,
            PPMA_IMPORT_FINISHED,
            {
                "import_id": import_id,
                "events": int(value.get("events", 0)),
                "entries_created": int(value.get("entries_created", 0)),
                "failures": list(value.get("failures", [])),
            },
            target=str(value.get("started_app") or "") or None,
            message_id=emitted_id(f"import:{import_id}", PPMA_IMPORT_FINISHED),
        )

    async def _members(
        self, space: str, started_seq: int, close_seq: int, import_id: str
    ) -> list[Message]:
        members: list[Message] = []
        after = started_seq
        while True:
            page = await self._ledger.read(space, after=after, limit=PAGE)
            if not page:
                break
            for entry in page:
                if entry.seq >= close_seq:
                    return members
                message = entry.message
                if is_member(message) or (
                    message.correlation_id == import_id and is_member(message)
                ):
                    members.append(message)
            after = page[-1].seq
        return members

    async def _newest_member(
        self, space: str, *, started_seq: int, head: int
    ) -> LedgerEntry | None:
        """The newest session member recorded after ``started_seq``, scanning back from ``head``.

        The ledger's last entry may be an outcome or a user event that is not a member; the
        idle rule asks when the last *member* arrived.
        """
        upper = head
        while upper > started_seq:
            lower = max(started_seq, upper - PAGE)
            page = await self._ledger.read(space, after=lower, limit=upper - lower)
            for entry in reversed(page):
                if is_member(entry.message):
                    return entry
            upper = lower
        return None

    async def _messages(self, space: str, ids: Sequence[str]) -> list[Message]:
        found: list[Message] = []
        for message_id in ids:
            entry = await self._ledger.get(space, message_id)
            if entry is not None:
                # #1123 review F14: batch intake repairs a newest-report record too.
                await self._commit.committer.note_changeability(entry.message)
                found.append(entry.message)
        return found

    async def _small_commit(
        self,
        space: str,
        deltas: list[Delta],
        *,
        rationale: str,
        trigger: str,
        decision_id: str | None = None,
        basis: tuple[BasisRef, ...] = (),
        causation: Message | None = None,
    ) -> Handled:
        chosen = decision_id or self._ids()

        async def build(version: int) -> ActivationDecision:
            # Bookkeeping decisions (session open/late/resume/finish) ask no model; the zero
            # cost says so, so provenance_complete sees a cost ref on every moved decision
            # (#2309).
            refs = basis if any(item.kind == "cost" for item in basis) else (*basis, Cost().basis())
            return decision(
                chosen, rationale=rationale, basis=refs, deltas=deltas, expected_version=version
            )

        return await self._commit.apply(
            space,
            build,
            trigger=trigger,
            causation_id=causation.id if causation else None,
            correlation_id=causation.correlation_id if causation else None,
        )
