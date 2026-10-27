"""Surface size: the estimate behind the trim trigger and the resistance levels (spec §10, #953).

Every ask that reads a surface reads the part of it closest to what it is about, under a budget of
its own (spec §5); the surface's size is what a commit, a trim and every one of those budgets are
measured against. Size never meets a wall (owner, #953): the surface may grow as far as the model
judges it needs. It meets two soft forces instead.

- **Trim trigger.** The Core measures the rendered surfaces after each commit and records
  ``ppma.surface_oversize`` above the *trigger*: the base threshold, or, once a trim has run, the
  size that trim left plus ``TRIM_HEADROOM``, whichever is larger. A trim compresses as much as it
  can and names no target; the trigger then moves, so a surface made mostly of lasting entries is
  not trimmed again on every commit, only after it has grown by the headroom again. Only a trim
  whose every ask answered moves it (#1148): a trim with a failed ask leaves the trigger where it
  was and is retried at that trigger after ``TRIM_RETRY``, so failures never ratchet it up.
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

TRIM_HEADROOM = 0.25
"""How much a surface must grow past what the last trim left before the next one runs."""

RESISTANCE_STICKS = (0.5, 1.0)
"""The shares of the base threshold at which jurisdiction's resistance to new entries steps up."""

TRIM_RETRY = timedelta(hours=1)
"""How long after a trim with a failed ask the next trim waits, at the same trigger (#1148)."""

SIZE_KEY = "surface/size"
"""The state key holding the last complete trim's result, ``{"after": tokens, "at": time,
"complete": true}``, and, after a trim with a failed ask, ``retry_at``: the earliest time the next
trim may run (#1148). A record without ``complete`` was written before #1148, possibly by a
failed trim, so its ``after`` is not trusted: the trigger is the base until a complete trim."""


def measure(rendered_external: str, rendered_internal: str) -> int:
    """The size of both rendered surfaces, in estimated tokens."""
    return estimate_tokens(rendered_external) + estimate_tokens(rendered_internal)


def next_trigger(after: int, base: int) -> int:
    """The size above which the next trim runs, once a trim left the surface at ``after``."""
    return max(base, math.ceil(after * (1 + TRIM_HEADROOM)))


def last_after(record: Mapping[str, Any] | None) -> int | None:
    """The size the last complete trim left, from a ``SIZE_KEY`` value; None when there is none."""
    if record is None or record.get("complete") is not True:
        return None
    after = record.get("after")
    if not isinstance(after, int) or isinstance(after, bool) or after < 0:
        return None
    return after


def complete_record(after: int, now: datetime) -> dict[str, Any]:
    """The ``SIZE_KEY`` value after a trim whose every ask answered: the size it left."""
    return {"after": after, "at": now.isoformat(), "complete": True}


def trigger_of(record: Mapping[str, Any] | None, base: int) -> int:
    """The trim trigger a ``SIZE_KEY`` value sets: the base until a complete trim has run."""
    after = last_after(record)
    return base if after is None else next_trigger(after, base)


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
