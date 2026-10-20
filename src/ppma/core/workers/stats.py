"""The space's Worker counters: resets and compactions by reason (ADR-0041 point 10).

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


def _bumped(stored: object, counts: Mapping[OwedReason, int]) -> dict[str, int]:
    out = {str(k): int(v) for k, v in stored.items()} if isinstance(stored, Mapping) else {}
    for reason, n in counts.items():
        out[reason.value] = out.get(reason.value, 0) + n
    return out


async def counted(
    state: StateReader,
    space: str,
    *,
    resets: Counter[OwedReason] | None = None,
    compactions: Counter[OwedReason] | None = None,
) -> Delta | None:
    """The stats record with these counts added; ``None`` when there is nothing to count."""
    resets = resets or Counter()
    compactions = compactions or Counter()
    if not resets and not compactions:
        return None
    record = await state.get(space, STATS_KEY)
    value = dict(record.value) if record is not None else {}
    value[RESETS] = _bumped(value.get(RESETS), resets)
    value[COMPACTIONS] = _bumped(value.get(COMPACTIONS), compactions)
    return Delta(key=STATS_KEY, value=value)
