"""The PPMA app's own feed app, ``inbox`` (docs/specs/ppma-app.md §3.3; #599).

An app like any other, built into the server the way the importer is (``api.imports``): it
registers a manifest (mission publication tools plus the standard ``ui.*`` commands), so
the Commander sees it in TOOLS, follows its own stream and answers on the one ingestion path (the
doorbell behind ``POST /v0/spaces/{space}/messages``, as ``inbox``). It **never writes memory**:

- ``ui.notify`` and ``ui.deliver_brief`` are shown by the feed, so they are ``executed`` on
  receipt (``path: auto``);
- ``ui.ask`` waits for the user: an answer is ``executed`` with a ``UiAskResult`` (``path:
  asked``), a dismissal ``dismissed``; one still open at its ``expires_at`` is ``expired``;
- ``inbox.list_deliverable_missions`` reads completed patches; ``inbox.deliver_mission`` waits
  for owner confirmation before publishing, then reports the actual receipt (#1952);
- anything else (``resources.read``, another app's tool) is ``rejected``.

A delivered notice or brief the owner dismisses is the inbox's own UI state (``dismiss_shown``,
``api.dismissals``, #647): the feed reads it ``dismissed``; no outcome, event or commit records it.

The owner's request box (#653) and the corrections in "What PPMA knows" (#1032) are the inbox's
events of its own: ``correct`` posts a ``user.correction`` naming its statement, and ``request``
posts the text as a ``user.request`` on the same path, so the Commander wakes with
``came_in: inbox`` and its replies land in the feed. The inbox keeps the newest ``REQUESTS_KEPT``
requests it posted, so the feed shows each at once, with no model call (``requests``, #695);
after a start it reads them and their answers back from the ledger (``_restore``). Each request
is also asked as a
converse turn on the interactive lane, which takes no ingest lock and makes one model call over
what PPMA holds, so a question is answered while the request is still being taken in (ADR-0040,
#662); the answer is kept with the request and its converse decision explains it. Converse stays
answer-only: it changes nothing and acts on nothing.

What the feed shows is read back from the Core's records (``Views.feed_items``). A question the
window closes is shown closed at once, before the Core commits its ``command.outcome``: the inbox
remembers each closing it reported (``overlay``, #954) so the feed never looks pending after an
answer. The stream is read from the start on every server start; a command that already has an
outcome is skipped. A command whose handling fails is retried (``RETRY_DELAYS``) before the stream
moves on, and a stream that fails is followed again from the last command handled.

``inbox`` is a built-in app id (``records.BUILT_IN_APPS``): the API refuses its manifest and its
tokens to every caller, and ``start`` revokes any token an earlier linked app of that name held.
"""

import asyncio
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.api.dismissals import Dismissals
from ppma.api.inbox_delivery import DELIVER, LIST, TOOLS, InboxDelivery
from ppma.api.local import LOCAL_SPACE
from ppma.core.commit import PPMA_VERSION
from ppma.core.core import Core
from ppma.core.feed import answer_item, request_item
from ppma.core.records import INBOX_APP
from ppma.core.views import Views
from ppma.runtime.service import Runtime
from ppma_contracts.converse import ConverseDelta, ConverseDone, ConverseError, ConverseRequest
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid
from ppma_contracts.ingest import MessageBatch
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import (
    COMMAND_OUTCOME,
    UI_ASK,
    UI_DELIVER_BRIEF,
    UI_NOTIFY,
    USER_CORRECTION,
    USER_REQUEST,
    CommandOutcomePayload,
    OutcomePath,
    OutcomeStatus,
    UiAskResult,
    UserCorrectionPayload,
    UserRequestPayload,
)

logger = logging.getLogger(__name__)

MANIFEST = AppManifest(app=INBOX_APP, version=PPMA_VERSION, display_name="PPMA", tools=TOOLS)
"""The built-in inbox accepts standard UI commands and owner-confirmed mission delivery."""

SHOWN = (UI_NOTIFY, UI_DELIVER_BRIEF)

DISMISSIBLE = ("notification", "brief")
"""The feed kinds the owner may clear without an outcome (#647): delivered, so already closed."""

