"""Read-only Gmail full/history sync, with stable IDs and atomic outbox/cursor commits."""

import asyncio
import json
import uuid
from typing import Any

from ppma_bridge.google.http import ProviderError
from ppma_bridge.sdk import AppRuntime
from ppma_bridge.sync import read_value, stable_id, write_value

from ppma_gmail.api import GmailAPI
from ppma_gmail.models import Mail


def _cursor(value: Any) -> str:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit():
        raise ProviderError(502, "Gmail returned an invalid history cursor.")
    return value


class GmailConnector:
    """Only this authenticated mailbox is visible; SDK owns north transport and resources."""

    def __init__(self, runtime: AppRuntime, api: GmailAPI) -> None:
        self.runtime, self.api = runtime, api
        self._lock = asyncio.Lock()
        with runtime.transaction() as conn:
            self.instance = read_value(conn, "gmail/instance") or uuid.uuid4().hex
            write_value(conn, "gmail/instance", self.instance)
            conn.execute("CREATE TABLE IF NOT EXISTS gmail_seen (id TEXT PRIMARY KEY)")
        runtime.resource("gmail://message/{id}")(self.resource)

    async def resource(self, uri: str) -> Any:
        mail = await self._mail(uri.removeprefix("gmail://message/"))
        return {
            "text": json.dumps({**mail.fact(), "text": mail.text()}),
            "mime_type": "application/json",
        }

    async def _mail(self, identifier: str) -> Mail:
        try:
            mail = Mail.model_validate(await self.api.get(identifier))
            if mail.id != identifier:
                raise ValueError("unexpected message identity")
            _ = mail.occurred_at  # Validate the provider's timestamp before committing anything.
            return mail
        except (ValueError, OverflowError, OSError) as exc:
            raise ProviderError(502, "Gmail returned an invalid message.") from exc

    async def _records(self, records: Any) -> list[Mail]:
        if not isinstance(records, list):
            raise ProviderError(502, "Gmail returned an invalid message list.")
        result = []
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get("id"), str):
                raise ProviderError(502, "Gmail returned an invalid message reference.")
            identifier = record["id"]
            with self.runtime.transaction() as conn:
                seen = conn.execute("SELECT 1 FROM gmail_seen WHERE id=?", (identifier,)).fetchone()
            if seen:
                continue
            try:
                result.append(await self._mail(identifier))
            except ProviderError as exc:
                if exc.status != 404:  # Mail may have been deleted between list and get.
                    raise
        return result

    def _commit(self, records: list[Mail], cursor: str | None) -> None:
        with self.runtime.transaction() as conn:
            for mail in records:
                if not conn.execute(
                    "INSERT OR IGNORE INTO gmail_seen VALUES (?)", (mail.id,)
                ).rowcount:
                    continue
                if {"SENT", "DRAFT", "TRASH", "SPAM"}.intersection(mail.labelIds):
                    continue
                self.runtime.queue_event(
                    conn,
                    "gmail.message_received",
                    mail.fact(),
                    [f"gmail://message/{mail.id}"],
                    occurred_at=mail.occurred_at,
                    message_id=stable_id(self.instance, mail.id, "received", mail.occurred_at),
                )
            if cursor is not None:
                write_value(conn, "gmail/cursor", cursor)

    async def sync(self) -> bool:
        async with self._lock:
            with self.runtime.transaction() as conn:
                cursor = read_value(conn, "gmail/cursor") or None
            if cursor is not None:
                try:
                    await self._pages(cursor)
                    return True
                except ProviderError as exc:
                    if exc.status != 404:
                        raise
                    # History expiry is not an empty mailbox. Retain seen IDs during resync.
                    with self.runtime.transaction() as conn:
                        write_value(conn, "gmail/cursor", "")
            await self._pages(None)
            return True

    async def _pages(self, cursor: str | None) -> None:
        # Capture a checkpoint before listing, so mail arriving mid-snapshot is caught
        # by the next history pass even if it wasn't in the snapshot's final page.
        snapshot = _cursor((await self.api.profile()).get("historyId")) if cursor is None else None
        page: str | None = None
        pages: set[str] = set()
        while True:
            answer = (
                await self.api.messages(page)
                if cursor is None
                else await self.api.history(cursor, page)
            )
            if cursor is None:
                references = answer.get("messages", [])
            else:
                history = answer.get("history", [])
                if not isinstance(history, list):
                    raise ProviderError(502, "Gmail returned invalid history.")
                references = []
                for change in history:
                    if not isinstance(change, dict) or not isinstance(
                        change.get("messagesAdded", []), list
                    ):
                        raise ProviderError(502, "Gmail returned invalid history records.")
                    for added in change.get("messagesAdded", []):
                        if not isinstance(added, dict):
                            raise ProviderError(502, "Gmail returned an invalid added message.")
                        references.append(added.get("message"))
            records = await self._records(references)
            following = answer.get("nextPageToken")
            if following is not None:
                if not isinstance(following, str) or not following or following in pages:
                    raise ProviderError(502, "Gmail returned an invalid or repeated page.")
                pages.add(following)
            final = None
            if following is None:
                final = snapshot if cursor is None else _cursor(answer.get("historyId"))
            self._commit(records, final)
            if following is None:
                return
            page = following
