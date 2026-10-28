"""The connector's work while linked: sense chat messages, run approved sends, settle ambiguity.

The App SDK owns the manifest, the command stream, the execution policy (a ``send`` is always
asked), at-most-once handling and one durable outcome per command. This module adds only what is
Feishu's:

- **Sensing.** Each poll reads the chats the app belongs to and their message history after a
  durable per-chat cursor, and reports a stable, deduplicated ``feishu.message_received`` per
  message. The app's own messages are never facts: they are PPMA's output seen again, so an echo
  can never look like the user answering (no loop, #1524).
- **Sending.** ``feishu.send_text`` posts one bounded text with the command id as its provider
  idempotency key (``uuid``), into a chat this connector has observed, at a bounded rate. The
  attempt row is written before the message can leave and named after the provider answers.
- **Settling.** Recovery never re-runs an interrupted send: :meth:`FeishuConnector.reconcile`
  reads the chat's history and matches the one bot message this app wrote for this command. None
  found, or more than one, is a failure with no second send — the ambiguous outcome is never
  reported as executed.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import sqlite3
from datetime import UTC, datetime
from typing import Any

from ppma_bridge.sdk import AppRuntime, Clock, Refused, SystemClock, ToolCall

from ppma_contracts.envelope import Message
from ppma_contracts.standard import CommandOutcomePayload, OutcomePath, OutcomeStatus
from ppma_feishu import store
from ppma_feishu.api import FeishuAPI, Page, ProviderError, RefusedError
from ppma_feishu.manifest import ReadDocument, SendText

logger = logging.getLogger(__name__)

MAX_CHATS = 200
"""Chats one poll walks; a larger membership is trimmed oldest-id-first and reported honestly."""
MAX_PAGES = 10
"""History pages one chat may read in a poll, so a long backlog never makes a poll unbounded."""
MAX_TEXT_INGESTED = 10000
"""Characters of a message kept in its fact; a longer message is truncated, not dropped."""
SEND_INTERVAL = 1.0
"""Least time between two sends to the same chat, in seconds."""
SEND_WAIT_MAX = 5.0
"""Longest a send waits for that interval before it is refused instead of parked."""
SEND_WINDOW = 3600.0
"""The rolling window the per-chat send quota counts over."""
SEND_MAX = 20
"""Most sends one chat may receive in ``SEND_WINDOW``: a ceiling on what one compromise can do."""
SKEW_MS = 120_000
"""Tolerance around an attempt's start when matching it upstream: provider and local clocks
differ, and a message may be stamped a little before its response is written."""
RECONCILE_PAGES = 3
"""History pages reconciliation reads looking for its one message."""

_INTERRUPTED = (
    "Blocked: no message matching this command was found upstream; it was not sent again."
)
_SEVERAL = "Blocked: several matching messages were found upstream; nothing was sent again."
_NEVER_STARTED = "Blocked: no send was recorded for this command; nothing was sent."


class TenantMismatch(ProviderError):
    """A message arrived from another workspace: this connector is bound to one tenant."""


class FeishuConnector:
    """Owns Feishu's state; the SDK owns policy, expiry, commands and outcome delivery."""

    def __init__(
        self,
        runtime: AppRuntime,
        api: FeishuAPI,
        *,
        clock: Clock | None = None,
        poll_interval: float = 30.0,
    ) -> None:
        self.runtime = runtime
        self.api = api
        self.clock = clock or SystemClock()
        self.poll_interval = poll_interval
        self._send_lock = asyncio.Lock()
        with runtime.transaction() as conn:
            store.prepare(conn)
        runtime.on_new_install(self._reset)
        runtime.reconcile("feishu.send_text")(self.reconcile)
        runtime.tool("feishu.send_text")(self.send_text)
        runtime.tool("feishu.read_document")(self.read_document)
        runtime.resource("feishu://message/{chat_id}/{message_id}")(self.resource)
        self._purge_decided_sends()

    async def read_document(self, call: ToolCall) -> dict[str, object]:
        """Read a document accessible to the app, never as the user."""
        args = ReadDocument.model_validate(call.args)
        return await self.api.read_document(args.url)

    # ---------------------------------------------------------------- sending

    async def send_text(self, call: ToolCall) -> dict[str, str]:
        """Send one approved text into one observed chat; the provider's uuid is the command id."""
        args = SendText.model_validate(call.args)
        async with self._send_lock:
            started_at = self._now_ms()
            self._check(args, started_at)
            await self._pace(args.chat_id, started_at)
            started_at = self._now_ms()
            with self.runtime.transaction() as conn:
                store.start_send(conn, call.command_id, args.chat_id, args.text, started_at)
            try:
                message_id = await self.api.send_text(args.chat_id, args.text, uuid=call.command_id)
            except RefusedError as exc:
                with self.runtime.transaction() as conn:
                    store.forget(conn, call.command_id)
                raise Refused(str(exc)) from None
            with self.runtime.transaction() as conn:
                store.finish_send(conn, call.command_id, message_id)
        return {"message_id": message_id, "chat_id": args.chat_id}

    def _check(self, args: SendText, now_ms: int) -> None:
        """Refuse before any effect: unknown chat, another tenant, or the per-chat quota."""
        with self.runtime.transaction() as conn:
            known = store.chat(conn, args.chat_id)
            bound = store.tenant(conn)
            recent = store.sends_since(conn, args.chat_id, now_ms - int(SEND_WINDOW * 1000))
        if known is None:
            raise Refused("This chat is not one the connector has observed; no message was sent.")
        if bound is not None and known["tenant_key"] and known["tenant_key"] != bound:
            raise Refused("This chat belongs to another workspace; no message was sent.")
        if len(recent) >= SEND_MAX:
            raise Refused(
                f"More than {SEND_MAX} messages were sent to this chat in the last hour; "
                "PPMA waits before sending more."
            )

    async def _pace(self, chat_id: str, now_ms: int) -> None:
        """Honour the per-chat interval, waiting a little and refusing a long wait."""
        with self.runtime.transaction() as conn:
            recent = store.sends_since(conn, chat_id, now_ms - int(SEND_INTERVAL * 1000))
        if not recent:
            return
        last = max(send.started_at for send in recent)
        wait = (last + int(SEND_INTERVAL * 1000) - now_ms) / 1000
        if wait > SEND_WAIT_MAX:
            raise Refused("Another message was just sent to this chat; PPMA waits a moment.")
        if wait > 0:
            await asyncio.sleep(wait)

    async def reconcile(self, command: Message) -> CommandOutcomePayload:
        """Decide an interrupted send from the chat's own history; never send a second one."""
        command_id = command.id
        with self.runtime.transaction() as conn:
            attempt = store.send(conn, command_id)
        if attempt is None:
            return _failed(_NEVER_STARTED)
        if attempt.state == store.SENT and attempt.message_id:
            return _executed(attempt.message_id, attempt.chat_id)
        matches = await self._matches(attempt.chat_id, attempt.digest, attempt.started_at)
        if len(matches) != 1:
            return _failed(_INTERRUPTED if not matches else _SEVERAL)
        with self.runtime.transaction() as conn:
            store.finish_send(conn, command_id, matches[0])
        return _executed(matches[0], attempt.chat_id)

    async def _matches(self, chat_id: str, digest: str, started_at: int) -> list[str]:
        """The ids of the app's own messages whose text is this command's, near its start."""
        found: list[str] = []
        token: str | None = None
        for _ in range(RECONCILE_PAGES):
            page: Page = await self.api.messages(
                chat_id, after_ms=max(started_at - SKEW_MS, 0), page_token=token
            )
            for item in page.items:
                if not _is_app_sender(item):
                    continue
                created = int(item.get("create_time") or 0)
                # Bound the window on both sides: a later message with the same text (another
                # command, or a reconcile long after a restart) must never stand in for this one.
                if not started_at - SKEW_MS <= created <= started_at + SKEW_MS:
                    continue
                if store.digest(_text(item)) != digest:
                    continue
                message_id = item.get("message_id")
                if isinstance(message_id, str) and message_id:
                    found.append(message_id)
            token = page.page_token
            if not page.has_more or not token:
                break
        return sorted(set(found))

    # ---------------------------------------------------------------- sensing

    async def sync(self) -> bool:
        """Read every observed chat's new messages; ``True`` when the poll completed."""
        chats = await self.api.chats()
        with self.runtime.transaction() as conn:
            store.remember_chats(conn, chats)
            known = store.chats(conn)
        attempted = known[:MAX_CHATS]
        refused = 0
        for chat in attempted:
            try:
                await self._sync_chat(chat["chat_id"], chat["name"])
            except RefusedError as exc:
                # One chat's permission is gone (removed, deleted, revoked): forget it and keep
                # reading the others instead of failing every poll on the same stale row.
                refused += 1
                logger.info(
                    "Chat %s is no longer readable (%s); forgetting it.", chat["chat_id"], exc
                )
                with self.runtime.transaction() as conn:
                    store.forget_chat(conn, chat["chat_id"])
        if attempted and refused == len(attempted):
            # Every read was refused: the permission is gone, not one stale chat. Report it.
            raise ProviderError(
                403, "Feishu refused every chat; check the app's message-history permission."
            )
        return True

    async def _sync_chat(self, chat_id: str, chat_name: str) -> None:
        """Read one chat's history from its cursor, committing facts and the cursor together."""
        with self.runtime.transaction() as conn:
            cursor = store.cursor(conn, chat_id)
        token: str | None = None
        for _ in range(MAX_PAGES):
            page = await self.api.messages(chat_id, after_ms=cursor, page_token=token)
            newest = cursor
            with self.runtime.transaction() as conn:
                for item in page.items:
                    newest = max(newest, int(item.get("create_time") or 0))
                    fact, occurred_at, tenant = _fact(item, chat_id, chat_name)
                    if tenant and not store.bind_tenant(conn, tenant):
                        raise TenantMismatch(
                            403, "A message arrived from another workspace; sync stopped."
                        )
                    if fact is None:
                        continue
                    message_id = fact["upstream_id"]
                    revision = fact["revision"]
                    if store.seen(conn, message_id, revision):
                        continue
                    store.remember(conn, message_id, revision, fact)
                    self.runtime.queue_event(
                        conn, "feishu.message_received", fact, occurred_at=occurred_at
                    )
                store.set_cursor(conn, chat_id, newest)
            token = page.page_token
            if not page.has_more or not token:
                break

    async def resource(self, uri: str) -> dict[str, object]:
        """Return one observed message's fact as a resource."""
        parts = uri.removeprefix("feishu://message/").split("/", 1)
        if len(parts) != 2 or not all(parts):
            raise ValueError("a Feishu message resource is feishu://message/{chat_id}/{message_id}")
        with self.runtime.transaction() as conn:
            fact = store.current(conn, parts[1])
        if fact is None:
            raise ValueError("that message was not observed")
        return {"text": json.dumps(fact, sort_keys=True), "mime_type": "application/json"}

    # ---------------------------------------------------------------- lifecycle

    def _reset(self, conn: sqlite3.Connection) -> None:
        """Linked to another PPMA install: its memory holds none of these messages (#1060).

        The chats and the bound workspace are provider-side knowledge and stay; what belonged to
        the old install's memory — what was reported, the cursors and the send attempts — goes,
        so the next poll imports the visible history afresh.
        """
        store.prepare(conn)
        for table in ("feishu_seen", "feishu_current", "feishu_sends"):
            conn.execute(f"DELETE FROM {table}")
        for row in conn.execute("SELECT key FROM kv WHERE key LIKE 'feishu/cursor/%'").fetchall():
            conn.execute("DELETE FROM kv WHERE key=?", (row[0],))

    def _purge_decided_sends(self) -> None:
        """Drop attempts whose outcome is committed; recovery no longer needs them."""
        with self.runtime.transaction() as conn:
            rows = conn.execute("SELECT command_id FROM feishu_sends").fetchall()
        for (command_id,) in rows:
            if self.runtime.recorded_outcome(str(command_id)) is not None:
                with self.runtime.transaction() as conn:
                    store.forget(conn, str(command_id))

    def _now_ms(self) -> int:
        return int(self.clock.now().timestamp() * 1000)


