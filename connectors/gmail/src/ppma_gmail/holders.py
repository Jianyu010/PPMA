"""Mail threads as ``app.holder`` reports, so mail Workers retire (ADR-0039, ADR-0041; pure).

One Gmail thread is one piece of work, named by its URI ``gmail://thread/<threadId>`` (ADR-0041
point 8). Gmail has no claim or assignee: every thread is ``holder: none``; the report only marks
when it is over. A thread whose INBOX label is gone from every message is archived, and a trashed
thread is abandoned; both are ``closed: true``. A reply, a read or silence changes no holder
state, so it reports nothing here and is an ordinary delta on the Worker, never a close.

An open thread is reported once (as ``previous`` remembers nothing of it), and a thread first
seen already closed is not reported at all, mirroring the code connector's import guard: closing
work PPMA never saw open would retire an entry that does not exist.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

APP_HOLDER = "app.holder"


def work(thread_id: str) -> str:
    """The thread's work URI, as the same URI mail events carry (ADR-0039)."""
    return f"gmail://thread/{thread_id}"


@dataclass(frozen=True)
class Thread:
    """One mail thread as the report sees it: whether it is still open, and its subject."""

    open: bool
    title: str


@dataclass(frozen=True)
class Change:
    """One ``app.holder`` event to report."""

    type: str
    payload: dict[str, Any]
    occurred_at: datetime


def payload(thread_id: str, title: str, *, closed: bool) -> dict[str, Any]:
    """The ``app.holder`` payload of one thread, open (``holder: none``) or closed."""
    body: dict[str, Any] = {"work": work(thread_id), "holder": "none"}
    if title:
        body["title"] = title
    if closed:
        body["closed"] = True
    return body


def report(
    threads: Mapping[str, Thread],
    previous: Mapping[str, dict[str, Any]],
    *,
    now: datetime,
) -> tuple[list[Change], dict[str, dict[str, Any]]]:
    """The ``app.holder`` changes since ``previous`` (thread id → payload last reported), and the
    payloads to remember.

    A thread that changed state (open → archived or trashed, or back) gets one report; a repeat
    of the last report is silent, so a stable mailbox reports nothing on later syncs. A thread
    first seen already closed gets none. A title alone is never a change: Gmail cannot rename a
    thread, so a different title only means a different message named it, and the last report
    stands (unlike a code item, whose title is renamed by its author).
    """
    out: list[Change] = []
    reported: dict[str, dict[str, Any]] = {}
    for thread_id in sorted(threads):
        thread = threads[thread_id]
        if not thread.open and thread_id not in previous:
            continue
        body = payload(thread_id, thread.title, closed=not thread.open)
        last = previous.get(thread_id)
        if last is not None and _untitled(last) == _untitled(body):
            reported[thread_id] = last
            continue
        reported[thread_id] = body
        out.append(Change(APP_HOLDER, body, now))
    return out, reported


def _untitled(body: Mapping[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in body.items() if key != "title"}


__all__ = ["Change", "Thread", "payload", "report", "work"]
