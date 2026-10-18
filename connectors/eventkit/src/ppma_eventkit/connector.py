"""The connector's work while linked: report changes, run commands, ask when needed.

The App SDK (:class:`ppma_bridge.sdk.AppRuntime`) owns the manifest, the command stream, the
execution policy, at-most-once command handling and one durable outcome per command. This module
adds only what is EventKit's: a poll that senses the Calendar and Reminders and queues the events
in the same transaction as the new snapshot, and the dialog loop that answers asked commands
(``dialogs.py``). History is one import session on first link; later edits of a PPMA-created item
name the creating command as their cause. Linking to another PPMA install imports history again.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
from ppma_bridge.client import ContractClient, StreamFrame
from ppma_bridge.client.client import STREAM_READ_TIMEOUT
from ppma_bridge.client.sse import parse_sse
from ppma_bridge.sdk import AppRuntime, CommandState, accept, reject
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
from ppma_bridge.sdk.pairing import Connection, NativePairing

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.standard import (
    IMPORT_FINISHED,
    IMPORT_STARTED,
    ImportFinishedPayload,
    ImportStartedPayload,
)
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

PAST = timedelta(days=30)
"""Sensing window into the past (and for completed reminders)."""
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


class EventKitClient(ContractClient):
    """The SDK client, skipping an unreadable stream frame instead of reconnecting forever."""

    async def stream_frames(
        self, *, last_event_id: str | None = None
    ) -> AsyncIterator[StreamFrame]:
        """Yield this app's command frames; drop a bad frame and any command for another app."""
        # Remove with #550 (the SDK skips a bad frame itself).
        headers = {"Last-Event-ID": last_event_id} if last_event_id is not None else {}
        try:
            async with self._client.stream(
                "GET",
                f"/v0/spaces/{self._space}/stream",
                params={"app": self._app},
                headers=headers,
                timeout=httpx.Timeout(self._timeout, read=STREAM_READ_TIMEOUT),
            ) as response:
                response.raise_for_status()
                self.stream_connected = True
                self.last_seen_at = datetime.now(UTC)
                async for event in parse_sse(self._observed_lines(response)):
                    try:
                        message = Message.model_validate_json(event.data)
                    except ValueError as exc:
                        logger.error("Skipping an unreadable stream frame %s (%s).", event.id, exc)
                        continue
                    if message.is_command and message.target != self._app:
                        continue
                    yield StreamFrame(id=event.id, message=message)
        finally:
            self.stream_connected = False


class EventKitPairing(NativePairing):
    """The SDK's pairing, with this connector's resilient command client."""

    def _client_for(self, body: Connection) -> ContractClient:
        return EventKitClient(
            body.ppma_url,
            body.token.get_secret_value(),
            space=body.space,
            app=self.manifest.app,
            app_version=self.manifest.version,
            trust_env=False,
        )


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
        self.pairing = EventKitPairing(
            self.runtime, MANIFEST, data_dir / "app.db", address, kind="connector"
        )
        tools.register(self.runtime, store, self.state, self.asker)
        self.lock = asyncio.Lock()
        self.seen: set[str] = set()
        self.later = Snooze()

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
        row carries a stand-in command naming it. Until the SDK has a hook for this (#554).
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

    def _reimport(self, ppma_url: str) -> None:
        """Another PPMA install: its memory has none of this history, so import it again."""
        with self.runtime.transaction() as conn:
            self.state.linked_to = ppma_url
            self.state.imported = False
            self.state.snapshot = Snapshot()
            self.state.created_by = {}
            save_state(conn, self.state)
        logger.info("Linked to another PPMA (%s); importing history again.", ppma_url)

    def _queue(
        self, conn: sqlite3.Connection, changes: list[Change], now: datetime, session: str | None
    ) -> None:
        """Queue the changes as events in the caller's transaction, one import session first."""
        if session is not None:
            started = ImportStartedPayload(
                import_id=session,
                source="calendar and reminders history",
                expected=len(changes),
            )
            finished = ImportFinishedPayload(import_id=session, count=len(changes))
            self.runtime.queue_event(
                conn,
                IMPORT_STARTED,
                started.model_dump(mode="json"),
                occurred_at=now,
                correlation_id=session,
            )
            for change in changes:
                self.runtime.queue_event(
                    conn,
                    change.type,
                    change.payload,
                    occurred_at=change.occurred_at,
                    correlation_id=session,
                )
            self.runtime.queue_event(
                conn,
                IMPORT_FINISHED,
                finished.model_dump(mode="json"),
                occurred_at=now,
                correlation_id=session,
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

    async def sync(self, *, ppma_url: str | None = None) -> int:
        """Report history (first time) or what changed; return how many changes were queued."""
        async with self.lock:
            if ppma_url is not None and self.state.linked_to != ppma_url:
                self._reimport(ppma_url)
            first = not self.state.imported
            now = self.clock()
            writes = self.state.writes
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
                )
            if self.state.writes != writes:
                # A command changed the store while this pass read it: its snapshot may predate
                # that change, and saving it would report PPMA's own item as news next time.
                logger.info("A command ran during this poll; sensing again next time.")
                return 0
            session = self.runtime.new_id(now) if first else None
            with self.runtime.transaction() as conn:
                self._queue(conn, changes, now, session)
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
        connection = self.pairing.connection
        try:
            await self.sync(ppma_url=connection.ppma_url if connection is not None else None)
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
