"""The connector's work while linked: report changes, run commands, ask when needed.

The App SDK (:class:`ppma_bridge.sdk.AppRuntime`) owns the manifest, the command stream, the
execution policy, at-most-once command handling and one durable outcome per command. This module
adds only what is Outlook's: an async poll that senses Calendar and To Do through the Graph store
and queues the events in the same transaction as the new snapshot, and the dialog loop that
answers asked commands (``dialogs.py``). History is one import session on first link; later edits
of a PPMA-created item name the creating command as their cause. The SDK's reset-on-other-PPMA
hook senses history again when the connector is linked to another PPMA install (#554).
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from ppma_bridge.client import ContractClient
from ppma_bridge.sdk import AppRuntime, ImportItem, accept, reject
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

from ppma_outlook import tools
from ppma_outlook.local_state import State, load_state, prepare, save_state
from ppma_outlook.manifest import APP, MANIFEST, VERSION
from ppma_outlook.store import Store
from ppma_outlook.sync import Change, Snapshot, diff, history

logger = logging.getLogger(__name__)

PAST = timedelta(days=30)
"""Sensing window into the past (and for completed tasks)."""
FUTURE = timedelta(days=60)
"""Sensing window into the future."""
CONFIRM_INTERVAL = 2.0
"""Seconds between passes of the confirmation dialog loop."""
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
            prepare(conn)
            self.state: State = load_state(conn)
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
        self._pending_reset = False
        """Set by the reset hook; the next poll takes the reset into memory only if the
        install switch committed, by re-reading the saved state (#630)."""

    def close(self) -> None:
        """Close the runtime's durable store."""
        self.runtime.close()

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

    # ---------------------------------------------------------------- sensing

    async def _read(self) -> Snapshot:
        """Read the sensing window: every calendar's events, every list's still-relevant tasks."""
        now = self.clock()
        events = await self.store.events(now - PAST, now + FUTURE)
        tasks = await self.store.tasks(now - PAST)
        return Snapshot({e.id: e for e in events}, {t.id: t for t in tasks})

    async def _still_exists(self, kind: str, item_id: str) -> bool:
        """Did an item that left the snapshot really vanish, or only leave the window?"""
        if kind == "event":
            return await self.store.event(item_id) is not None
        known = self.state.snapshot.tasks.get(item_id)
        return known is not None and await self.store.task(item_id, known.list_id) is not None

    def _queue(self, conn: sqlite3.Connection, changes: list[Change], session: str | None) -> None:
        """Queue the changes in the caller's transaction; history as one SDK import session."""
        if session is not None:
            items = [
                ImportItem(type=change.type, payload=change.payload, occurred_at=change.occurred_at)
                for change in changes
            ]
            self.runtime.queue_import(conn, "calendar and tasks history", items, import_id=session)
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
            now = self.clock()
            writes = self.state.writes
            generation = self._generation
            previous = Snapshot(dict(self.state.snapshot.events), dict(self.state.snapshot.tasks))
            created_by = dict(self.state.created_by)
            current = await self._read()
            if first:
                changes = history(current, now)
            else:
                changes = await diff(
                    previous,
                    current,
                    still_exists=self._still_exists,
                    created_by=created_by,
                    now=now,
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
        await asyncio.gather(self.poll_loop(), self.confirm_loop())
