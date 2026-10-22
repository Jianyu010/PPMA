"""The Gmail threads' stored state reconciled with Gmail, and the holder reports it drives.

``backfill`` queues the import window's threads once, for an install that saw mail before the
connector kept thread state. ``refresh`` reads whole threads again when their labels may have
changed unseen (history expired, or the backfill). ``report`` queues one ``app.holder`` per thread
whose open/closed state changed (ADR-0039), confirming every close with Gmail's whole thread
first (#1007). Thread reads are bounded batches that keep a failure per thread for a later sync;
the rate limit that cut them short, if any, is returned for the caller to raise once the other
work is done.
"""

import logging
from collections.abc import Callable
from dataclasses import dataclass, field

from ppma_bridge.google.http import ProviderError
from ppma_bridge.sdk import AppRuntime, Clock
from ppma_bridge.sync import read_value, write_value

from ppma_gmail import holders, state, threads
from ppma_gmail.api import GmailAPI

BACKFILL = "gmail/backfill"
"""Set once on an install upgraded from before thread state (#1007)."""
ATTEMPTS = 5
"""Failed reads after which a thread's refresh, or the confirmation of its close, is given up:
the thread stays as last reported, and a later change to it (history, new mail) is still seen."""

READS = 200
"""Whole-thread reads per sync (``threads.get``, 10 quota units each: 2,000 units a sync, well
under Gmail's 15,000 per user per minute). Threads past it wait, queued, for the next syncs."""

logger = logging.getLogger(__name__)


def _check(guard: Callable[[], None] | None) -> None:
    """Run the caller's install-switch guard before a commit, if it gave one."""
    if guard is not None:
        guard()


@dataclass
class Round:
    """One sync's thread reads: how many more it may make, the threads it tried to read (failed
    ones included: none is read twice in a sync), and those it read whole."""

    left: int = field(default_factory=lambda: READS)
    tried: set[str] = field(default_factory=set)
    read: set[str] = field(default_factory=set)

    def take(self, thread_ids: list[str]) -> list[str]:
        """The first of ``thread_ids`` this sync may still read; the rest wait."""
        taken = thread_ids[: max(self.left, 0)]
        self.left -= len(taken)
        return taken


async def backfill(
    runtime: AppRuntime, api: GmailAPI, *, guard: Callable[[], None] | None = None
) -> None:
    """List the import window and queue each listed thread for a refresh; the flag clears only
    once every page was listed, so a failed listing is tried again on the next sync. ``guard``
    runs before the commit, so a sync that overlapped an install switch writes nothing."""
    with runtime.transaction() as conn:
        if not read_value(conn, BACKFILL):
            return
    found: dict[str, None] = {}
    page: str | None = None
    pages: set[str] = set()
    while True:
        answer = await api.messages(page)
        references = answer.get("messages", [])
        if not isinstance(references, list):
            raise ProviderError(502, "Gmail returned an invalid message list.")
        for reference in references:
            thread_id = reference.get("threadId") if isinstance(reference, dict) else None
            if isinstance(thread_id, str):
                found[thread_id] = None
        following = answer.get("nextPageToken")
        if following is None:
            break
        if not isinstance(following, str) or not following or following in pages:
            raise ProviderError(502, "Gmail returned an invalid or repeated page.")
        pages.add(following)
        page = following
    _check(guard)
    with runtime.transaction() as conn:
        state.queue_refresh(conn, found)
        write_value(conn, BACKFILL, "")


async def refresh(
    runtime: AppRuntime,
    api: GmailAPI,
    round_: Round,
    *,
    guard: Callable[[], None] | None = None,
) -> ProviderError | None:
    """Read every thread due for a refresh. A thread Gmail no longer has loses its messages; a
    thread that fails stays due, and the others go on, until it failed ``ATTEMPTS`` times. A
    rate limit counts no attempt: it is the mailbox's, not the thread's. At most the round's
    reads are made; the threads past them stay due for a later sync. ``guard`` runs before each
    commit, so a sync that overlapped an install switch writes nothing."""
    with runtime.transaction() as conn:
        due = round_.take(state.due_refresh(conn))
    for batch in threads.batches(due):
        reads = await threads.read(api, batch)
        round_.tried.update(batch)
        round_.read.update([*reads.found, *reads.gone])
        _check(guard)
        with runtime.transaction() as conn:
            for thread_id, listed in reads.found.items():
                state.replace_thread(conn, thread_id, listed)
            for thread_id in reads.gone:
                state.replace_thread(conn, thread_id, [])
            state.refreshed(conn, [*reads.found, *reads.gone])
            given_up = [] if reads.throttled else state.failed_refresh(conn, reads.failed, ATTEMPTS)
        _warn(given_up)
        if reads.throttled is not None:
            return reads.throttled
    return None


