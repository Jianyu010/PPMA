"""Resolve explicit epoch-relative fixture timestamps without changing other input values."""

import re
from datetime import UTC, datetime, timedelta
from typing import Any

from ppma.hyper_agent.adapters.replay.cassette import CassetteError

_DURATION = re.compile(r"P(?:(\d+)D)?(?:T(?:(\d+)H)?(?:(\d+)M)?(?:(\d+(?:\.\d+)?)S)?)?")
_STEP = re.compile(r"([+-])(P[^+-]+)")


def relative(value: Any, epoch: datetime) -> Any:
    """``@today`` is epoch midnight; signed ISO day/time durations move it explicitly."""
    if isinstance(value, dict):
        return {key: relative(item, epoch) for key, item in value.items()}
    if isinstance(value, list):
        return [relative(item, epoch) for item in value]
    if not isinstance(value, str) or not value.startswith(("@today", "@date(today")):
        return value
    date_only = value.startswith("@date(")
    expression = value[6:-1] if date_only and value.endswith(")") else value[1:]
    if not expression.startswith("today"):
        raise CassetteError(f"invalid relative fixture time: {value!r}")
    tail = expression[5:]
    steps = list(_STEP.finditer(tail))
    if "".join(step[0] for step in steps) != tail:
        raise CassetteError(f"invalid relative fixture time: {value!r}")
    moment = epoch.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    for step in steps:
        duration = _DURATION.fullmatch(step[2])
        if duration is None or not any(duration.groups()):
            raise CassetteError(f"invalid fixture duration: {step[2]!r}")
        days, hours, minutes, seconds = (float(part or 0) for part in duration.groups())
        delta = timedelta(days=days, hours=hours, minutes=minutes, seconds=seconds)
        moment += delta if step[1] == "+" else -delta
    return moment.date().isoformat() if date_only else moment.isoformat()
