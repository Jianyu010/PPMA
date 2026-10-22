"""The connector's work while linked: report changes, run commands, ask when needed.

The App SDK (:class:`ppma_bridge.sdk.AppRuntime`) owns the manifest, the command stream, the
execution policy, at-most-once command handling and one durable outcome per command. This module
adds only what is EventKit's: a poll that senses the Calendar and Reminders and queues the events
in the same transaction as the new snapshot, and the dialog loop that answers asked commands
(``dialogs.py``). History is one import session on first link; later edits of a PPMA-created item
name the creating command as their cause. The SDK's reset-on-other-PPMA hook senses history again
when the connector is linked to another PPMA install (#554).
"""

from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime, CommandState, ImportItem, accept, reject
from ppma_bridge.sdk.dialogs import (
    ALLOW,
    DONT_ALLOW,
    LATER,
    Asker,
    NoAnswer,
    NullAsker,
    Snooze,
    confirm_question,
)
from ppma_bridge.sdk.pairing import NativePairing

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.write_scope import WriteTargetInfo
from ppma_eventkit import tools
from ppma_eventkit.local_state import (
    Legacy,
    State,
    finish_migration,
    load_state,
    migrate,
    save_state,
)
from ppma_eventkit.manifest import APP, MANIFEST, VERSION
from ppma_eventkit.store import Store
from ppma_eventkit.sync import Change, Snapshot, diff, history

logger = logging.getLogger(__name__)

_PATH_SAFE = re.compile(r"[A-Za-z0-9._:@+-]{1,128}")
"""What a calendar id must look like to be reported (the contract's ``WriteTargetInfo.id``)."""

PAST = timedelta(days=30)
"""Sensing window into the past (and for completed reminders)."""
FUTURE = timedelta(days=60)
"""Sensing window into the future."""
CONFIRM_INTERVAL = 2.0
"""Seconds between passes of the confirmation dialog loop."""
SCOPE_INTERVAL = 5.0
"""Seconds between reads of the owner's write switches: switching a calendar off takes effect
within a few seconds."""
SCOPE_STALE = 120.0
"""After this long without reading PPMA's switches, every calendar but PPMA's own is closed."""
REVEAL = timedelta(days=14)
"""After a switch flips, events starting within this long are reported again with ``writable``."""
MAX_TARGETS = 500
"""The most calendars the contract lets one report carry."""
MAX_DIALOG = 3600.0
"""Longest a confirmation dialog waits: an hour, however far off the deadline."""


class _Clock:
    """Adapt the connector's ``Callable[[], datetime]`` clock to the SDK's ``Clock`` port."""

    def __init__(self, now: Callable[[], datetime]) -> None:
        self._now = now

    def now(self) -> datetime:
        """Return the connector's current instant."""
        return self._now()