def _executed(message_id: str, chat_id: str) -> CommandOutcomePayload:
    return CommandOutcomePayload(
        status=OutcomeStatus.EXECUTED,
        path=OutcomePath.AUTO,
        result={"message_id": message_id, "chat_id": chat_id},
    )


def _failed(detail: str) -> CommandOutcomePayload:
    """An outcome that is honest about ambiguity: nothing repeated, nothing claimed sent.

    The v0 contract has no ``unknown``/``blocked`` status; ``failed`` is its terminal "needs a
    human" answer, and every ambiguity's bounded detail starts with ``Blocked:`` so the Inbox
    shows why nothing will be retried (#1524).
    """
    return CommandOutcomePayload(status=OutcomeStatus.FAILED, path=OutcomePath.AUTO, detail=detail)


def _is_app_sender(item: dict[str, Any]) -> bool:
    sender = item.get("sender")
    return isinstance(sender, dict) and sender.get("sender_type") == "app"


def _text(item: dict[str, Any]) -> str:
    """The message's plain text, or ``""`` for a shape this connector does not read."""
    body = item.get("body")
    content = body.get("content") if isinstance(body, dict) else None
    try:
        value = json.loads(content) if isinstance(content, str) else {}
    except ValueError:
        return ""
    text = value.get("text") if isinstance(value, dict) else None
    return text if isinstance(text, str) else ""


