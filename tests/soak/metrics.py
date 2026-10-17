"""The soak's metrics and the comparison with the previous night (#330).

Metrics are reported, never judged as pass/fail. They are the measurable factors a later
automatic rollback will read, so each has a threshold here and ``compare`` lists the breaches;
nothing acts on them yet. No dollar cost is measured, only counts.

- ``model_calls``: calls made to the model: ``live.calls`` (re-asks included) plus one per failed
  ask (a lower bound: a failed ask reports no count of its own).
- ``asks``: questions answered live. ``hits`` are cassette answers (0 on a fresh recording).
- ``reasks``: ``model_calls - asks``, the calls spent on correcting a malformed answer.
- ``correction_rate``: ``reasks / asks``.
- ``retries``: asks that failed transiently, each retried by its lane.
- ``failed_asks``: asks that failed permanently.
- ``failed_decisions``: triggers PPMA could not decide on (``failure`` ledger entries and decisions
  recording a failure; see ``checks.failed_triggers``).
- ``empty_decisions``: decisions with activation ``noop``, except the noops that only record how
  surface changes were coalesced into wakes or an import's markers were ordered
  (``SCHEDULING_NOOPS``: joined a running wake, no wake left due, an open its finish already did):
  how many of those a night has depends on timing.
- ``decisions``, ``commands``, ``events`` (app events and outcomes recorded) and
  ``asks_per_event``: ``asks / events``.
- ``input_tokens``, ``output_tokens`` and ``wall_seconds``, for context.
"""

from dataclasses import dataclass
from typing import Any

from ppma.core.facade import SCHEDULING_NOOPS
from tests.soak.checks import failed_trigger_entries
from tests.soak.driver import Observation


@dataclass(frozen=True)
class Threshold:
    """A breach is ``current - previous > limit`` (``absolute``) or ``> limit * previous``
    (``relative``, from a non-zero previous; from zero, any rise is a breach)."""

    kind: str
    limit: float


THRESHOLDS: dict[str, Threshold] = {
    "model_calls": Threshold("relative", 0.25),
    "correction_rate": Threshold("absolute", 0.05),
    "retries": Threshold("absolute", 2),
    "failed_asks": Threshold("absolute", 0),
    "failed_decisions": Threshold("absolute", 0),
    "empty_decisions": Threshold("relative", 0.5),
    "asks_per_event": Threshold("relative", 0.25),
}
"""First guesses, to be tuned on real nights: a rise past one of these is a breach."""


def _ratio(numerator: float, denominator: float) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def measure(seen: Observation) -> dict[str, Any]:
    """The night's metrics, from its ledger and its ``/_local/status.inference`` tally."""
    tally = seen.status.get("inference") or {}
    live = tally.get("live") or {}
    hits = tally.get("hits") or {}
    failures = tally.get("failures") or {}
    calls = int(live.get("calls") or 0)
    # A failed ask raised instead of answering, so its own call count is unknown: count one.
    failed = int(failures.get("transient") or 0) + int(failures.get("permanent") or 0)
    asks = int(live.get("asks") or 0)
    kinds = [entry.get("kind") for entry in seen.ledger]
    events = sum(
        1
        for entry in seen.ledger
        if entry.get("kind") == "outcome"
        or (entry.get("kind") == "event" and entry.get("source_app") != "ppma")
    )
    decisions = [entry for entry in seen.ledger if entry.get("kind") == "decision"]
    return {
        "model_calls": calls + failed,
        "asks": asks,
        "hits": int(hits.get("asks") or 0),
        "misses": int(tally.get("misses") or 0),
        "reasks": calls - asks,
        "correction_rate": _ratio(calls - asks, asks),
        "retries": int(failures.get("transient") or 0),
        "failed_asks": int(failures.get("permanent") or 0),
        "failed_decisions": len(failed_trigger_entries(seen)),
        "empty_decisions": sum(
            1
            for d in decisions
            if d.get("activation") == "noop" and d.get("rationale") not in SCHEDULING_NOOPS
        ),
        "decisions": len(decisions),
        "commands": kinds.count("command"),
        "events": events,
        "asks_per_event": _ratio(asks, events),
        "input_tokens": int(live.get("input_tokens") or 0),
        "output_tokens": int(live.get("output_tokens") or 0),
        "wall_seconds": round(sum(seen.phases.values()), 1),
        "tasks": dict(tally.get("tasks") or {}),
    }


def _breached(threshold: Threshold, previous: float, current: float) -> bool:
    rise = current - previous
    if threshold.kind == "absolute":
        return rise > threshold.limit
    if previous == 0:
        return current > 0
    return rise > threshold.limit * previous


def compare(previous: dict[str, Any] | None, current: dict[str, Any]) -> dict[str, Any]:
    """Each thresholded metric against the previous night's; ``breaches`` names those past it.

    ``previous`` is the previous report's ``metrics`` (``None`` on the first night).
    """
    if previous is None:
        return {"metrics": {}, "breaches": []}
    rows: dict[str, Any] = {}
    breaches: list[str] = []
    for name, threshold in THRESHOLDS.items():
        before = float(previous.get(name) or 0)
        now = float(current.get(name) or 0)
        breached = _breached(threshold, before, now)
        rows[name] = {
            "previous": before,
            "current": now,
            "delta": round(now - before, 4),
            "threshold": {"kind": threshold.kind, "limit": threshold.limit},
            "breached": breached,
        }
        if breached:
            breaches.append(name)
    return {"metrics": rows, "breaches": breaches}