class Connector:
    """Owns the store, the SDK runtime and the link; the poll senses what changed."""

    def __init__(
        self,
        store: Store,
        data_dir: Path,
        address: str,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        poll_seconds: float = 30.0,
        asker: Asker | None = None,
    ) -> None:
        self.store = store
        self.clock = clock
        self.poll_seconds = poll_seconds
        self.asker: Asker = asker or NullAsker()
        self.placeholder = ContractClient(
            "http://127.0.0.1:8765",
            "unpaired",
            space="me",
            app=APP,
            app_version=VERSION,
            trust_env=False,
        )
        self.runtime = AppRuntime(
            MANIFEST, self.placeholder, data_dir / "app.db", clock=_Clock(clock)
        )
        with self.runtime.transaction() as conn:
            legacy = migrate(data_dir, conn)
            if legacy is not None:
                self._requeue(conn, legacy.outbox)
                self._handled(conn, legacy)
            self.state: State = load_state(conn)
        if legacy is not None:
            finish_migration(data_dir)
            logger.info(
                "Moved an earlier install's state into the SDK store "
                "(%d unsent messages and %d handled commands kept).",
                len(legacy.outbox),
                len(legacy.outcomes),
            )
        self.pairing = NativePairing(
            self.runtime, MANIFEST, data_dir / "app.db", address, kind="connector"
        )
        self.runtime.on_new_install(self._reset_sensing)
        tools.register(self.runtime, store, self.state, self.asker)
        self.lock = asyncio.Lock()
        self.seen: set[str] = set()
        self.later = Snooze()
        self._generation = 0
        """Bumped by a move to another PPMA install; a poll that overlapped one is dropped and
        redone (#630)."""
        self._reported: list[WriteTargetInfo] | None = None
        self._allowed: set[str] = set()
        self._synced_blind = False
        """A poll reported events before any read of the switches (it saw every calendar closed)."""
        self._writable_changed = False
        """A switch flipped: events starting soon are reported again with their new ``writable``."""
        self._scope_read_at: datetime | None = None
        self._pending_reset = False
        """Set by the reset hook; the next poll takes the reset into memory only if the
        install switch committed, by re-reading the saved state (#630)."""

    def _reset_sensing(self, conn: sqlite3.Connection) -> None:
        """Linked to another PPMA install: its memory has none of this history (#554).

        Runs inside the SDK's install-switch transaction, which also drops the old install's
        commands, outcomes and pending events, so the next poll senses history again. The
        reset is written to the transaction and flagged pending; memory follows only at the
        start of the next poll, by re-reading the saved state, so a switch that rolls back
        after the hook (the SDK still writes the linked-install row) leaves memory and the
        database as they were instead of re-importing history to the old install (#630).
        The generation bump makes a poll that is mid-read discard its result instead of
        committing it over the reset.
        """
        self._generation += 1
        self._reported = None  # the new install has not heard this machine's calendars
        # Nothing the old install switched on carries over: fail closed until the new one answers.
        self._allowed = set()
        self._writable_changed = False
        self._scope_read_at = None
        self.store.set_allowed(())
        reset = State()  # no snapshot, no created items: the new install knows none of it
        save_state(conn, reset)
        self._pending_reset = True

    def _adopt_pending_reset(self) -> None:
        """Take a pending install-switch reset into memory once the switch settled (#630).

        Whether the switch's transaction committed or rolled back is visible only in the
        database, so memory re-reads the saved state: the reset when it committed, the
        previous state (plus anything commands changed in between) when it rolled back.
        """
        if not self._pending_reset:
            return
        with self.runtime.transaction() as conn:
            fresh = load_state(conn)
        self._pending_reset = False  # only once the read succeeded (review F4)
        self.state.snapshot = fresh.snapshot
        self.state.created_by = fresh.created_by
        self.state.imported = fresh.imported

    def _requeue(self, conn: sqlite3.Connection, outbox: list[dict[str, object]]) -> None:
        """Queue an earlier install's unsent messages again, with their own ids (PPMA dedupes)."""
        for raw in outbox:
            try:
                message = Message.model_validate(raw)
                self.runtime.queue_event(
                    conn,
                    message.type,
                    dict(message.payload),
                    message.resources,
                    occurred_at=message.occurred_at,
                    correlation_id=message.correlation_id,
                    message_id=message.id,
                    causation_id=message.causation_id,
                )
            except Exception as exc:  # unreadable, or no longer valid against the manifest
                logger.warning("Dropped an unreadable unsent message from state.json (%s).", exc)

    def _handled(self, conn: sqlite3.Connection, legacy: Legacy) -> None:
        """Record the earlier install's commands as handled, each with its saved outcome.

        The SDK's at-most-once store starts empty, so without this a command the earlier install
        ran but whose outcome never reached PPMA would run again when PPMA redelivers it. Written
        straight into the SDK's ``commands`` table as terminal rows (the shape ``_replay`` reads:
        a redelivered command re-posts its outcome, same id); the command itself is gone, so its
        row carries a stand-in command naming it. The SDK's #554 hook covers a move to another
        PPMA install; nothing in it records a foreign outcome, so this stays.
        """
        for raw in legacy.outcomes:
            try:
                outcome = Message.model_validate(raw)
                command_id = outcome.causation_id
                if command_id is None:
                    continue
                stand_in = Message(
                    id=command_id,
                    kind=Kind.COMMAND,
                    type=f"{APP}.migrated_command",
                    space=outcome.space,
                    source=Source(app="ppma", app_version="0"),
                    target=APP,
                    occurred_at=outcome.occurred_at,
                    expires_at=outcome.occurred_at + timedelta(seconds=1),
                    confidence=0.0,
                    rationale="Handled by an earlier version of this connector.",
                    decision_id=command_id,
                    payload={},
                )
            except Exception as exc:  # an unreadable saved outcome: nothing to carry over
                logger.warning("Dropped an unreadable saved outcome from state.json (%s).", exc)
                continue
            conn.execute(
                "INSERT OR IGNORE INTO commands (space, command_id, type, state, command_json, "
                "expires_at, outcome_id, outcome_json) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    outcome.space,
                    command_id,
                    stand_in.type,
                    CommandState.TERMINAL.value,
                    stand_in.model_dump_json(),
                    stand_in.expires_at.isoformat() if stand_in.expires_at else None,
                    outcome.id,
                    outcome.model_dump_json(),
                ),
            )

    def close(self) -> None:
        """Close the runtime's durable store."""
        self.runtime.close()

    # ---------------------------------------------------------------- sensing

    async def _read(self) -> Snapshot:
        """Read the window from the store, off the event loop (EventKit calls block)."""
        now = self.clock()

        def read() -> Snapshot:
            events = self.store.events(now - PAST, now + FUTURE)
            reminders = self.store.reminders(now - PAST)
            return Snapshot({e.id: e for e in events}, {r.id: r for r in reminders})

        return await asyncio.to_thread(read)

    def _exists(self, kind: str, item_id: str) -> bool:
        found = self.store.event(item_id) if kind == "event" else self.store.reminder(item_id)
        return found is not None

    def _queue(self, conn: sqlite3.Connection, changes: list[Change], session: str | None) -> None:
        """Queue the changes in the caller's transaction; history as one SDK import session."""
        if session is not None:
            items = [
                ImportItem(type=change.type, payload=change.payload, occurred_at=change.occurred_at)
                for change in changes
            ]
            self.runtime.queue_import(
                conn, "calendar and reminders history", items, import_id=session
            )
            return
        for change in changes:
            self.runtime.queue_event(
                conn,
                change.type,
                change.payload,
                occurred_at=change.occurred_at,
                causation_id=change.caused_by,
            )

    async def sync(self) -> int:
        """Report history (first time) or what changed; return how many changes were queued."""
        async with self.lock:
            self._adopt_pending_reset()
            first = not self.state.imported
            reveal = self._writable_changed
            now = self.clock()
            writes = self.state.writes
            generation = self._generation
            previous = Snapshot(
                dict(self.state.snapshot.events), dict(self.state.snapshot.reminders)
            )
            created_by = dict(self.state.created_by)
            current = await self._read()
            if first:
                changes = history(current, now)
            else:
                changes = await asyncio.to_thread(
                    diff,
                    previous,
                    current,
                    still_exists=self._exists,
                    created_by=created_by,
                    now=now,
                    reveal=(now, now + REVEAL) if self._writable_changed else None,
                )
            if self.state.writes != writes:
                # A command changed the store while this pass read it: its snapshot may predate
                # that change, and saving it would report PPMA's own item as news next time.
                logger.info("A command ran during this poll; sensing again next time.")
                return 0
            if self._generation != generation:
                # A move to another PPMA install reset the sensing state while this pass read
                # the store: committing now would overwrite the reset (and its snapshot) and
                # lose the new install's history import.
                logger.info("The linked install changed during this poll; sensing again next time.")
                return 0
            session = self.runtime.new_id(now) if first else None
            with self.runtime.transaction() as conn:
                self._queue(conn, changes, session)
                self.state.snapshot = current
                self.state.imported = True
                save_state(conn, self.state)
            if first or reveal:
                self._writable_changed = False
            if self._scope_read_at is None and (first or changes):
                self._synced_blind = True
            await self.runtime.deliver_outbox()
            return len(changes)

    async def poll_once(self) -> None:
        """One poll pass, only while the pairing's client is connected."""
        client = self.pairing.client
        if client is None or not client.stream_connected:
            return
        try:
            await self.sync()
        except Exception:
            logger.exception("Sync with PPMA failed; retrying on the next poll.")

    async def poll_loop(self) -> None:
        """Sense until cancelled; every ``poll_seconds`` while linked."""
        while True:
            await self.poll_once()
            await asyncio.sleep(self.poll_seconds)

    # ---------------------------------------------------------------- write scope

    async def refresh_scope(self) -> None:
        """Learn which calendars the owner switched on, from PPMA (ADR-0037 Amendment 1).

        The switches live in PPMA, set only by the owner; nothing on this machine can open a
        calendar. The calendars are reported when they change and the switches read every few
        seconds. Without a read for ``SCOPE_STALE`` seconds every calendar but PPMA's own closes.
        """
        now = self.clock()
        client = self.pairing.client
        try:
            if client is None:
                raise ConnectionError("not linked")
            async with self.lock:  # EventKit calls are serialized with the poll's reads
                calendars = await asyncio.to_thread(self.store.calendars)
            infos = sorted(
                (
                    WriteTargetInfo(id=c.id, title=c.title[:200], group=c.account[:200] or None)
                    for c in calendars
                    if c.title and _PATH_SAFE.fullmatch(c.id)
                ),
                key=lambda info: info.id,  # EventKit's order is not stable
            )[:MAX_TARGETS]
            if infos != self._reported:
                scope = await client.report_write_targets(infos)
                self._reported = infos
            else:
                scope = await client.write_scope()
                if infos and not any(a.app == APP and a.targets for a in scope.apps):
                    # PPMA holds none of them (another install, or its state was reset).
                    scope = await client.report_write_targets(infos)
        except Exception:
            if self._scope_read_at is None or (now - self._scope_read_at).total_seconds() > (
                SCOPE_STALE
            ):
                self.store.set_allowed(())
                if self._allowed:
                    self._allowed = set()
                    self._writable_changed = True  # the close is a flip too: say so once
            logger.info("Could not read PPMA's calendar switches; keeping the last ones.")
            return
        allowed = {t.id for a in scope.apps if a.app == APP for t in a.targets if t.allowed}
        async with self.lock:  # never lands in the middle of a poll's read and diff
            first_read = self._scope_read_at is None
            # A first read is a flip only if events were already reported without it; right
            # after a restart nothing was, and the saved snapshot keeps no ``writable``.
            if allowed != self._allowed and not (first_read and not self._synced_blind):
                self._writable_changed = True
            self._allowed = allowed
            self.store.set_allowed(allowed)
            self._scope_read_at = now

    async def scope_loop(self) -> None:
        """Read the owner's switches until cancelled."""
        while True:
            await self.refresh_scope()
            await asyncio.sleep(SCOPE_INTERVAL)

    # ---------------------------------------------------------------- dialogs

    async def confirm_pending(self) -> None:
        """Show each asked command; Allow/Don't allow answers it, anything else asks again later.

        *Ask me later* waits ten minutes before the command is shown again.
        """
        pending = self.runtime.pending_confirmations()
        ids = {confirmation.command_id for confirmation in pending}
        self.seen &= ids  # forget answered ones
        self.later.keep(ids)
        for confirmation in pending:
            now = self.clock().timestamp()
            if confirmation.command_id in self.seen or not self.later.due(
                confirmation.command_id, now
            ):
                continue
            self.seen.add(confirmation.command_id)
            tool = MANIFEST.tool(confirmation.tool)
            question = confirm_question(
                tool.description if tool is not None else confirmation.tool,
                confirmation.args,
                rationale=confirmation.rationale,
                decision_id=confirmation.decision_id,
                space=confirmation.space,
            )
            timeout = tools.seconds_left(confirmation.expires_at, self.clock(), MAX_DIALOG)
            try:
                answer = await self.asker.choose(
                    question.heading,
                    question.prompt,
                    question.choices,
                    timeout,
                    kind="decision",
                    why=question.why,
                    app=APP,
                )
            except NoAnswer:
                # Timed out (dialogs wait at most an hour) or no dialogs here: nobody answered.
                # Show it again on a later pass; the SDK expires it at its deadline.
                self.seen.discard(confirmation.command_id)
                continue
            try:
                if answer == ALLOW:
                    await self.runtime.confirm(confirmation.command_id, accept)
                elif answer == DONT_ALLOW:
                    await self.runtime.confirm(confirmation.command_id, reject)
                else:
                    # Closed without a choice or put off: silence is not a refusal; ask again.
                    if answer == LATER:
                        self.later.later(confirmation.command_id, self.clock().timestamp())
                    self.seen.discard(confirmation.command_id)
            except KeyError:
                # It expired (or was answered elsewhere) while the dialog was open.
                logger.info("Confirmation %s was no longer pending.", confirmation.command_id)

    async def confirm_loop(self) -> None:
        """Show pending confirmations until cancelled."""
        while True:
            try:
                await self.confirm_pending()
            except Exception:
                logger.exception("Showing a confirmation failed; trying again shortly.")
            await asyncio.sleep(CONFIRM_INTERVAL)

    async def run(self) -> None:
        """Poll and ask until cancelled."""
        await self.refresh_scope()  # the first history import already knows what is writable
        await asyncio.gather(self.poll_loop(), self.confirm_loop(), self.scope_loop())
