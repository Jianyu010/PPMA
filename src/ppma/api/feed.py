"""Owner-only PPMA home feed: read confirmed commands, do not invent replies.

The Core decides whether to send ``ui.*``; this lists what the feed apps confirmed
(``core.feed``) and the PPMA app's own questions. Answers and dismissals go to the ``inbox``
app (``api.inbox``, #599), which reports them as ``command.outcome`` like any app; a delivered
notice or brief already has its outcome, so its dismissal stays in the inbox's own store (#647).
A question the window just closed is shown closed at once, from the inbox's own memory of the
closing, before the Core commits that outcome (#954). The request box (``POST /_local/requests``,
#653) has the same app post the owner's text as a ``user.request``, and the feed lists that
request at once as a ``request`` item (#695): accepted is all it says, so no model and no decision
stand behind it.
``POST /_local/corrections`` (#1032) has the inbox post the owner's correction of one ``about_me``
statement as a ``user.correction``.

A linked app's own confirmation (its execution policy asked before running a command PPMA sent)
is listed as a ``confirmation`` item, read through the bridge (#1650). ``POST
/_local/feed/{id}/confirm`` hands the owner's Allow, Don't allow or dismissal back to that app,
with the digest of the words the owner saw: the app records the outcome, never the Core.
"""

import asyncio
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import UTC, datetime
from typing import Any, cast

from fastapi import APIRouter, HTTPException, Request, Response
from fastapi.params import Depends
from fastapi.responses import StreamingResponse

from ppma.api.app_links import ConfirmationAnswer
from ppma.api.apps import AppConfirmations
from ppma.api.bridge_proxy import BridgeError
from ppma.api.inbox import DISMISSIBLE, Inbox, NotOpen, UnfitAnswer
from ppma.api.local import LOCAL_SPACE
from ppma.core.core import Core
from ppma.core.feed import confirmation_item
from ppma.core.interruptions import proposal
from ppma.core.readable import readable
from ppma.core.views import Views
from ppma_contracts.standard import UiAskResult, UserCorrectionPayload, UserRequestPayload

FEED_REFRESH_SECONDS = 2.0


