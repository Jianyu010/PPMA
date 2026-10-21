"""The Gmail threads' stored state reconciled with Gmail, and the holder reports it drives.

``refresh`` reads whole threads again when their labels may have changed unseen (history
expired). ``report`` queues one ``app.holder`` per thread whose open/closed state changed
(ADR-0039), confirming every close with Gmail's whole thread first (#1007). Both read threads
in bounded batches, keep a failure per thread for a later sync, and return the rate limit that
cut them short, if any, for the caller to raise once the other work is done.
"""

from ppma_bridge.google.http import ProviderError
from ppma_bridge.sdk import AppRuntime, Clock

from ppma_gmail import holders, state, threads
from ppma_gmail.api import GmailAPI


async def refresh(runtime: AppRuntime, api: GmailAPI) -> ProviderError | None:
    """Read every thread due for a refresh. A thread Gmail no longer has loses its messages; a
    thread that fails stays due, and the others go on."""
    with runtime.transaction() as conn:
        due = state.due_refresh(conn)
    for batch in threads.batches(due):
        reads = await threads.read(api, batch)
        with runtime.transaction() as conn:
            for thread_id, listed in reads.found.items():
                state.replace_thread(conn, thread_id, listed)
            for thread_id in reads.gone:
                state.replace_thread(conn, thread_id, [])
            state.refreshed(conn, [*reads.found, *reads.gone])
        if reads.throttled is not None:
            return reads.throttled
    return None


async def report(runtime: AppRuntime, api: GmailAPI, clock: Clock) -> ProviderError | None:
    """Queue the ``app.holder`` changes since the last report.

    A close is confirmed with Gmail's whole thread first: the store holds only the mail the
    connector read, so an older message may still be in the inbox. A thread Gmail cannot
    answer for is left as last reported until a later sync; silence is never a close."""
    with runtime.transaction() as conn:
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
        reads = await threads.read(api, batch)
        with runtime.transaction() as conn:
            for thread_id, listed in reads.found.items():
                state.replace_thread(conn, thread_id, listed)
        unconfirmed.update(reads.failed)
        if reads.throttled is not None:
            throttled = reads.throttled
            unconfirmed.update(closing[closing.index(batch[-1]) + 1 :])
            break
    with runtime.transaction() as conn:
        found = state.current(conn, previous)
        for thread_id in unconfirmed:
            found.pop(thread_id, None)
        changes, held = holders.report(found, previous, now=clock.now())
        for change in changes:
            runtime.queue_event(conn, change.type, change.payload, occurred_at=change.occurred_at)
        state.save(conn, {**previous, **held})
    return throttled


__all__ = ["refresh", "report"]
