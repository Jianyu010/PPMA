"""Whole Gmail threads read from the provider: every message's labels and subject (#1007).

The stored messages are only what the connector read: the import window and the mail since.
Before a thread is reported closed, and after history expired, the connector asks Gmail for the
whole thread instead (``users.threads.get``, metadata only). Reads are bounded and a failure is
per thread: the caller keeps it for a later sync, so one bad thread never blocks the others and
a thread that cannot be read is never closed.
"""

import asyncio
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from ppma_bridge.google.http import ProviderError

from ppma_gmail.api import GmailAPI

LIMIT = 8
"""Concurrent thread reads."""
BATCH = 100
"""Threads read, and committed, per step."""


@dataclass(frozen=True)
class Message:
    """One message of a thread as ``threads.get`` reports it."""

    id: str
    labels: tuple[str, ...]
    title: str


@dataclass
class Reads:
    """What one round of thread reads found: messages per thread, threads Gmail no longer has,
    threads that could not be read, and the rate limit that stopped the round, if any."""

    found: dict[str, list[Message]] = field(default_factory=dict)
    gone: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    throttled: ProviderError | None = None


def batches(values: Iterable[str], size: int = BATCH) -> Iterable[list[str]]:
    """``values`` in lists of at most ``size``."""
    batch: list[str] = []
    for value in values:
        batch.append(value)
        if len(batch) == size:
            yield batch
            batch = []
    if batch:
        yield batch


async def read(api: GmailAPI, thread_ids: list[str]) -> Reads:
    """Read ``thread_ids`` with at most ``LIMIT`` requests at once. A 404 means the thread is
    gone; any other failure, a malformed answer included, leaves it in ``failed``. A 429 stops
    the reads not yet started, which are failed too."""
    limit = asyncio.Semaphore(LIMIT)
    reads = Reads()

    async def one(thread_id: str) -> None:
        async with limit:
            if reads.throttled is not None:
                reads.failed.append(thread_id)
                return
            try:
                reads.found[thread_id] = parse(thread_id, await api.thread(thread_id))
            except ProviderError as exc:
                if exc.status == 404:
                    reads.gone.append(thread_id)
                    return
                if exc.status == 429:
                    reads.throttled = exc
                reads.failed.append(thread_id)
            except ValueError:
                reads.failed.append(thread_id)

    # Let every read finish, so no request outlives the round.
    await asyncio.gather(*(one(thread_id) for thread_id in thread_ids))
    return reads


def parse(thread_id: str, answer: Any) -> list[Message]:
    """The thread's messages, or ``ValueError`` for an answer that is not this thread."""
    if not isinstance(answer, dict) or answer.get("id") != thread_id:
        raise ValueError("unexpected thread identity")
    items = answer.get("messages", [])
    if not isinstance(items, list):
        raise ValueError("invalid thread messages")
    out: list[Message] = []
    for item in items:
        if not isinstance(item, dict) or not isinstance(item.get("id"), str):
            raise ValueError("invalid thread message")
        labels = item.get("labelIds", [])
        if not isinstance(labels, list) or not all(isinstance(x, str) for x in labels):
            raise ValueError("invalid thread message labels")
        out.append(Message(item["id"], tuple(labels), _subject(item.get("payload"))))
    return out


def _subject(payload: Any) -> str:
    headers = payload.get("headers", []) if isinstance(payload, dict) else []
    for header in headers if isinstance(headers, list) else []:
        if not isinstance(header, dict):
            continue
        value = header.get("value")
        if str(header.get("name", "")).lower() == "subject" and isinstance(value, str):
            return value[:10000]
    return ""


__all__ = ["BATCH", "LIMIT", "Message", "Reads", "batches", "parse", "read"]