def _warn(given_up: list[str]) -> None:
    for thread_id in given_up:
        logger.warning(
            "Gmail thread %s could not be read %d times; left as last reported.",
            thread_id,
            ATTEMPTS,
        )


async def report(
    runtime: AppRuntime,
    api: GmailAPI,
    clock: Clock,
    round_: Round,
    *,
    guard: Callable[[], None] | None = None,
) -> ProviderError | None:
    """Queue the ``app.holder`` changes of the threads changed since the last report.

    A close is confirmed with Gmail's whole thread first: the store holds only the mail the
    connector read, so an older message may still be in the inbox. So is a thread first seen
    closed, which would otherwise never be reported open (F6). A close Gmail cannot answer for,
    or that the round has no read left for, is left as last reported until a later sync; silence
    is never a close. A first-seen thread left unconfirmed is queued for a later sync's refresh.
    A failed read (not a rate limit) counts an attempt in the refresh queue, as a refresh's does
    (F10): the thread waits there, the sync is degraded, and after ``ATTEMPTS`` it is given up.
    A thread the round already tried needs no second read: one it read whole is confirmed, and
    one whose read failed waits in the refresh queue. ``guard`` runs before each commit, so a
    sync that overlapped an install switch writes nothing."""
    with runtime.transaction() as conn:
        changed = state.dirty(conn)
        if not changed:
            return None
        previous = state.reported(conn, changed)
        found = state.current(conn, changed, previous)
    closing: list[str] = []
    unread: set[str] = set()
    first_seen: list[str] = []
    for thread_id, thread in found.items():
        if thread.open or thread_id in round_.read:
            continue
        if thread_id in round_.tried:
            unread.add(thread_id)
            continue
        if thread_id not in previous:
            first_seen.append(thread_id)
        elif not previous[thread_id].get("closed"):
            closing.append(thread_id)
    confirming = round_.take([*closing, *first_seen])
    done: set[str] = set()
    failed: list[str] = []
    throttled: ProviderError | None = None
    for batch in threads.batches(confirming):
        reads = await threads.read(api, batch)
        round_.tried.update(batch)
        round_.read.update([*reads.found, *reads.gone])
        done.update([*reads.found, *reads.gone])
        _check(guard)
        with runtime.transaction() as conn:
            for thread_id, listed in reads.found.items():
                state.replace_thread(conn, thread_id, listed)
            state.refreshed(conn, [*reads.found, *reads.gone])
        if reads.throttled is not None:
            throttled = reads.throttled
            break
        failed.extend(reads.failed)
    unconfirmed = {t for t in closing if t not in done and t not in failed}
    _check(guard)
    with runtime.transaction() as conn:
        given_up = state.failed_refresh(conn, failed, ATTEMPTS)
        found = state.current(conn, changed, previous)
        for thread_id in unconfirmed | unread | set(failed):
            found.pop(thread_id, None)
        changes, held = holders.report(found, previous, now=clock.now())
        for change in changes:
            runtime.queue_event(conn, change.type, change.payload, occurred_at=change.occurred_at)
        state.save(conn, {t: body for t, body in held.items() if previous.get(t) != body})
        # A close not yet tried stays changed, for the next sync to confirm; a first-seen thread
        # not yet tried, and every failed read, wait in the refresh queue, which reads it whole.
        state.queue_refresh(conn, [t for t in first_seen if t not in done and t not in failed])
        state.clean(conn, [t for t in changed if t not in unconfirmed])
    _warn(given_up)
    return throttled


__all__ = ["ATTEMPTS", "BACKFILL", "READS", "Round", "backfill", "refresh", "report"]
