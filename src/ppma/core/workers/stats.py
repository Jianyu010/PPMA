"""The space's Worker counters (ADR-0041 point 10): resets and compactions by reason, and the
lifecycle's retirements and archives by UTC date (#917).

One record, ``workers/stats``, written by the commit that applies the operation, so a count and
the change it counts never disagree. ``/_local/status`` reads it (#918).
"""

from collections import Counter
from collections.abc import Mapping

from ppma.core.decisions import Delta
from ppma.core.workers.keys import WORKERS_PREFIX
from ppma.core.workers.model import OwedReason
from ppma.storage.ports.read import StateReader

STATS_KEY = f"{WORKERS_PREFIX}stats"
RESETS = "resets"
COMPACTIONS = "compactions"
ROUTING = "routing"
"""Dispatches by routing rule (``app_id``, ``link``, ``fresh``, ``conflict``; #918)."""
RETIRED = "retired"
ARCHIVED = "archived"
"""``retired`` and ``archived`` count by UTC date (``YYYY-MM-DD``): the day's exit tally."""


def _bumped(stored: object, counts: Mapping[str, int]) -> dict[str, int]:
    out = {str(k): int(v) for k, v in stored.items()} if isinstance(stored, Mapping) else {}
    for key, n in counts.items():
        out[key] = out.get(key, 0) + n
    return out


def _reasons(counts: Counter[OwedReason]) -> dict[str, int]:
    return {reason.value: n for reason, n in counts.items()}


async def counted(
    state: StateReader,
    space: str,
    *,
    resets: Counter[OwedReason] | None = None,
    compactions: Counter[OwedReason] | None = None,
    retired: Counter[str] | None = None,
    archived: Counter[str] | None = None,
    routing: Counter[str] | None = None,
    prior: Delta | None = None,
) -> Delta | None:
    """The stats record with these counts added; ``None`` when there is nothing to count.

    ``prior`` is a stats delta the same commit already built (a reset beside a cap eviction):
    its counts are folded in, so one commit still writes one record and loses no count."""
    resets = resets or Counter()
    compactions = compactions or Counter()
    retired = retired or Counter()
    archived = archived or Counter()
    routing = routing or Counter()
    if not (resets or compactions or retired or archived or routing) and prior is None:
        return None
    # A prior delta was built on the stored record, so it already holds the stored counts: it is
    # the base, never added to the record a second time.
    value: dict[str, object] = {}
    if prior is not None and prior.value is not None:
        value.update(prior.value)
    else:
        record = await state.get(space, STATS_KEY)
        if record is not None:
            value.update(record.value)
    if resets:
        value[RESETS] = _bumped(value.get(RESETS), _reasons(resets))
    if compactions:
        value[COMPACTIONS] = _bumped(value.get(COMPACTIONS), _reasons(compactions))
    if retired:
        value[RETIRED] = _bumped(value.get(RETIRED), retired)
    if archived:
        value[ARCHIVED] = _bumped(value.get(ARCHIVED), archived)
    if routing:
        value[ROUTING] = _bumped(value.get(ROUTING), routing)
    return Delta(key=STATS_KEY, value=value)
