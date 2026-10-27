"""Finite root traces for Missions work that outlives the delivery that caused it (#1530 §6.4).

Delivering a control only accepts it: the manager then handles it for as long as a stop
confirmation takes, and one execution attempt runs for a whole dispatch. Neither may be recorded
as one more child of the delivery trace — the delivery returns first, so a child that outlives its
root would close into a trace that no longer exists and be dropped. Each therefore opens its own
finite root, linked to the span that caused it (§6.3).

The inherited profile context is cleared before the root opens: the collector folds a new trace
into any live inherited one, so without clearing, ``trace`` would return a nested scope instead of
a root. ``asyncio.create_task(context=...)`` is not used for this: replacing the whole context
would also drop ``TRACE_TOKEN``, ``USER_ZONE`` and ``ASK_SPACE``, which are business-visible.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from ppma.common.profiling import Profiler, TraceLink
from ppma.common.trace import PROFILE_CONTEXT


@contextmanager
def detached_root(
    profiler: Profiler,
    kind: str,
    link: TraceLink | None,
    *,
    recovered: bool = False,
) -> Iterator[None]:
    """Run the body inside a new root trace of ``kind``, linked to ``link``.

    ``link`` is the cause captured at the boundary; ``None`` means nothing was collected there.
    ``recovered`` marks a root the ledger's own recovery path opened after a restart rather than a
    live request, so a reader can tell a resumed run from one a caller asked for (F20). It is
    threaded here because the flag lives on ``trace_start`` and every other root would have had to
    reach into the collector to claim it.
    The ContextVar is only touched while collection is on, so the disabled profiler still costs
    nothing: it never reads the context and its own no-op trace scope is entered instead.
    """
    token = PROFILE_CONTEXT.set(None) if profiler.enabled else None
    try:
        with profiler.trace(kind, linked=link, recovered=recovered):
            yield
    finally:
        if token is not None:
            PROFILE_CONTEXT.reset(token)
