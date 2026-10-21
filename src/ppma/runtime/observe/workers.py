"""The ``workers`` block of ``/_local/status`` (ADR-0041 point 10, #918).

Read only, through ``StateReader``: the live Worker records, the delta track and the
``workers/stats`` counters the commits that change them keep, plus the agent tally's own count
of mission calls' prompt-cache tokens (#776). Present with zeros when no Worker exists, and with
``enabled: false`` when ``PPMA_WORKERS=off``.
"""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from typing import Any

from pydantic import ValidationError

from ppma.core.surface.render import estimate_tokens
from ppma.core.workers.keys import LIVE_PREFIX, TRACK_PREFIX, parse_worker
from ppma.core.workers.model import OwedReason, WorkerStatus
from ppma.core.workers.stats import ARCHIVED, COMPACTIONS, RESETS, RETIRED, ROUTING, STATS_KEY
from ppma.hyper_agent.ports.tasks import Task
from ppma.storage.ports.read import StateReader

RULES = ("app_id", "link", "fresh", "conflict")
"""The routing rules, in ADR-0041 point 5's order."""


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _counts(stored: object, names: tuple[str, ...]) -> dict[str, int]:
    found = stored if isinstance(stored, Mapping) else {}
    return {name: int(found.get(name, 0)) for name in names}


def _reasons(operation: str) -> tuple[str, ...]:
    return tuple(r.value for r in OwedReason if r.operation == operation)


def _mission_cache(inference: Mapping[str, Any] | None) -> dict[str, Any]:
    tasks = inference.get("tasks") if isinstance(inference, Mapping) else None
    task = tasks.get(Task.MISSION_RUN.value) if isinstance(tasks, Mapping) else None
    task = task if isinstance(task, Mapping) else {}
    return {
        "read_tokens": int(task.get("cache_read_tokens", 0)),
        "write_tokens": int(task.get("cache_write_tokens", 0)),
        "unreported": {
            "read": int(task.get("cache_read_unreported", 0)),
            "write": int(task.get("cache_write_unreported", 0)),
        },
    }


class WorkersReport:
    """What a space's Workers are doing, for ``/_local/status``."""

    def __init__(
        self,
        state: StateReader,
        *,
        enabled: bool,
        clock: Callable[[], datetime] = _utcnow,
    ) -> None:
        self._state = state
        self._enabled = enabled
        self._clock = clock

    async def snapshot(self, space: str, inference: Mapping[str, Any] | None) -> dict[str, Any]:
        """The block for ``space``; ``inference`` is the agent tally's snapshot, if any."""
        live = dict.fromkeys((status.value for status in WorkerStatus), 0)
        pending = 0
        watermarks: list[int] = []
        for record in await self._state.list(space, prefix=LIVE_PREFIX):
            try:
                worker = parse_worker(record.value)
            except ValidationError:
                continue
            live[worker.status.value] += 1
            pending += len(worker.pending)
            watermarks.append(worker.watermark)
        track = await self._state.list(space, prefix=TRACK_PREFIX)
        oldest = min(track, key=lambda record: record.key, default=None)
        now = self._clock()
        stored = await self._state.get(space, STATS_KEY)
        stats = stored.value if stored is not None else {}
        today = now.date().isoformat()
        version = await self._state.version(space)
        return {
            "enabled": self._enabled,
            "live": live,
            "pending_inputs": pending,
            "retired_today": _counts(stats.get(RETIRED), (today,))[today],
            "archived_today": _counts(stats.get(ARCHIVED), (today,))[today],
            "compactions": _counts(stats.get(COMPACTIONS), _reasons("compact")),
            "resets": _counts(stats.get(RESETS), _reasons("reset")),
            "routing": _counts(stats.get(ROUTING), RULES),
            "track": {
                "length": len(track),
                "tokens": sum(estimate_tokens(str(r.value.get("text", ""))) for r in track),
            },
            "oldest_watermark": {
                "behind": version - min(watermarks) if watermarks else 0,
                "age_s": (now - oldest.updated_at).total_seconds() if oldest is not None else None,
            },
            "mission_cache": _mission_cache(inference),
        }
