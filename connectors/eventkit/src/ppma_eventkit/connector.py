"""The connector's work while linked: report changes, run commands, never twice.

First link: one import session with everything in the window, each item at its creation time.
After that: a short poll compares snapshots and posts what changed. The snapshot read before the
history is the cursor, so nothing falls between history and live changes. What is about to be
posted is saved first (the outbox), together with the new snapshot; if the POST fails, the next
poll re-posts the same messages with the same ids, which PPMA dedupes, so every change is
reported once even across failures and restarts. Commands run in the
order they arrive; each outcome is saved before it is posted, so a redelivered command gets the
same outcome again (same message id, which PPMA dedupes) instead of a second execution.
"""

import asyncio
import logging
from collections.abc import Callable, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.standard import (
    COMMAND_OUTCOME,
    IMPORT_FINISHED,
    IMPORT_STARTED,
    ImportFinishedPayload,
    ImportStartedPayload,
)
from ppma_eventkit.client import ContractClient, Frame
from ppma_eventkit.manifest import APP, MANIFEST, VERSION
from ppma_eventkit.state import State, StateFile
from ppma_eventkit.store import Event, Store
from ppma_eventkit.sync import Change, Snapshot, diff, history
from ppma_eventkit.tools import Done, Executor

logger = logging.getLogger(__name__)

PAST = timedelta(days=30)
"""Sensing window into the past (and for completed reminders)."""
FUTURE = timedelta(days=60)
"""Sensing window into the future."""
CHUNK = 100
"""Messages per POST: the contract's ``MessageBatch`` limit."""


class Connector:
    """Owns the state; the pairing hands it a client when linked and takes it back on unlink."""

    def __init__(
        self,
        store: Store,
        state_file: StateFile,
        *,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        poll_seconds: float = 30.0,
    ) -> None:
        self.store = store
        self.state_file = state_file
        self.state: State = state_file.load()
        self.clock = clock
        self.poll_seconds = poll_seconds
        self.executor = Executor(store, MANIFEST, clock)
        self.lock = asyncio.Lock()

    def _message(
        self,
        client: ContractClient,
        type_: str,
        payload: dict[str, Any],
        occurred_at: datetime,
        **envelope: Any,
    ) -> Message:
        return Message(
            id=new_ulid(),
            kind=Kind.EVENT,
            type=type_,
            space=client.space,
            source=Source(app=APP, app_version=VERSION),
            occurred_at=occurred_at,
            payload=payload,
            **envelope,
        )

    async def _post(self, client: ContractClient, messages: Sequence[Message]) -> None:
        for start in range(0, len(messages), CHUNK):
            await client.post(messages[start : start + CHUNK])

    async def snapshot(self) -> Snapshot:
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

    async def _flush(self, client: ContractClient) -> None:
        """Post the outbox, then empty it; a failure leaves it for the next poll."""
        if self.state.outbox:
            await self._post(client, [Message.model_validate(m) for m in self.state.outbox])
            self.state.outbox = []
            self.state_file.save(self.state)

    async def sync(self, client: ContractClient) -> int:
        """Post history (first time) or what changed since the last snapshot; return the count."""
        async with self.lock:
            await self._flush(client)
            current = await self.snapshot()
            now = self.clock()
            if not self.state.imported:
                changes = history(current, now)
                messages = self._import(client, changes, now)
            else:
                changes = await asyncio.to_thread(
                    diff,
                    self.state.snapshot,
                    current,
                    still_exists=self._exists,
                    created_by=self.state.created_by,
                    now=now,
                )
                messages = [self._change(client, c) for c in changes]
            self.state.snapshot = current
            self.state.imported = True
            self.state.outbox = [m.model_dump(mode="json") for m in messages]
            self.state_file.save(self.state)
            await self._flush(client)
            return len(changes)

    def _change(self, client: ContractClient, change: Change) -> Message:
        return self._message(
            client, change.type, change.payload, change.occurred_at, causation_id=change.caused_by
        )

    def _import(
        self, client: ContractClient, changes: list[Change], now: datetime
    ) -> list[Message]:
        session = new_ulid()
        started = ImportStartedPayload(
            import_id=session, source="calendar and reminders history", expected=len(changes)
        )
        finished = ImportFinishedPayload(import_id=session, count=len(changes))
        messages = [
            self._message(
                client, IMPORT_STARTED, started.model_dump(mode="json"), now, correlation_id=session
            ),
            *(
                self._message(client, c.type, c.payload, c.occurred_at, correlation_id=session)
                for c in changes
            ),
            self._message(
                client,
                IMPORT_FINISHED,
                finished.model_dump(mode="json"),
                now,
                correlation_id=session,
            ),
        ]
        return messages

    async def handle(self, client: ContractClient, frame: Frame) -> None:
        """Run a command addressed to this app and report its one outcome."""
        command = frame.message
        if command is not None and command.kind is Kind.COMMAND and command.target == APP:
            async with self.lock:
                saved = self.state.outcomes.get(command.id)
                if saved is None:
                    done = await asyncio.to_thread(self.executor.run, command)
                    self._absorb(command, done)
                    outcome = self._message(
                        client,
                        COMMAND_OUTCOME,
                        done.outcome.model_dump(mode="json"),
                        self.clock(),
                        causation_id=command.id,
                    )
                    saved = outcome.model_dump(mode="json")
                    self.state.remember_outcome(command.id, saved)
                    self.state_file.save(self.state)
            await client.post([Message.model_validate(saved)])
        if frame.cursor is not None:
            async with self.lock:
                self.state.cursor = frame.cursor
                self.state_file.save(self.state)

    def _absorb(self, command: Message, done: Done) -> None:
        """Put the command's own change into the snapshot, so it is never reported as news."""
        snapshot = self.state.snapshot
        if done.item is not None:
            bucket: dict[str, Any] = (
                snapshot.events if isinstance(done.item, Event) else snapshot.reminders
            )
            if done.item.id not in bucket:
                self.state.created_by[done.item.id] = command.id
            bucket[done.item.id] = done.item
        if done.removed is not None:
            snapshot.events.pop(done.removed, None)
            snapshot.reminders.pop(done.removed, None)
            self.state.created_by.pop(done.removed, None)

    async def run(self, client: ContractClient) -> None:
        """Poll and stream until cancelled; a dropped stream reconnects with backoff."""
        await asyncio.gather(self._poll(client), self._stream(client))

    async def _poll(self, client: ContractClient) -> None:
        while True:
            try:
                await self.sync(client)
            except Exception:
                logger.exception("Sync with PPMA failed; retrying on the next poll.")
            await asyncio.sleep(self.poll_seconds)

    async def _stream(self, client: ContractClient) -> None:
        delay = 1.0
        while True:
            try:
                async for frame in client.frames(self.state.cursor):
                    delay = 1.0
                    await self.handle(client, frame)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Command stream dropped (%s); reconnecting.", type(exc).__name__)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 30.0)
