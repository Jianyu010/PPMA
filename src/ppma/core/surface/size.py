"""Surface size: the estimate behind the trim trigger and the resistance levels (spec §10, #953).

Every ask that reads a surface reads the part of it closest to what it is about, under a budget of
its own (spec §5); the surface's size is what a commit, a trim and every one of those budgets are
measured against. Size never meets a wall (owner, #953): the surface may grow as far as the model
judges it needs. It meets two soft forces instead.

- **Trim trigger.** The Core measures the rendered surfaces after each commit and records
  ``ppma.surface_oversize`` above the *trigger*: the base threshold, or, once a trim has run, the
  size that trim left plus ``TRIM_HEADROOM`` (100%, #1279), whichever is larger. A trim aims for
  ``TRIM_AIM_SHARE`` of the trigger it passed; the trigger then moves, so a surface made mostly of
  lasting entries is not trimmed again on every commit, only after it has grown by the headroom
  again. A pass that missed its aim never raises the trigger above the one it ran at (#1279): the
  leftover is read as the aim, so a surface neither rules nor the model can shrink does not ratchet
  the trigger up pass after pass. Such a pass also records ``retry_at`` (``TRIM_RETRY``), just like
  a failed one, so it is not trimmed minute after minute. Only a trim whose every ask answered
  moves the size (#1148): a trim with a failed ask leaves the trigger where it was and is retried
  at that trigger after ``TRIM_RETRY``, so failures never ratchet it up.
- **Resistance.** Jurisdiction is told, more firmly at each of ``RESISTANCE_STICKS`` (shares of
  the base threshold), to update what PPMA holds rather than add to it. Above the last stick the
  wording stays the same however large the surface grows; adding is never refused.
"""

import math
from collections.abc import Mapping
from datetime import datetime, timedelta
from typing import Any

from ppma.core.surface.render import estimate_tokens

DEFAULT_TRIM_THRESHOLD = 64_000
"""The base threshold, in tokens of rendered surface (owner decision, spec §10): the first size
at which a trimming pass runs, and the unit of the resistance sticks."""

TRIM_HEADROOM = 1.0
"""How much a surface must grow past what the last trim left before the next one runs (#1279).

A trim aims for half the trigger it passed (``TRIM_AIM_SHARE``), so a pass that reached its aim
leaves a trigger twice what it left, and one that could not leaves the trigger it ran at: the
trigger can fall, but never rises past the one a trim passed."""

TRIM_AIM_SHARE = 0.5
"""The share of the trigger a trim aims for (#1279). The space below it is the hysteresis band:
the next pass is at least that far off, instead of just above what the last one left."""

RESISTANCE_STICKS = (0.5, 1.0)
"""The shares of the base threshold at which jurisdiction's resistance to new entries steps up."""

TRIM_RETRY = timedelta(hours=1)
"""How long after a trim with a failed ask the next trim waits, at the same trigger (#1148)."""

SIZE_KEY = "surface/size"
"""The state key holding the last complete trim's result, ``{"after": tokens, "at": time,
"complete": true}``, the ``aim`` the pass was given (#1279), and ``retry_at``: the earliest time
the next trim may run, after a trim with a failed ask (#1148) or a complete pass that could not
reach its aim (#1279). A record without ``complete`` was written before #1148, possibly by a failed
trim, so its ``after`` is not trusted: the trigger is the base until a complete trim."""


def measure(rendered_external: str, rendered_internal: str) -> int:
    """The size of both rendered surfaces, in estimated tokens."""
    return estimate_tokens(rendered_external) + estimate_tokens(rendered_internal)


def next_trigger(after: int, base: int, aim: int | None = None) -> int:
    """The size above which the next trim runs, once a trim left the surface at ``after``.

    A pass that missed its ``aim`` does not raise the ceiling (#1279): its leftover is read as
    the aim, half the trigger it ran at, so the next trigger is that trigger (within rounding)
    instead of twice a surface it could not shrink. A pass that reached its aim leaves a trigger
    ``TRIM_HEADROOM`` above what it left."""
    if aim is not None:
        after = min(after, aim)
    return max(base, math.ceil(after * (1 + TRIM_HEADROOM)))


def aim_of(trigger: int) -> int:
    """The size a trim aims for: ``TRIM_AIM_SHARE`` of the trigger it passed (#1279)."""
    return max(1, math.ceil(trigger * TRIM_AIM_SHARE))


def last_after(record: Mapping[str, Any] | None) -> int | None:
    """The size the last complete trim left, from a ``SIZE_KEY`` value; None when there is none."""
    if record is None or record.get("complete") is not True:
        return None
    after = record.get("after")
    if not isinstance(after, int) or isinstance(after, bool) or after < 0:
        return None
    return after


def complete_record(
    after: int, now: datetime, *, aim: int | None = None, wait: bool = True
) -> dict[str, Any]:
    """The ``SIZE_KEY`` value after a trim whose every ask answered: the size it left and the
    ``aim`` it was given; when it could not reach it, the time it may run again (#1279).

    ``wait`` is False for a rules-only pass: it keeps the aim (so the trigger cannot ratchet up)
    but records no retry time, because the cheap rules that brought the surface under the trigger
    must not throttle themselves for an hour (#1279 F4)."""
    found: dict[str, Any] = {"after": after, "at": now.isoformat(), "complete": True}
    if aim is not None:
        found["aim"] = aim
        if wait and after > aim:
            found["retry_at"] = (now + TRIM_RETRY).isoformat()
    return found


def record_aim(record: Mapping[str, Any] | None) -> int | None:
    """The ``aim`` a complete trim's record carries (#1279); None for one written without it."""
    value = record.get("aim") if record is not None else None
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        return None
    return value


def trigger_of(record: Mapping[str, Any] | None, base: int) -> int:
    """The trim trigger a ``SIZE_KEY`` value sets: the base until a complete trim has run."""
    after = last_after(record)
    if after is None:
        return base
    return next_trigger(after, base, record_aim(record))


def retry_at(record: Mapping[str, Any] | None) -> datetime | None:
    """When a trim may run again after one with a failed ask (#1148); None when it may now."""
    value = record.get("retry_at") if record is not None else None
    if not isinstance(value, str):
        return None
    try:
        found = datetime.fromisoformat(value)
    except ValueError:
        return None
    return found if found.tzinfo is not None else None


def resume_slice(record: Mapping[str, Any] | None) -> int | None:
    """The slice the last trim ran out of time before asking (#1158 F2), where the next starts."""
    value = record.get("resume_slice") if record is not None else None
    if not isinstance(value, int) or isinstance(value, bool) or value < 1:
        return None
    return value


def failed_record(
    record: Mapping[str, Any] | None, now: datetime, *, resume: int | None = None
) -> dict[str, Any]:
    """The ``SIZE_KEY`` value after a trim with a failed ask (#1148): the last complete trim's
    result unchanged, so the trigger stays, and a retry no sooner than ``TRIM_RETRY``. ``resume``
    is the first slice the pass ran out of time before asking: the retry starts there (#1158 F2).
    """
    after = last_after(record)
    kept = {} if after is None or record is None else {**record, "after": after}
    kept.pop("retry_at", None)
    kept.pop("resume_slice", None)
    found = {**kept, "retry_at": (now + TRIM_RETRY).isoformat()}
    if resume is not None:
        found["resume_slice"] = resume
    return found


def resistance_level(size: int, base: int) -> int:
    """How many resistance sticks ``size`` has passed: 0 (adding is free) up to the last."""
    return sum(1 for stick in RESISTANCE_STICKS if size >= stick * base)