class _Snapshot:
    """The feed's items, read and serialised once per refresh window for every client.

    Each open GUI polls on a clock of its own, so without this every one of them lists the
    command and label sets and rebuilds and sorts the whole item list again, and the cost of the
    feed grows with the number of open tabs rather than with the data. A window of one refresh
    interval takes nothing away from any client: none of them ever saw anything younger.
    """

    def __init__(self) -> None:
        self._reading = asyncio.Lock()
        self._serialised = ""
        self._read_at = float("-inf")
        self._generation = 0  # moved by ``invalidate``; a read started before it is not fresh
        self._changed = asyncio.Event()  # set by ``invalidate``; a fresh one is swapped in

    async def current(self, read: Callable[[], Awaitable[list[dict[str, Any]]]]) -> str:
        """This window's items as JSON — the read this tick, or the one already inside it."""
        async with self._reading:
            now = time.monotonic()
            if now - self._read_at >= FEED_REFRESH_SECONDS:
                generation = self._generation
                self._serialised = json.dumps(await read(), sort_keys=True)
                if generation == self._generation:
                    self._read_at = now
            return self._serialised

    def changed(self) -> asyncio.Event:
        """The event the next ``invalidate`` sets; capture it before a read, wait on it after.

        A fresh event is swapped in on every ``invalidate``, so every open stream wakes, not just
        one (#954). A stream that captures the new event after the swap still re-reads, because the
        invalidation cleared the read's freshness.
        """
        return self._changed

    def invalidate(self) -> None:
        """Read afresh on the next tick: a stream must not send a list older than the GUI's own
        read right after a request, or the request's card would vanish for a window. A read in
        flight when this is called does not count as fresh (#720 review)."""
        self._generation += 1
        self._read_at = float("-inf")
        self._changed.set()
        self._changed = asyncio.Event()

    async def waited(self, changed: asyncio.Event, stopping: asyncio.Event) -> bool:
        """Wait for a change, one refresh interval, or shutdown; report whether the server stops.

        Waking on the change makes a just-answered question reach every open stream at once
        (#954) while keeping the shutdown seam #495 removed for ``/stream``.
        """
        waiters = [
            asyncio.ensure_future(stopping.wait()),
            asyncio.ensure_future(changed.wait()),
        ]
        try:
            await asyncio.wait(
                waiters, timeout=FEED_REFRESH_SECONDS, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            for waiter in waiters:
                waiter.cancel()
            await asyncio.gather(*waiters, return_exceptions=True)
        return stopping.is_set()


def _stopping(request: Request) -> asyncio.Event:
    """The event ``stop_streams`` sets — the same seam ``/stream`` is ended through (#495)."""
    return cast(asyncio.Event, request.app.state.stopping)


async def _app_confirmations(source: AppConfirmations | None) -> list[dict[str, Any]]:
    """Linked apps' pending confirmations as feed items; none while the bridge cannot say."""
    if source is None:
        return []
    try:
        listed = await source.confirmations()
    except BridgeError:
        return []  # never shown stale: a settled one would look answerable
    now = datetime.now(UTC)
    return [
        confirmation_item(
            app=item.app,
            command_id=item.command_id,
            tool=item.tool,
            heading=item.heading,
            prompt=item.prompt,
            choices=[choice.model_dump(mode="json") for choice in item.choices],
            decision_id=item.decision_id,
            occurred_at=item.occurred_at,
            expires_at=item.expires_at,
            digest=item.digest,
            now=now,
        )
        for item in listed
    ]


def feed_router(
    views: Views,
    dependencies: Sequence[Depends],
    inbox: Inbox | None = None,
    *,
    confirmations: AppConfirmations | None = None,
) -> APIRouter:
    """Use the same loopback and owner guards as the other local GUI routes."""
    router = APIRouter(tags=["local"], dependencies=list(dependencies))
    snapshot = _Snapshot()
    if inbox is not None:
        inbox.on_close(snapshot.invalidate)  # answers, dismissals and expiries wake the streams

    async def listing() -> list[dict[str, Any]]:
        listed = await views.feed_items(LOCAL_SPACE)
        asked = await _app_confirmations(confirmations)
        if inbox is None and not asked:
            return listed
        merged = [*listed, *asked]
        if inbox is not None:
            merged.extend(await inbox.requests())
            merged.extend(await inbox.deliveries.items())
            merged = inbox.overlay(merged)
        return sorted(merged, key=lambda item: (item["created_at"], item["id"]))

    @router.get("/_local/feed")
    async def items(response: Response) -> list[dict[str, Any]]:
        response.headers["Cache-Control"] = "no-store"
        return await listing()

    @router.get("/_local/feed/events")
    async def events(request: Request) -> StreamingResponse:
        stopping = _stopping(request)

        async def frames() -> AsyncIterator[str]:
            previous: str | None = None
            while not stopping.is_set() and not await request.is_disconnected():
                changed = snapshot.changed()
                current = await snapshot.current(listing)
                if current != previous:
                    previous = current
                    yield f"data: {current}\n\n"
                else:
                    yield ": waiting\n\n"
                if await snapshot.waited(changed, stopping):
                    return

        return StreamingResponse(
            frames(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @router.get("/_local/feed/{item_id}/why")
    async def why(item_id: str, response: Response) -> dict[str, Any]:
        response.headers["Cache-Control"] = "no-store"
        matched = next((item for item in await listing() if item["id"] == item_id), None)
        if matched is None or not isinstance(matched["decision_id"], str):
            raise HTTPException(status_code=404, detail="No delivered item to explain.")
        explanation = await views.explanation(LOCAL_SPACE, matched["decision_id"])
        if explanation is None:
            raise HTTPException(status_code=404, detail="The decision is not available.")
        return explanation.model_dump(mode="json")

    async def _item(item_id: str) -> dict[str, Any]:
        found = (item for item in await views.feed_items(LOCAL_SPACE) if item["id"] == item_id)
        item = next(found, None)
        if item is None and inbox is not None:
            item = next((i for i in await inbox.deliveries.items() if i["id"] == item_id), None)
        if item is None:
            raise HTTPException(status_code=404, detail="No such feed item.")
        return item

    async def _closing(item_id: str) -> tuple[Inbox, dict[str, Any]]:
        item = await _item(item_id)
        if inbox is None or item["kind"] != "question" or item["status"] != "pending":
            raise HTTPException(status_code=409, detail="This item takes no answer.")
        # Listed before the follower reached it (a restart); one closed here returns at once and
        # ``_close`` answers 409, as the overlaid feed already shows it closed (#960 F3).
        await inbox.wait_open(item_id)
        return inbox, item

    # The outcome is recorded asynchronously, so a fresh read would still say ``pending``: the
    # response is the item as the outcome leaves it, and the feed's stream carries the record.

    @router.post("/_local/feed/{item_id}/answer", status_code=202)
    async def answer(item_id: str, body: UiAskResult) -> dict[str, Any]:
        try:
            closing, item = await _closing(item_id)
            await closing.answer(item_id, body)
        except NotOpen as exc:
            raise HTTPException(status_code=409, detail="This question is closed.") from exc
        except UnfitAnswer as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return item | {"status": "answered", "answer": body.model_dump(mode="json")}

    @router.post("/_local/feed/{item_id}/confirm")
    async def confirm(item_id: str, body: ConfirmationAnswer) -> dict[str, Any]:
        if inbox is not None and inbox.deliveries.owns(item_id):
            try:
                native_done = await inbox.deliveries.confirm(item_id, body.action, body.digest)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
            snapshot.invalidate()
            return native_done
        waiting = await _app_confirmations(confirmations)
        item = next((i for i in waiting if i["id"] == item_id), None)
        if confirmations is None or item is None:
            raise HTTPException(status_code=404, detail="Nothing waits for that answer any more.")
        try:
            done = await confirmations.confirm(item["app"], item_id, body)
        except BridgeError as exc:
            if exc.status == 409:
                raise HTTPException(
                    status_code=409, detail="The request changed. Look at it again."
                ) from exc
            if exc.status == 422:
                raise HTTPException(
                    status_code=422, detail="That answer is not one this request offers."
                ) from exc
            if exc.status == 404:
                raise HTTPException(
                    status_code=404, detail="Nothing waits for that answer any more."
                ) from exc
            raise HTTPException(
                status_code=502,
                detail="Confirmation result unavailable. The action may already have run; "
                "check its outcome before trying again.",
            ) from exc
        snapshot.invalidate()
        return item | {"status": done.status or "answered"}

    @router.post("/_local/feed/{item_id}/dismiss", status_code=202)
    async def dismiss(item_id: str) -> dict[str, Any]:
        # A delivered notice or brief is cleared in the inbox's own store (#647); a question
        # still closes with a ``dismissed`` outcome, which the Commander learns from.
        item = await _item(item_id)
        if inbox is not None and item["kind"] in DISMISSIBLE and item["status"] == "delivered":
            await inbox.dismiss_shown(item_id)
            snapshot.invalidate()
            return item | {"status": "dismissed"}
        try:
            closing, item = await _closing(item_id)
            await closing.dismiss(item_id)
        except NotOpen as exc:
            raise HTTPException(status_code=409, detail="This question is closed.") from exc
        return item | {"status": "dismissed"}

    @router.post("/_local/requests", status_code=202)
    async def request(body: UserRequestPayload, http: Request) -> dict[str, Any]:
        if inbox is None:
            raise HTTPException(status_code=409, detail="This server has no PPMA inbox.")
        text = body.text.strip()
        if not readable(text):
            raise HTTPException(status_code=422, detail="Say what PPMA should do.")
        budget = await cast(Core, http.app.state.core).interruption_budget(LOCAL_SPACE)
        proposed = proposal(text, budget["quiet_hours"])
        if proposed is not None:
            return {
                "proposal": {
                    "pinned_quiet_hours": proposed,
                    "pinned_cap": budget.get("pinned_cap"),
                },
                "text": text,
            }
        message = await inbox.request(body.model_copy(update={"text": text}))
        snapshot.invalidate()
        return {"id": message.id, "text": message.payload["text"]}

    @router.post("/_local/corrections", status_code=202)
    async def correct(body: UserCorrectionPayload) -> dict[str, Any]:
        # "What PPMA knows" (#1032): the owner's Edit, That's wrong or Forget this on one
        # statement, posted by the inbox as a ``user.correction``; the Core applies it (rule 18).
        if inbox is None:
            raise HTTPException(status_code=409, detail="This server has no PPMA inbox.")
        text = body.text.strip()
        if not readable(text):
            raise HTTPException(status_code=422, detail="Say what is true instead.")
        if body.action is None or not body.statement_id:
            raise HTTPException(status_code=422, detail="Name the statement and what to do.")
        message = await inbox.correct(body.model_copy(update={"text": text}))
        return {"id": message.id, "statement_id": body.statement_id, "action": body.action}

    return router
