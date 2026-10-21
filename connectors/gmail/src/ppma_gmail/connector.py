"""Read-only Gmail full/history sync, with stable IDs and atomic outbox/cursor commits.

Besides the mail itself, the connector reports who holds each thread as ``app.holder`` (ADR-0039):
one thread is ``gmail://thread/<threadId>`` and is closed when it is archived (INBOX gone from
every message) or trashed, so a mail Worker retires (ADR-0041 point 8). A reply or a read is an
ordinary delta, never a close, and silence is never one. The report is sent once per state change:
a small per-thread memory of the last payload keeps later syncs silent.
"""

import asyncio
import json
import uuid
from typing import Any

from ppma_bridge.connector_specs import IncompleteSync
from ppma_bridge.google.http import ProviderError
from ppma_bridge.sdk import AppRuntime, Clock, SystemClock
from ppma_bridge.sync import read_value, stable_id, write_value

from ppma_gmail import holders, state, threads
from ppma_gmail.api import GmailAPI
from ppma_gmail.history import History, parse
from ppma_gmail.models import Mail

SKIPPED = frozenset({"SENT", "DRAFT", "TRASH", "SPAM"})
REFRESH = "gmail/refresh"
"""Set when history expired: the open threads' labels must be read again (#1007)."""


def _cursor(value: Any) -> str:
    if not isinstance(value, str) or not value.isascii() or not value.isdigit():
        raise ProviderError(502, "Gmail returned an invalid history cursor.")
    return value


