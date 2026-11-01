"""Deterministic interruption policy (ADR-0045), separate from feed delivery.

An allowance is a durable reservation for one command, not evidence that an OS showed it.
Reservations survive retries/restarts; the desktop keeps its own shown receipts. Local days
and quiet-hour boundaries use the owner's zone, including DST gaps and repeated times.
"""

import re
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta, tzinfo
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

SETTING = "settings/interruptions"
RECEIPTS = "interruptions/reserved/"
DEFAULT_CAPS = {"off": 0, "quiet": 3, "balanced": 10, "active": 15, "eager": 20}

Needs = Callable[[str], Awaitable[Sequence[dict[str, Any]]]]
"""Feed items that ask the owner for something and are not commands (#2232).

The budget is about contact, not about commands: a publication waiting for the owner, or a thing
that failed and needs retrying, deserves the same quiet hours and the same daily cap. A source
answers with the same item dict the Feed already serves, so a new one needs no new record type —
and the source lives where the records it reads live, injected from the composition point so this
policy never learns where they are kept.
"""


class QuietHours(BaseModel):
    """A daily wall-clock interval; equal endpoints explicitly disable quiet hours."""

    model_config = ConfigDict(extra="forbid")
    start: str = "22:00"
    end: str = "07:00"

    @field_validator("start", "end")
    @classmethod
    def valid_time(cls, value: str) -> str:
        """Require unambiguous, minute-resolution local times."""
        if re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", value) is None:
            raise ValueError("use HH:MM, from 00:00 through 23:59")
        return value


class OwnerSetting(BaseModel):
    """Whole owner pin set; null unpins a field without erasing detected hours."""

    model_config = ConfigDict(extra="forbid")
    pinned_quiet_hours: QuietHours | None = None
    pinned_cap: int | None = Field(default=None, ge=0, le=1000, strict=True)


def resolve(record: Mapping[str, Any] | None, level: str) -> dict[str, Any]:
    """Resolve independent pins over detected hours and the proactivity-level cap."""
    record = record or {}
    hours = record.get("pinned_quiet_hours") or record.get("detected_quiet_hours")
    return {
        **record,
        "quiet_hours": QuietHours.model_validate(hours or {}).model_dump(),
        "cap": record.get("pinned_cap")
        if record.get("pinned_cap") is not None
        else DEFAULT_CAPS[level],
        "quiet_source": "pinned"
        if record.get("pinned_quiet_hours")
        else ("detected" if record.get("detected_quiet_hours") else "default"),
    }


def is_quiet(now: datetime, zone: tzinfo, hours: Mapping[str, str]) -> bool:
    """Whether this instant is inside [start, end) in the user's wall clock."""
    start, end = hours["start"], hours["end"]
    at = now.astimezone(zone).strftime("%H:%M")
    return start <= at < end if start <= end else at >= start or at < end


def next_allowed(
    now: datetime, zone: tzinfo, hours: Mapping[str, str], *, capped: bool
) -> datetime:
    """Next non-quiet minute, after local midnight if capped (DST folds/gaps included).

    Advance UTC instants rather than constructing nonexistent or ambiguous local instants.
    At most two local days are needed for a valid interval; three days cover offset changes.
    """
    today = now.astimezone(zone).date()
    candidate = now.astimezone(UTC).replace(second=0, microsecond=0)
    if candidate < now:
        candidate += timedelta(minutes=1)
    for _ in range(3 * 24 * 60):
        if (not capped or candidate.astimezone(zone).date() > today) and not is_quiet(
            candidate, zone, hours
        ):
            return candidate
        candidate += timedelta(minutes=1)
    raise ValueError("no allowed interruption minute in the next three days")


def proposal(text: str, hours: Mapping[str, str]) -> dict[str, Any] | None:
    """Recognise an explicit before-time request, proposing a pin without applying it.

    Deliberately accepts only complete, simple requests, so quoted text and unrelated requests
    cannot change a setting. Other wording remains an ordinary user request, as does a request
    whose proposed interval would be empty (equal endpoints mean quiet hours off) or would
    silence most of the day.
    """
    found = re.fullmatch(
        r"(?:don't|do not) bother me before (\d{1,2})(?::(\d{2}))?[.!]?",
        text.strip(),
        re.IGNORECASE,
    ) or re.fullmatch(
        r"(?:早上)?(\d{1,2})(?:[:\uFF1A](\d{2}))?点?前(?:请)?(?:别|不要)打扰我[。\uFF01]?",
        text.strip(),
    )
    if found is None:
        return None
    hour, minute = int(found[1]), int(found[2] or 0)
    if hour > 23 or minute > 59:
        return None
    # Keep the current start only for an overnight interval. A daytime or disabled interval
    # (equal endpoints) must not turn "before 07:00" into a quiet window from noon/midnight
    # until the next morning; fall back to the ordinary evening start instead.
    start = hours["start"] if hours["start"] > hours["end"] else QuietHours().start
    end = f"{hour:02d}:{minute:02d}"
    # Equal endpoints switch quiet hours off: a proposal must never do that silently. Reusing an
    # evening start for a noon-or-later end would quiet 20-23 hours a day (22:00-20:00), not just
    # the morning the request names, so both stay ordinary requests instead of a harmful pin.
    if start == end or end >= "12:00":
        return None
    return {"start": start, "end": end}