RETRY_DELAYS = (0.5, 1.0, 2.0, 4.0, 8.0)
"""Seconds between attempts at one command before the inbox logs it and moves on."""

FOLLOW_AGAIN_SECONDS = 5.0
"""The wait before a failed stream is followed again."""

REQUESTS_KEPT = 20
"""How many of the owner's latest requests the feed shows as ``request`` items."""

FAILED_CHECK_SECONDS = 60.0
"""How often the feed looks for a request no intake took in (that read lists every decision)."""

CLOSINGS_KEPT = 200
"""How many closings the inbox remembers until the Core commits their outcomes (#954). Past it
the oldest is forgotten and its question reads as the Core holds it (pending until the commit)."""

CLOSED_IDS_KEPT = 2000
"""How many closed question ids ``wait_open`` remembers, apart from the overlay's closings, so a
retry is refused at once even after its closing stopped being shown (#960 F5)."""

CLOSING_SHOWN_SECONDS = 120.0
"""How long a closing is shown without the Core's commit. An outcome the Core never commits
then reads as the Core holds it, pending, rather than as a closing nothing recorded (#960 F1)."""


@dataclass(slots=True)
class _Request:
    """One request the inbox posted: the message, how far PPMA is with it, and its answer."""

    message: Message
    status: str = "working"
    answer: dict[str, Any] | None = None


OPEN_WAIT_SECONDS = 5.0
"""How long an answer waits for a question the feed lists but the follower has not opened yet."""


class NotOpen(LookupError):
    """No open question with that id: never asked here, already answered, or expired."""


class UnfitAnswer(ValueError):
    """An answer the question does not allow: an unknown option, or free text it refuses."""


