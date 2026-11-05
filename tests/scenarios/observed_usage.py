"""Allowlisted, untrusted per-attempt inference counters from status.json (#1287).

These are observed local counters, not a trusted vote, Actions provenance, a
price-model attestation, or release evidence. Missing values remain unknown.
Never copy arbitrary status fields, model output, URLs or prompts to the report.
"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

MAX_STATUS_BYTES = 1024 * 1024
MAX_COUNTER = 2**63 - 1


def _counter(row: dict[str, Any], key: str) -> int | None:
    value = row.get(key)
    return value if type(value) is int and 0 <= value <= MAX_COUNTER else None


def _cache_count(live: dict[str, Any], side: str) -> int | None:
    unreported = live.get("cache_unreported")
    if not isinstance(unreported, dict) or _counter(unreported, side) != 0:
        return None
    return _counter(live, f"cache_{side}_tokens")


def _latency_seconds(live: dict[str, Any], key: str) -> float | None:
    """One provider-reported task latency, or ``None`` when unobserved (#2052).

    Queue time is parent-measured by the runner; first-answer and complete
    latency can only come from the provider side. An absent or malformed value
    stays an explicit unknown — never zero, which would read as instant.
    """
    value = live.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    # The range test comes first: `math.isfinite` converts to a C double, so
    # an int beyond float range raises OverflowError instead of returning
    # False (the #1287 F1 cost fix; a huge latency stays an unknown).
    if not 0 <= value <= 86_400 or not math.isfinite(value):
        return None
    return float(value)


def _known_cost(classes: Any) -> float | None:
    if not isinstance(classes, dict) or not classes:
        return None
    values: list[float] = []
    for row in classes.values():
        if not isinstance(row, dict):
            return None
        asks = _counter(row, "asks")
        if asks is None:
            return None
        if asks == 0:
            continue
        cost = row.get("cost_usd")
        # `bool` is an `int`, so it is refused before the numeric guard narrows the type.
        if isinstance(cost, bool) or not isinstance(cost, (int, float)):
            return None
        # The range test comes first: `math.isfinite` converts to a C double, so an
        # int beyond float range raises OverflowError instead of returning False, and
        # that error is not caught by the status.json reader (#1287 F1).
        if not 0 <= cost <= 1e12 or not math.isfinite(cost):
            return None
        values.append(float(cost))
    total = sum(values)
    return round(total, 6) if values and math.isfinite(total) else None


def observed_inference_usage(artifact_dir: Path) -> dict[str, Any] | None:
    """Read one isolated attempt's counters, never invent missing provider usage.

    The runner records this as an observation only. A separate authenticated
    vote/evidence join must validate source, price revision, identity and
    completeness before the metrics producer can consider it for a baseline.
    """
    path = artifact_dir / "status.json"
    try:
        if path.is_symlink() or not path.is_file() or path.stat().st_size > MAX_STATUS_BYTES:
            return None
        status = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, ValueError, RecursionError):
        return None
    if not isinstance(status, dict):
        return None
    inference = status.get("inference")
    if not isinstance(inference, dict):
        return None
    live = inference.get("live")
    if not isinstance(live, dict):
        return None
    calls = _counter(live, "calls")
    inputs = _counter(live, "input_tokens")
    outputs = _counter(live, "output_tokens")
    if calls is None or inputs is None or outputs is None:
        return None
    return {
        "source": "status_inference_live",
        "model_calls": calls,
        "input_tokens": inputs,
        "output_tokens": outputs,
        "cache_read_tokens": _cache_count(live, "read"),
        "cache_write_tokens": _cache_count(live, "write"),
        "cost_usd": _known_cost(inference.get("classes")),
        "first_answer_seconds": _latency_seconds(live, "first_token_seconds"),
        "complete_seconds": _latency_seconds(live, "complete_seconds"),
    }