class GmailConnector:
    """Only this authenticated mailbox is visible; SDK owns north transport and resources."""

    def __init__(self, runtime: AppRuntime, api: GmailAPI, clock: Clock | None = None) -> None:
        self.runtime, self.api = runtime, api
        self.clock = clock or SystemClock()
        self._lock = asyncio.Lock()
        with runtime.transaction() as conn:
            self.instance = read_value(conn, "gmail/instance") or uuid.uuid4().hex
            write_value(conn, "gmail/instance", self.instance)
            # Durable IDs are intentionally retained: an expired-history full snapshot must
            # not emit old mail again. A history-window TTL would break that guarantee.
            conn.execute("CREATE TABLE IF NOT EXISTS gmail_seen (id TEXT PRIMARY KEY)")
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gmail_pending (id TEXT PRIMARY KEY, code INTEGER)"
            )
            # Each message's labels and subject, so a thread's open/closed state recomputes from
            # history label changes; and the app.holder payload last reported per thread
            # (ADR-0041 point 8).
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gmail_messages "
                "(id TEXT PRIMARY KEY, thread_id TEXT NOT NULL, labels TEXT NOT NULL, "
                "title TEXT NOT NULL DEFAULT '')"
            )
            conn.execute(
                "CREATE TABLE IF NOT EXISTS gmail_holder_state "
                "(thread_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )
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

    async def _records(self, records: Any) -> tuple[list[Mail], dict[str, int], list[str]]:
        if not isinstance(records, list):
            raise ProviderError(502, "Gmail returned an invalid message list.")
        identifiers: list[str] = []
        for record in records:
            if not isinstance(record, dict) or not isinstance(record.get("id"), str):
                raise ProviderError(502, "Gmail returned an invalid message reference.")
            identifiers.append(record["id"])
        if not identifiers:
            return [], {}, []
        with self.runtime.transaction() as conn:
            seen: set[str] = set()
            for offset in range(0, len(identifiers), 500):
                batch = identifiers[offset : offset + 500]
                placeholders = ",".join("?" for _ in batch)
                seen.update(
                    row[0]
                    for row in conn.execute(
                        f"SELECT id FROM gmail_seen WHERE id IN ({placeholders})", batch
                    ).fetchall()
                )
        result: list[Mail] = []
        failed: dict[str, int] = {}
        finished = list(seen)
        unread = [identifier for identifier in dict.fromkeys(identifiers) if identifier not in seen]
        limit = asyncio.Semaphore(8)
        throttled = asyncio.Event()

        async def read(identifier: str) -> Mail:
            async with limit:
                if throttled.is_set():
                    raise ProviderError(429, "Gmail rate limit requires mailbox backoff.")
                try:
                    return await self._mail(identifier)
                except ProviderError as exc:
                    if exc.status == 429:
                        throttled.set()
                    raise

        # Wait for the bounded page reads to finish before returning or raising, so no
        # background request survives a failed page. Preserve provider order at commit.
        answers = await asyncio.gather(*(read(id_) for id_ in unread), return_exceptions=True)
        for identifier, answer in zip(unread, answers, strict=True):
            if isinstance(answer, ProviderError):
                if answer.status == 429:
                    # Keep the in-order prefix read before the throttle, so the next poll
                    # starts past it; dropping it re-read the same burst forever (#747).
                    self._commit(result, None, {}, finished)
                    raise answer
                if answer.status == 404:
                    finished.append(identifier)
                else:
                    failed[identifier] = answer.status
            elif isinstance(answer, BaseException):
                raise answer
            else:
                result.append(answer)
                finished.append(identifier)
        return result, failed, finished

    def _commit(
        self,
        records: list[Mail],
        cursor: str | None,
        failed: dict[str, int],
        finished: list[str],
        history: History | None = None,
    ) -> None:
        with self.runtime.transaction() as conn:
            conn.executemany("DELETE FROM gmail_pending WHERE id=?", ((id_,) for id_ in finished))
            # REPLACE moves failed retries to the end of rowid order, so 25 persistent
            # failures cannot starve later pending messages on subsequent polls.
            conn.executemany("INSERT OR REPLACE INTO gmail_pending VALUES (?,?)", failed.items())
            for mail in records:
                state.remember(conn, mail)
            if history is not None:
                state.apply(conn, history)
            for mail in records:
                if not conn.execute(
                    "INSERT OR IGNORE INTO gmail_seen VALUES (?)", (mail.id,)
                ).rowcount:
                    continue
                if SKIPPED.intersection(mail.labelIds):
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

    async def _report_holders(self) -> ProviderError | None:
        """Queue one ``app.holder`` per thread whose open/closed state changed (ADR-0039).

        A close is confirmed with Gmail's whole thread first: the store holds only the mail the
        connector read, so an older message may still be in the inbox. A thread Gmail cannot
        answer for is left as last reported until a later sync; silence is never a close.
        Returns the rate limit that cut the confirmations short, if any."""
        with self.runtime.transaction() as conn:
            previous = state.reported(conn)
            found = state.current(conn, previous)
        closing = [
            thread_id
            for thread_id, thread in found.items()
            if not thread.open and thread_id in previous and not previous[thread_id].get("closed")
        ]
        unconfirmed: set[str] = set()
        throttled: ProviderError | None = None
        for batch in threads.batches(closing):
            reads = await threads.read(self.api, batch)
            with self.runtime.transaction() as conn:
                for thread_id, listed in reads.found.items():
                    state.replace_thread(conn, thread_id, listed)
            unconfirmed.update(reads.failed)
            if reads.throttled is not None:
                throttled = reads.throttled
                unconfirmed.update(closing[closing.index(batch[-1]) + 1 :])
                break
        with self.runtime.transaction() as conn:
            found = state.current(conn, previous)
            for thread_id in unconfirmed:
                found.pop(thread_id, None)
            changes, held = holders.report(found, previous, now=self.clock.now())
            for change in changes:
                self.runtime.queue_event(
                    conn, change.type, change.payload, occurred_at=change.occurred_at
                )
            state.save(conn, {**previous, **held})
        return throttled

    async def sync(self) -> bool:
        async with self._lock:
            with self.runtime.transaction() as conn:
                pending = [
                    {"id": row[0]}
                    for row in conn.execute(
                        "SELECT id FROM gmail_pending ORDER BY rowid LIMIT 25"
                    ).fetchall()
                ]
            if pending:
                records, failed, finished = await self._records(pending)
                self._commit(records, None, failed, finished)
            with self.runtime.transaction() as conn:
                cursor = read_value(conn, "gmail/cursor") or None
            if cursor is not None:
                try:
                    await self._pages(cursor)
                except ProviderError as exc:
                    if exc.status != 404:
                        raise
                    # History expiry is not an empty mailbox. Retain seen IDs during resync,
                    # and read the open threads again: their archives in the gap are lost.
                    with self.runtime.transaction() as conn:
                        write_value(conn, "gmail/cursor", "")
                        write_value(conn, REFRESH, "1")
                    cursor = None
            if cursor is None:
                await self._pages(None)
            await self._refresh()
            # Before the unreadable check: one bad message must not hold back every close.
            throttled = await self._report_holders()
            if throttled is not None:
                raise throttled
            with self.runtime.transaction() as conn:
                unresolved = conn.execute("SELECT 1 FROM gmail_pending LIMIT 1").fetchone()
            if unresolved:
                # Availability remains degraded even though healthy mail can continue.
                raise IncompleteSync("Gmail has unreadable messages queued for retry.")
            return True

    async def _refresh(self) -> None:
        """After history expired, re-read the labels of every open thread's messages; a
        message Gmail no longer has is forgotten. Kept due until it completes."""
        with self.runtime.transaction() as conn:
            if not read_value(conn, REFRESH):
                return
            identifiers = state.open_messages(conn)
        limit = asyncio.Semaphore(8)

        async def read(identifier: str) -> Mail | None:
            async with limit:
                try:
                    return await self._mail(identifier)
                except ProviderError as exc:
                    if exc.status == 404:
                        return None
                    raise

        # Let every read finish before raising, so no request outlives a failed refresh.
        answers = await asyncio.gather(*(read(id_) for id_ in identifiers), return_exceptions=True)
        for answer in answers:
            if isinstance(answer, BaseException):
                raise answer
        with self.runtime.transaction() as conn:
            for mail in answers:
                if isinstance(mail, Mail):
                    state.remember(conn, mail)
            state.forget(conn, [i for i, m in zip(identifiers, answers, strict=True) if m is None])
            write_value(conn, REFRESH, "")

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
            history = None if cursor is None else parse(answer.get("history", []))
            references = (
                answer.get("messages", [])
                if history is None
                else [{"id": identifier} for identifier in history.added]
            )
            records, failed, finished = await self._records(references)
            following = answer.get("nextPageToken")
            if following is not None:
                if not isinstance(following, str) or not following or following in pages:
                    raise ProviderError(502, "Gmail returned an invalid or repeated page.")
                pages.add(following)
            final = None
            if following is None:
                final = snapshot if cursor is None else _cursor(answer.get("historyId"))
            self._commit(records, final, failed, finished, history)
            if following is None:
                return
            page = following
