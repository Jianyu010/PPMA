"""Calibration quality from durable records (ADR-0006's tracked metric, #821).

Joins each learned command's ``calibration/issued/`` record with its judged outcome label and
reports how well the emitted confidences matched: the Brier score, a reliability table and the
judged labels per bucket. Read only, through ``StateReader``.
"""

from collections.abc import Mapping, Sequence
from typing import Any

from ppma.core.calibration import judged_pairs
from ppma.storage.ports.read import StateReader


def reliability(pairs: Sequence[tuple[Mapping[str, Any], bool]]) -> dict[str, Any]:
    """How well emitted confidences matched judged outcomes (ADR-0006's tracked metric).

    ``brier`` is the mean squared error of the emitted confidence; ``bins`` the reliability
    table by emitted confidence (tenths); ``buckets`` per coarse bucket, with the labels a fit
    would use; ``versions`` per engine version, which is the evidence a version must gather
    before its self-rating counts (#156). ``None`` ratios when nothing is judged yet, never a
    perfect score.
    """
    bins = [{"count": 0, "confidence_sum": 0.0, "correct": 0} for _ in range(10)]
    buckets: dict[str, dict[str, Any]] = {}
    versions: dict[str, dict[str, Any]] = {}
    squared = 0.0
    correct = 0
    for record, ok in pairs:
        emitted = record.get("confidence")
        if isinstance(emitted, bool) or not isinstance(emitted, int | float):
            continue
        value = min(1.0, max(0.0, float(emitted)))
        squared += (value - float(ok)) ** 2
        correct += int(ok)
        cell = bins[min(9, int(value * 10))]
        cell["count"] += 1
        cell["confidence_sum"] += value
        cell["correct"] += int(ok)
        name = record.get("tool")
        if isinstance(name, str):
            entry = buckets.setdefault(name, {"judged": 0, "correct": 0, "confidence_sum": 0.0})
            entry["judged"] += 1
            entry["correct"] += int(ok)
            entry["confidence_sum"] += value
        version = record.get("model_version")
        if isinstance(version, str):
            graded = versions.setdefault(version, {"judged": 0, "correct": 0, "squared": 0.0})
            graded["judged"] += 1
            graded["correct"] += int(ok)
            graded["squared"] += (value - float(ok)) ** 2
    judged_count = sum(cell["count"] for cell in bins)
    return {
        "judged": judged_count,
        "correct": correct,
        "brier": squared / judged_count if judged_count else None,
        "bins": [
            {
                "lower": index / 10,
                "upper": (index + 1) / 10,
                "count": cell["count"],
                "mean_confidence": cell["confidence_sum"] / cell["count"]
                if cell["count"]
                else None,
                "correct_rate": cell["correct"] / cell["count"] if cell["count"] else None,
            }
            for index, cell in enumerate(bins)
        ],
        "buckets": [
            {
                "bucket": name,
                "judged": entry["judged"],
                "correct_rate": entry["correct"] / entry["judged"],
                "mean_confidence": entry["confidence_sum"] / entry["judged"],
            }
            for name, entry in sorted(buckets.items())
        ],
        "versions": [
            {
                "version": name,
                "judged": entry["judged"],
                "correct_rate": entry["correct"] / entry["judged"],
                "brier": entry["squared"] / entry["judged"],
            }
            for name, entry in sorted(versions.items())
        ],
    }


class CalibrationReport:
    """The reliability summary of a space, for ``/_local/status``."""

    def __init__(self, state: StateReader) -> None:
        self._state = state
        self._reports: dict[str, tuple[int, dict[str, Any]]] = {}

    async def snapshot(self, space: str) -> dict[str, Any]:
        """The summary at the space's current version; a poll at an unchanged version is free."""
        version = await self._state.version(space)
        cached = self._reports.get(space)
        if cached is None or cached[0] != version:
            cached = (version, reliability(await judged_pairs(self._state, space)))
            self._reports[space] = cached
        return cached[1]