def _fact(
    item: dict[str, Any], chat_id: str, chat_name: str
) -> tuple[dict[str, Any] | None, datetime | None, str]:
    """One message as an event fact, its instant and its workspace; ``None`` skips the message.

    The app's own messages are skipped: an echo is PPMA's output seen again, never a fact the
    projection should act on. Only text messages are read in this version; anything else advances
    the cursor without an event, and the connector says so in its documentation.
    """
    message_id = item.get("message_id")
    if not isinstance(message_id, str) or not message_id:
        return None, None, ""
    raw_sender = item.get("sender")
    sender: dict[str, Any] = raw_sender if isinstance(raw_sender, dict) else {}
    tenant = sender.get("tenant_key")
    tenant_key = tenant if isinstance(tenant, str) else ""
    if _is_app_sender(item) or item.get("msg_type") != "text":
        return None, None, tenant_key
    try:
        milliseconds = int(item.get("create_time") or 0)
    except (TypeError, ValueError):
        return None, None, tenant_key
    received_at = datetime.fromtimestamp(milliseconds / 1000, UTC)
    text = _text(item)[:MAX_TEXT_INGESTED]
    revision = hashlib.sha256(
        json.dumps([item.get("msg_type"), milliseconds, text], ensure_ascii=False).encode("utf-8")
    ).hexdigest()
    fact: dict[str, Any] = {
        "upstream_id": message_id,
        "chat_id": chat_id,
        "chat_name": chat_name[:200],
        "revision": revision,
        "received_at": received_at.isoformat(),
        "sender": str(sender.get("id") or ""),
        "sender_is_app": False,
        "text": text,
    }
    return fact, received_at, tenant_key


__all__ = ["FeishuConnector", "TenantMismatch"]
