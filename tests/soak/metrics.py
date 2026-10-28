"""The soak's metrics and the comparison with the previous night (#330).

Metrics are reported, never judged as pass/fail. They are the measurable factors a later
automatic rollback will read, so each has a threshold here and ``compare`` lists the breaches;
nothing acts on them yet. The only dollar figure is the per-class ``cost_usd``, which is what the
provider reported and ``null`` when any of the class's answers left it unknown.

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
- ``flow_holds``: commands core rule 13 withheld, one per held label (ADR-0033: the policy is
  expected to over-block at first, #437); ``flow_holds_ask`` were undecided pairs,
  ``flow_holds_deny`` denied ones, and ``flow`` has the per-pair rows and the refusals by task.
- ``engine_refusals``: asks an engine was not cleared for (``NotClearedError``), refused unsent.
  The soak clears every label for its engine, so a night should have none.
- ``classes``: the night's asks by service class (``system1``/``system2``, #154), as
  ``/_local/status.inference.classes`` gives them (#161): asks, calls, re-asks, mean latency,
  provider-reported cost (``null`` while any answer's cost is unknown) and failures/refusals.
  ``fallbacks``/``fallback_rate`` are ``null`` here because a soak take has one engine route and
  no System-1 slot to fall back from; the configured-engines deployment reports them instead.
"""

from dataclasses import dataclass
from math import ceil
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
    "flow_holds": Threshold("relative", 0.5),
    "engine_refusals": Threshold("absolute", 0),
}
"""First guesses, to be tuned on real nights: a rise past one of these is a breach."""


def _ratio(numerator: float, denominator: float) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def _cache_usage(
    live: dict[str, Any], asks: int, input_tokens: int
) -> dict[str, int | float | None]:
    """Cache *read* is a subset of prompt input; unreported is not a miss.

    ``hits`` in inference status are cassette replay answers, unrelated to the
    provider's prompt cache. Missing fields in older engines/reports stay unknown.
    """
    unreported = live.get("cache_unreported")
    unreported = unreported if isinstance(unreported, dict) else {}

    def count(value: Any, *, ceiling: int) -> int | None:
        return value if type(value) is int and 0 <= value <= ceiling else None

    read = count(live.get("cache_read_tokens"), ceiling=input_tokens)
    write = count(live.get("cache_write_tokens"), ceiling=input_tokens)
    missing_read = count(unreported.get("read"), ceiling=asks)
    missing_write = count(unreported.get("write"), ceiling=asks)
    miss: int | None = None
    ratio: float | None = None
    if read is not None and missing_read == 0 and asks > 0 and input_tokens > 0:
        miss = input_tokens - read
        ratio = _ratio(read, input_tokens)
    return {
        "cache_read_tokens": read,
        "cache_write_tokens": write,
        "cache_read_unreported": missing_read,
        "cache_write_unreported": missing_write,
        "cache_miss_tokens": miss,
        "cache_hit_ratio": ratio,
    }


def measure(seen: Observation) -> dict[str, Any]:
    """The night's metrics, from its ledger and its ``/_local/status.inference`` tally."""
    tally = seen.status.get("inference") or {}
    live = tally.get("live") or {}
    hits = tally.get("hits") or {}
    failures = tally.get("failures") or {}
    calls = int(live.get("calls") or 0)
    # A failed ask raised instead of answering, so its own call count is unknown: count one. An
    # engine refusal (``not_cleared``, also counted as permanent) never reached the engine.
    failed = int(failures.get("transient") or 0) + int(failures.get("permanent") or 0)
    failed = max(0, failed - int(failures.get("not_cleared") or 0))
    # A *failed ask* is one that never answered at all. A transient failure that a retry then
    # recovered is not one: it is already counted by ``retries``, and on the soak's small ask
    # counts a single retry alone would read as a large failed-ask rate (#1553 review F1).
    exhausted = max(0, int(failures.get("permanent") or 0) - int(failures.get("not_cleared") or 0))
    asks = int(live.get("asks") or 0)
    input_tokens = int(live.get("input_tokens") or 0)
    output_tokens = int(live.get("output_tokens") or 0)
    kinds = [entry.get("kind") for entry in seen.ledger]
    events = sum(
        1
        for entry in seen.ledger
        if entry.get("kind") == "outcome"
        or (entry.get("kind") == "event" and entry.get("source_app") != "ppma")
    )
    decisions = [entry for entry in seen.ledger if entry.get("kind") == "decision"]
    flow = seen.status.get("flow") or {}
    holds = flow.get("holds") or {}
    refused = flow.get("refused") or {}
    sample = sorted(seen.ask_wall_seconds)
    # Nearest-rank P95 of completed physical asks, not end-to-end phase time. None means that
    # no trusted timing sample was observed; the Nightly watchdog must not invent a zero.
    p95 = round(sample[ceil(0.95 * len(sample)) - 1], 3) if sample else None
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
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        **_cache_usage(live, asks, input_tokens),
        "model_latency_p95_s": p95,
        "model_latency_samples": len(sample),
        # Token cost proxy: normalize across small variations in the number of events. USD is
        # intentionally not inferred from an untrusted or stale model price table.
        "tokens_per_ask": (
            round(
                (input_tokens + output_tokens) / asks,
                3,
            )
            if asks
            else None
        ),
        "failed_ask_rate": _ratio(exhausted, asks + exhausted),
        "wall_seconds": round(sum(seen.phases.values()), 1),
        "tasks": dict(tally.get("tasks") or {}),
        "flow_holds": int(holds.get("total") or 0),
        "flow_holds_ask": int(holds.get("ask") or 0),
        "flow_holds_deny": int(holds.get("deny") or 0),
        "engine_refusals": int(refused.get("total") or 0),
        # Per-service-class ask counts, latency, cost and refusals (#161).
        "classes": dict(tally.get("classes") or {}),
        "flow": {
            "holds": list(holds.get("pairs") or []),
            "refused": dict(refused.get("tasks") or {}),
        },
        # The mission Workers' status block, as ``/_local/status`` gave it (#918, #910).
        "workers": dict(seen.status.get("workers") or {}),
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
        if name not in previous:
            continue  # a metric the previous report did not have yet has no baseline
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