class Inbox:
    """Follows the ``inbox`` stream of one space and reports each command's outcome."""

    def __init__(
        self,
        core: Core,
        runtime: Runtime,
        views: Views,
        *,
        space: str = LOCAL_SPACE,
        dismissals: Dismissals | None = None,
    ) -> None:
        self._core = core
        self._runtime = runtime
        self._views = views
        self._space = space
        self.deliveries = InboxDelivery(
            getattr(runtime, "outbound", None), space, self._delivery_report
        )
        self._open: dict[str, Message] = {}  # open questions by command id
        self._lock = asyncio.Lock()
        self._tasks: set[asyncio.Task[None]] = set()
        self._seen = 0  # the last ledger seq the follower handled
        self._expiries: dict[str, asyncio.Task[None]] = {}  # an open question's expiry wait
        self._requests: dict[str, _Request] = {}  # the owner's latest requests, oldest first
        self._closings: dict[str, tuple[float, dict[str, Any]]] = {}  # until the Core commits
        self._close_listeners: list[Callable[[], None]] = []
        self._closed: dict[str, None] = {}  # ids closed here, oldest first (``CLOSED_IDS_KEPT``)
        self._failed_checked = float("-inf")
        self._dismissals = dismissals if dismissals is not None else Dismissals()

    async def start(self) -> None:
        """Take the ``inbox`` id back from any earlier app, register it, follow the stream."""
        await self._core.revoke_app_tokens(INBOX_APP)
        await self._core.register_manifest(MANIFEST)
        self._spawn(self._follow())
        self._spawn(self._restore())

    async def stop(self) -> None:
        """Stop following and drop the expiry waits (a restart re-reads the stream)."""
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks.clear()
        self._open.clear()
        self._expiries.clear()
        self._closings.clear()
        self._closed.clear()

    async def answer(self, command_id: str, answer: UiAskResult) -> None:
        """Report the user's answer to an open question; ``UnfitAnswer`` if it does not fit."""
        await self._close(
            command_id,
            CommandOutcomePayload(
                status=OutcomeStatus.EXECUTED,
                path=OutcomePath.ASKED,
                result=answer.model_dump(mode="json"),
            ),
            check=lambda command: _check_answer(command, answer),
        )

    async def dismiss(self, command_id: str) -> None:
        """Report that the user closed an open question without answering."""
        await self._close(
            command_id,
            CommandOutcomePayload(status=OutcomeStatus.DISMISSED, path=OutcomePath.ASKED),
        )

    async def dismiss_shown(self, command_id: str) -> None:
        """Clear a delivered notice or brief from the feed (#647): the inbox's own UI state,
        kept in its store (``api.dismissals``), never an outcome, an event or a commit."""
        await self._dismissals.add(command_id)
        for listener in self._close_listeners:
            listener()

    async def request(self, request: UserRequestPayload) -> Message:
        """Post the owner's request as a ``user.request`` from ``inbox``; the recorded message."""
        message = Message(
            id=new_ulid(),
            kind=Kind.EVENT,
            type=USER_REQUEST,
            space=self._space,
            source=Source(app=INBOX_APP, app_version=PPMA_VERSION),
            occurred_at=datetime.now(UTC),
            payload=request.model_dump(mode="json", exclude_defaults=True),
        )
        await self._ingest(message)
        kept = _Request(message)
        self._requests[message.id] = kept
        for old in list(self._requests)[:-REQUESTS_KEPT]:
            del self._requests[old]
        self._spawn(self._answer(kept, request.text))
        return message

    async def correct(self, correction: UserCorrectionPayload) -> Message:
        """Post the owner's correction of a statement as a ``user.correction`` from ``inbox``
        (#1032); the recorded message. The Core decides what it does to memory (rule 18)."""
        message = Message(
            id=new_ulid(),
            kind=Kind.EVENT,
            type=USER_CORRECTION,
            space=self._space,
            source=Source(app=INBOX_APP, app_version=PPMA_VERSION),
            occurred_at=datetime.now(UTC),
            payload=correction.model_dump(mode="json", exclude_none=True),
        )
        await self._ingest(message)
        return message

    async def requests(self) -> list[dict[str, Any]]:
        """The feed items of the latest requests and their answers: a request is shown when
        posted, ``done`` once decided on, ``failed`` if no intake could take it in."""
        kept = list(self._requests.values())
        working = [r.message.id for r in kept if r.status == "working"]
        done = await self._views.decided_on(self._space, working)
        now = asyncio.get_running_loop().time()
        cutoff = datetime.now(UTC) - timedelta(seconds=FAILED_CHECK_SECONDS)
        # Only requests working for a while, and only now and then: that read lists every decision.
        stale = [
            r.message.id
            for r in kept
            if r.message.id in working
            and r.message.id not in done
            and r.message.occurred_at <= cutoff
        ]
        failed: set[str] = set()
        if stale and now - self._failed_checked >= FAILED_CHECK_SECONDS:
            self._failed_checked = now
            failed = await self._views.failed_intakes(self._space, stale)
        items: list[dict[str, Any]] = []
        for r in kept:
            if r.message.id in done:
                r.status = "done"
            elif r.message.id in failed:
                r.status = "failed"
            items.append(
                request_item(
                    r.message.id,
                    str(r.message.payload.get("text", "")),
                    r.message.occurred_at,
                    status=r.status,
                )
            )
            if r.answer is not None:
                items.append(r.answer)
        return items

    def on_close(self, listener: Callable[[], None]) -> None:
        """Call ``listener`` after every closing (answer, dismissal, expiry): the feed's streams
        wake on it, so an expiry reaches the panel as soon as an answer does (#960 F4)."""
        self._close_listeners.append(listener)

    def overlay(self, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Show a question this window closed at once, before the Core commits its outcome.

        Each still-``pending`` question whose id the inbox remembers is replaced by the closing
        the feed should show (``answered`` with its ``UiAskResult``, ``dismissed`` or ``expired``).
        A remembered id whose listed item is no longer pending, or that is no longer listed, is
        forgotten: the Core caught up. So is one older than ``CLOSING_SHOWN_SECONDS``.
        A delivered notice or brief the owner dismissed reads ``dismissed`` (#647).
        """
        if self._dismissals:
            items = [_shown_dismissed(item, self._dismissals) for item in items]
        if not self._closings:
            return items
        listed = {item["id"]: item for item in items if isinstance(item.get("id"), str)}
        oldest = time.monotonic() - CLOSING_SHOWN_SECONDS
        for command_id, (at, _) in list(self._closings.items()):
            item = listed.get(command_id)
            if item is None or item.get("status") != "pending" or at < oldest:
                del self._closings[command_id]
        overlaid: list[dict[str, Any]] = []
        for item in items:
            item_id = item.get("id")
            kept = self._closings.get(item_id) if isinstance(item_id, str) else None
            if kept is not None and item.get("kind") == "question":
                overlaid.append(item | kept[1])
            else:
                overlaid.append(item)
        return overlaid

    async def _restore(self) -> None:
        """Read the latest requests and their answers back after a start (#725 review): the
        answer is the inbox's reply to a request, and nothing else in the feed holds it."""
        try:
            found = await self._views.recent_requests(self._space, INBOX_APP, limit=REQUESTS_KEPT)
        except Exception:
            logger.exception("inbox: could not read the latest requests back")
            return
        restored: dict[str, _Request] = {}
        for message, answer in found:
            kept = _Request(message)
            if answer is not None:
                text, decision_id, at = answer
                kept.answer = answer_item(message.id, text, at, decision_id=decision_id)
            restored[message.id] = kept
        # Requests posted since this start stay, newest last.
        self._requests = {**restored, **self._requests}
        for old in list(self._requests)[:-REQUESTS_KEPT]:
            del self._requests[old]

    async def _answer(self, kept: _Request, text: str) -> None:
        """Ask the request as a converse turn and keep the reply with it (ADR-0040)."""
        reply: list[str] = []
        decision_id: str | None = None
        try:
            turn = ConverseRequest(app=INBOX_APP, text=text, correlation_id=kept.message.id)
            async for frame in self._runtime.converse(self._space, turn):
                if isinstance(frame, ConverseDelta):
                    reply.append(frame.text)
                elif isinstance(frame, ConverseDone):
                    decision_id = frame.decision_id
                elif isinstance(frame, ConverseError):
                    logger.warning("inbox: the request's answer failed: %s", frame.detail)
        except Exception:
            logger.exception("inbox: could not answer request %s", kept.message.id)
        body = "".join(reply).strip() or "PPMA could not answer this here; it is still on it."
        kept.answer = answer_item(kept.message.id, body, datetime.now(UTC), decision_id=decision_id)

    async def wait_open(self, command_id: str, timeout: float = OPEN_WAIT_SECONDS) -> bool:
        """Whether the question is open here, waiting while the follower may still reach it."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while command_id not in self._open:
            if command_id in self._closed or loop.time() >= deadline:  # closed here: no wait
                return False
            await asyncio.sleep(0.05)
        return True

    # ---------------------------------------------------------------- stream

    def _spawn(self, work: Any) -> asyncio.Task[None]:
        task: asyncio.Task[None] = asyncio.create_task(work)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)
        return task

    async def _follow(self) -> None:
        while True:
            try:
                stream = self._runtime.delivery.stream(self._space, INBOX_APP, after=self._seen)
                async for entry in stream:
                    if entry.message.kind is Kind.COMMAND:
                        await self._handle(entry.message)
                    self._seen = entry.seq
                return  # the Runtime closed delivery: the server is stopping
            except Exception:
                logger.exception("inbox: the stream failed; following it again")
            await asyncio.sleep(FOLLOW_AGAIN_SECONDS)

    async def _handle(self, command: Message) -> None:
        for delay in (*RETRY_DELAYS, None):
            try:
                await self._received(command)
                return
            except Exception:
                if delay is None:
                    logger.exception("inbox: could not handle command %s", command.id)
                    return
                logger.warning("inbox: command %s failed; again in %ss", command.id, delay)
            await asyncio.sleep(delay)

    async def _received(self, command: Message) -> None:
        if command.id in self._open:
            return
        if await self._views.has_outcome(self._space, command.id):
            return  # answered before (a re-read after a restart)
        if command.type in (LIST, DELIVER):
            await self.deliveries.receive(command)
            if command.id in self.deliveries.pending and command.id not in self._expiries:
                self._expiries[command.id] = self._spawn(
                    self._expire_delivery_at(command.id, self.deliveries.deadline(command))
                )
        elif command.type in SHOWN:
            await self._report(
                command,
                CommandOutcomePayload(status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO),
            )
        elif command.type == UI_ASK:
            self._open[command.id] = command
            if command.expires_at is not None:
                waiting = self._spawn(self._expire_at(command.id, command.expires_at))
                self._expiries[command.id] = waiting
        else:
            await self._report(
                command,
                CommandOutcomePayload(
                    status=OutcomeStatus.REJECTED,
                    path=OutcomePath.AUTO,
                    detail=f"the PPMA app shows ui.* commands only; it cannot run {command.type}",
                ),
            )

    async def _expire_delivery_at(self, command_id: str, expires_at: datetime) -> None:
        await asyncio.sleep(max(0.0, (expires_at - datetime.now(UTC)).total_seconds()))
        await self.deliveries.expire(command_id)

    async def _delivery_report(self, command: Message, outcome: CommandOutcomePayload) -> None:
        await self._report(command, outcome)
        waiting = self._expiries.pop(command.id, None)
        if waiting is not None and waiting is not asyncio.current_task():
            waiting.cancel()
        for listener in self._close_listeners:
            listener()

    async def _expire_at(self, command_id: str, expires_at: datetime) -> None:
        await asyncio.sleep(max(0.0, (expires_at - datetime.now(UTC)).total_seconds()))
        with contextlib.suppress(NotOpen):
            await self._close(
                command_id,
                CommandOutcomePayload(status=OutcomeStatus.EXPIRED, path=OutcomePath.ASKED),
            )

    async def _close(
        self,
        command_id: str,
        outcome: CommandOutcomePayload,
        *,
        check: Callable[[Message], None] | None = None,
    ) -> None:
        async with self._lock:
            command = self._open.get(command_id)
            if command is None:
                raise NotOpen(command_id)
            if check is not None:
                check(command)
            del self._open[command_id]
            try:
                await self._report(command, outcome)
            except BaseException:
                self._open[command_id] = command  # not recorded: still open
                raise
            self._remember(command_id, _shown_outcome(outcome))
            for listener in self._close_listeners:
                listener()
            waiting = self._expiries.pop(command_id, None)
            if waiting is not None and waiting is not asyncio.current_task():
                waiting.cancel()  # closed before its deadline

    def _remember(self, command_id: str, closing: dict[str, Any]) -> None:
        """Keep a closing the feed must show until the Core commits its outcome (#954)."""
        self._closings[command_id] = (time.monotonic(), closing)
        self._closed[command_id] = None
        while len(self._closed) > CLOSED_IDS_KEPT:
            del self._closed[next(iter(self._closed))]
        while len(self._closings) > CLOSINGS_KEPT:
            del self._closings[next(iter(self._closings))]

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
        await self._ingest(message)

    async def _ingest(self, message: Message) -> None:
        await self._runtime.doorbell.ingest(
            self._space, MessageBatch(messages=[message]), source_app=INBOX_APP
        )


def _shown_outcome(outcome: CommandOutcomePayload) -> dict[str, Any]:
    """The status/answer fields the feed shows for a closing, before its outcome is committed."""
    if outcome.status in (OutcomeStatus.EXECUTED, OutcomeStatus.MODIFIED):
        return {"status": "answered", "answer": outcome.result}
    if outcome.status == OutcomeStatus.DISMISSED:
        return {"status": "dismissed"}
    return {"status": "expired"}


def _check_answer(command: Message, answer: UiAskResult) -> None:
    """Refuse an answer the ``ui.ask`` does not offer (tolerant of a malformed payload)."""
    raw = command.payload.get("options")
    options = [str(option) for option in raw] if isinstance(raw, list) else []
    if answer.option_index is not None:
        if not 0 <= answer.option_index < len(options):
            raise UnfitAnswer(f"option {answer.option_index} is not one of the question's options")
        if answer.answer != options[answer.option_index]:
            raise UnfitAnswer("the answer differs from the option it names")
        return
    if command.payload.get("allow_free_text", True) is False and answer.answer not in options:
        raise UnfitAnswer("this question takes one of its options only")


def _shown_dismissed(item: dict[str, Any], dismissed: Dismissals) -> dict[str, Any]:
    """``item`` marked ``dismissed`` when it is a delivered notice or brief the owner cleared."""
    shown = item.get("kind") in DISMISSIBLE and item.get("status") == "delivered"
    return item | {"status": "dismissed"} if shown and item.get("id") in dismissed else item
