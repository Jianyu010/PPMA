"""The PPMA app's own feed app, ``inbox`` (docs/specs/ppma-app.md §3.3; #599).

An app like any other, built into the server the way the importer is (``api.imports``): it
registers a manifest (no tools of its own; every app accepts the standard ``ui.*`` commands), so
the Commander sees it in TOOLS, follows its own stream and answers on the one ingestion path (the
doorbell behind ``POST /v0/spaces/{space}/messages``, as ``inbox``). It **never writes memory**:

- ``ui.notify`` and ``ui.deliver_brief`` are shown by the feed, so they are ``executed`` on
  receipt (``path: auto``);
- ``ui.ask`` waits for the user: an answer is ``executed`` with a ``UiAskResult`` (``path:
  asked``), a dismissal ``dismissed``; one still open at its ``expires_at`` is ``expired``;
- anything else (``resources.read``, another app's tool) is ``rejected``: the inbox has nothing.

What the feed shows is read back from the Core's records (``Views.feed_items``). The stream is
read from the start on every server start; a command that already has an outcome is skipped.
"""

import asyncio
import contextlib
import logging
from datetime import UTC, datetime
from typing import Any

from ppma.api.local import LOCAL_SPACE
from ppma.core.commit import PPMA_VERSION
from ppma.core.core import Core
from ppma.core.records import INBOX_APP
from ppma.core.views import Views
from ppma.runtime.service import Runtime
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import (
    COMMAND_OUTCOME,
    UI_ASK,
    UI_DELIVER_BRIEF,
    UI_NOTIFY,
    CommandOutcomePayload,
    OutcomePath,
    OutcomeStatus,
    UiAskResult,
)

logger = logging.getLogger(__name__)

MANIFEST = AppManifest(app=INBOX_APP, version=PPMA_VERSION, display_name="PPMA")
"""No events, tools or resources: the inbox takes the standard ``ui.*`` commands only."""

SHOWN = (UI_NOTIFY, UI_DELIVER_BRIEF)


class NotOpen(LookupError):
    """No open question with that id: never asked here, already answered, or expired."""


class Inbox:
    """Follows the ``inbox`` stream of one space and reports each command's outcome."""

    def __init__(
        self, core: Core, runtime: Runtime, views: Views, *, space: str = LOCAL_SPACE
    ) -> None:
        self._core = core
        self._runtime = runtime
        self._views = views
        self._space = space
        self._open: dict[str, Message] = {}  # open questions by command id
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()

    async def start(self) -> None:
        """Register the manifest and begin following the stream."""
        await self._core.register_manifest(MANIFEST)
        self._spawn(self._follow())

    async def stop(self) -> None:
        """Stop following and drop the expiry waits (a restart re-reads the stream)."""
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self._open.clear()

    async def answer(self, command_id: str, answer: UiAskResult) -> None:
        """Report the user's answer to an open question."""
        await self._close(
            command_id,
            CommandOutcomePayload(
                status=OutcomeStatus.EXECUTED,
                path=OutcomePath.ASKED,
                result=answer.model_dump(mode="json"),
            ),
        )

    async def dismiss(self, command_id: str) -> None:
        """Report that the user closed an open question without answering."""
        await self._close(
            command_id,
            CommandOutcomePayload(status=OutcomeStatus.DISMISSED, path=OutcomePath.ASKED),
        )

    # ---------------------------------------------------------------- stream

    def _spawn(self, work: Any) -> None:
        task: asyncio.Task[None] = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _follow(self) -> None:
        async for entry in self._runtime.delivery.stream(self._space, INBOX_APP):
            if entry.message.kind is not Kind.COMMAND:
                continue
            try:
                await self._received(entry.message)
            except Exception:
                logger.exception("inbox: could not handle command %s", entry.message.id)

    async def _received(self, command: Message) -> None:
        if await self._views.has_outcome(self._space, command.id):
            return  # answered before (a re-read after a restart)
        if command.type in SHOWN:
            await self._report(
                command,
                CommandOutcomePayload(status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO),
            )
        elif command.type == UI_ASK:
            self._open[command.id] = command
            if command.expires_at is not None:
                self._spawn(self._expire_at(command.id, command.expires_at))
        else:
            await self._report(
                command,
                CommandOutcomePayload(
                    status=OutcomeStatus.REJECTED,
                    path=OutcomePath.AUTO,
                    detail=f"the PPMA app shows ui.* commands only; it cannot run {command.type}",
                ),
            )

    async def _expire_at(self, command_id: str, expires_at: datetime) -> None:
        await asyncio.sleep(max(0.0, (expires_at - datetime.now(UTC)).total_seconds()))
        with contextlib.suppress(NotOpen):
            await self._close(
                command_id,
                CommandOutcomePayload(status=OutcomeStatus.EXPIRED, path=OutcomePath.ASKED),
            )

    async def _close(self, command_id: str, outcome: CommandOutcomePayload) -> None:
        async with self._lock:
            command = self._open.pop(command_id, None)
            if command is None:
                raise NotOpen(command_id)
            try:
                await self._report(command, outcome)
            except BaseException:
                self._open[command_id] = command  # not recorded: still open
                raise

    async def _report(self, command: Message, outcome: CommandOutcomePayload) -> None:
        message = Message(
            id=new_ulid(),
            kind=Kind.EVENT,
            type=COMMAND_OUTCOME,
            space=self._space,
            source=Source(app=INBOX_APP, app_version=PPMA_VERSION),
            occurred_at=datetime.now(UTC),
            causation_id=command.id,
            correlation_id=command.correlation_id,
            payload=outcome.model_dump(mode="json", exclude_none=True),
        )
        await self._runtime.doorbell.ingest(
            self._space, MessageBatch(messages=[message]), source_app=INBOX_APP
        )
