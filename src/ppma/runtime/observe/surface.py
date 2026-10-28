"""Surface growth from durable records (#953): size per day and the add/update split per level.

The surface has no size limit; growth meets resistance that rises with size. Whether that
resistance works is read here, from what the Core already records on every decision: a creating
framing's proposal names ``BasisRef("size", "before=… level=… after=… created=… changed=…
model_created=… new_reason=…")`` and a trim names
``BasisRef("size", "before=… after=… threshold=…")`` (``after`` is missing when the trim changed
nothing). A trim's ``before`` is a size the Core measured too, so it counts toward the day's
largest size, and a trim that changed nothing left the surface at ``before``. Days are UTC
cohorts of the decision record's commit time, including days with no activity. The current
trigger comes from ``surface/size``, the last trim's result.

``model_created`` / ``new_reason`` (#697) count the entries model-written verbs created and how
many of those gave the ``new:`` reason the top resistance level asks for; refs written before
that field existed carry neither key and count in neither, which the report says in its
``limitations`` rather than reading as an unjustified creation. A creation the Core turned into
an update of the item's own entry (§4, ``applying.OVERWRITE_REASON``) counts in neither: the
model faced no admission question.

The scan reads every decision record of the space once, O(decisions), never O(``days``): the
latest size is reported even when it was measured before the window. A ref that does not parse
is counted in ``malformed`` and skipped, never raised through the report.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.core.surface.size import (
    DEFAULT_TRIM_THRESHOLD,
    RESISTANCE_STICKS,
    SIZE_KEY,
    last_after,
    resistance_level,
    trigger_of,
)
from ppma.storage.ports.read import StateReader, StateRecord

_DECISIONS = "decisions/"
_GROWTH = ("before", "level", "after", "created", "changed")
_TRIM = ("before", "threshold")
_COUNTS = ("proposals", "created", "changed", "model_created", "new_reason")
"""The counters of a day or a level, summed over the refs it holds."""
_LEVEL_ZERO = dict.fromkeys(_COUNTS, 0)
"""A level's counters before any of its refs is added."""


def _day(at: datetime) -> str:
    return at.astimezone(UTC).date().isoformat()


def _fields(ref: Any) -> dict[str, int] | None:
    """``key=<non-negative int>`` pairs of a size ref, or ``None`` when any pair is malformed."""
    if not isinstance(ref, str):
        return None
    fields: dict[str, int] = {}
    for pair in ref.split():
        key, eq, value = pair.partition("=")
        # ASCII only: ``isdigit`` alone admits "²", which ``int`` rejects.
        if not (eq and key and value.isascii() and value.isdigit()) or key in fields:
            return None
        fields[key] = int(value)
    return fields


def _parse(ref: Any) -> tuple[str, dict[str, int]] | None:
    """``("growth"|"trim", fields)`` of a ``size`` ref, or ``None`` when it does not parse."""
    fields = _fields(ref)
    if fields is None:
        return None
    if all(key in fields for key in _GROWTH):
        return "growth", fields
    if all(key in fields for key in _TRIM) and "level" not in fields:
        return "trim", fields
    return None


def _empty() -> dict[str, Any]:
    return {
        **_LEVEL_ZERO,
        "last_size": None,
        "max_size": None,
        "levels": {},
        "trims": [],
    }


def _admission(fields: dict[str, int]) -> tuple[int, int]:
    """A growth ref's ``(model_created, new_reason)`` pair, or ``(0, 0)`` when it carries neither.

    A ref written before #697 carries neither key; a ref carrying only one would make the share
    look known when it is not, so the pair is counted whole or not at all.
    """
    if "model_created" in fields and "new_reason" in fields:
        return fields["model_created"], fields["new_reason"]
    return 0, 0


def _new_share(counts: dict[str, int]) -> float | None:
    """Of the entries a model created, the share whose reason began with ``new:`` (#697).

    ``None`` when no model-created entry was counted — no creating run, a ref written before
    the count existed, or an empty cohort — so an unknown share never reads as a bad one.
    """
    created = counts["model_created"]
    return counts["new_reason"] / created if created else None


def _level_rows(levels: dict[int, dict[str, int]]) -> list[dict[str, Any]]:
    """One row per resistance level seen: the share of touched entries it added, and of the
    entries the model created, the share it justified with ``new:``."""
    rows = []
    for level, counts in sorted(levels.items()):
        touched = counts["created"] + counts["changed"]
        rows.append(
            {
                "level": level,
                **counts,
                "add_share": counts["created"] / touched if touched else None,
                "new_share": _new_share(counts),
            }
        )
    return rows


def _finish(counts: dict[str, Any]) -> dict[str, Any]:
    touched = counts["created"] + counts["changed"]
    return {
        **counts,
        "add_share": counts["created"] / touched if touched else None,
        "new_share": _new_share(counts),
        "levels": _level_rows(counts["levels"]),
    }


def _left(kind: str, fields: dict[str, int]) -> int:
    """The size a decision left: its ``after``, or a trim's ``before`` when it changed nothing."""
    return fields["after"] if "after" in fields or kind == "growth" else fields["before"]


def _add(counts: dict[str, Any], kind: str, fields: dict[str, int], at: datetime) -> None:
    after = fields.get("after")
    peak = max(fields["before"] if kind == "trim" else 0, _left(kind, fields))
    counts["max_size"] = peak if counts["max_size"] is None else max(counts["max_size"], peak)
    counts["last_size"] = _left(kind, fields)
    if kind == "trim":
        counts["trims"].append(
            {
                "at": at.isoformat(),
                "before": fields["before"],
                "after": after,
                "threshold": fields["threshold"],
            }
        )
        return
    counts["proposals"] += 1
    counts["created"] += fields["created"]
    counts["changed"] += fields["changed"]
    model_created, new_reason = _admission(fields)
    counts["model_created"] += model_created
    counts["new_reason"] += new_reason
    level = counts["levels"].setdefault(fields["level"], dict(_LEVEL_ZERO))
    level["proposals"] += 1
    level["created"] += fields["created"]
    level["changed"] += fields["changed"]
    level["model_created"] += model_created
    level["new_reason"] += new_reason


class SurfaceGrowth:
    """Read-only, restart-independent daily cohorts of surface size and growth.

    ``base`` is the base trim threshold the Core runs with (``DEFAULT_TRIM_THRESHOLD`` unless
    configured): the first trigger and the unit of the resistance levels. No entry text, ids or
    rationale leave the report.
    """

    def __init__(
        self,
        state: StateReader,
        *,
        clock: Callable[[], datetime],
        base: int = DEFAULT_TRIM_THRESHOLD,
    ) -> None:
        self._state, self._clock, self._base = state, clock, base

    async def _trigger(self, space: str) -> tuple[int | None, int]:
        record = await self._state.get(space, SIZE_KEY)
        value = record.value if record is not None else None
        return last_after(value), trigger_of(value, self._base)

    async def snapshot(self, space: str, *, days: int = 7) -> dict[str, Any]:
        """Last ``days`` UTC calendar days through now (today is partial), at most 366."""
        if not 1 <= days <= 366:
            raise ValueError("days must be in [1, 366]")
        now = self._clock().astimezone(UTC)
        start = now.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=days - 1)
        daily = {_day(start + timedelta(days=i)): _empty() for i in range(days)}
        records: list[StateRecord] = [
            record
            for record in await self._state.list(space, prefix=_DECISIONS)
            if record.updated_at <= now
        ]
        # Commit order, so a day's last size is the size its last decision left.
        records.sort(key=lambda record: (record.updated_at, record.version, record.key))
        latest: tuple[int, str] | None = None
        malformed = 0
        for record in records:
            basis = record.value.get("basis")
            for item in basis if isinstance(basis, list) else ():
                if not isinstance(item, dict) or item.get("kind") != "size":
                    continue
                parsed = _parse(item.get("ref"))
                if parsed is None:
                    malformed += 1
                    continue
                kind, fields = parsed
                latest = (_left(kind, fields), record.updated_at.isoformat())
                if record.updated_at < start:
                    continue
                _add(daily[_day(record.updated_at)], kind, fields, record.updated_at)
        total = _empty()
        for counts in daily.values():
            for key in _COUNTS:
                total[key] += counts[key]
            for level, level_counts in counts["levels"].items():
                into = total["levels"].setdefault(level, dict(_LEVEL_ZERO))
                for key, value in level_counts.items():
                    into[key] += value
            total["trims"].extend(counts["trims"])
            if counts["max_size"] is not None:
                total["max_size"] = max(total["max_size"] or 0, counts["max_size"])
            if counts["last_size"] is not None:
                total["last_size"] = counts["last_size"]
        trimmed, trigger = await self._trigger(space)
        size = latest[0] if latest is not None else None
        return {
            "space": space,
            "from": start.isoformat(),
            "as_of": now.isoformat(),
            "timezone": "UTC",
            "malformed": malformed,
            "current": {
                "size": size,
                "measured_at": latest[1] if latest is not None else None,
                "level": resistance_level(size, self._base) if size is not None else None,
                "base": self._base,
                "sticks": [round(stick * self._base) for stick in RESISTANCE_STICKS],
                "last_trim_after": trimmed,
                "trigger": trigger,
            },
            "limitations": [
                "Sizes are estimated tokens of both rendered surfaces, as the Core measures them.",
                "Only creating framings and trims record a size; other commits do not.",
                "Days are the commit time of the decision record, in UTC.",
                "model_created counts entries a model-written verb created; created also counts "
                "entries the Core's own rules create (rule 2, rule 12, rule 18, holding).",
                "new_reason counts creations whose reason began with 'new:'; the top resistance "
                "level is where the framing asks for it, and refs written before 2026-10-27 "
                "carry neither count, so their new_share is null rather than zero.",
            ],
            "totals": _finish(total),
            "daily": [{"date": day, **_finish(counts)} for day, counts in daily.items()],
        }
