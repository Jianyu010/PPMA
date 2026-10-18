"""The user's timezone: a per-space setting, and the local times every model question shows (#668).

Storage stays UTC (AGENTS.md §7). What the user reads is written by the model, so the model must
see times as the user lives them: the Core renders every time in a request in the user's zone,
with its offset, and tells the model to write times for the user in that zone.

The setting is one record, ``settings/timezone``: the zone the PPMA app last ``detected`` (the
browser's, reported on every load, so it follows the user when they travel) and the zone the
owner ``pinned`` (or none). A pinned zone wins over a detected one (invariant 11's rule:
detection never replaces what the user set); with neither, the host's zone (``default``).

``USER_ZONE`` carries the zone of the space a trigger runs in, set by the facade around
``handle`` like ``common.trace.TRACE_TOKEN``; ``core.asking`` reads it when it sends a request.
It is never stored.
"""

import re
from collections.abc import Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime, tzinfo
from functools import cache
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from ppma.core.decisions import Delta

TIMEZONE_KEY = "settings/timezone"
"""The space's timezone record: ``{detected, detected_at, pinned, pinned_at}`` (zones are IANA
names, ``None`` when not set)."""

USER_ZONE: ContextVar[tzinfo | None] = ContextVar("ppma_user_zone", default=None)
"""The zone of the space the current trigger runs in, or ``None`` (times stay UTC)."""

Source = Literal["pinned", "detected", "default"]

_INSTANT = re.compile(
    r"\b(\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?)(Z|[+-]\d{2}:\d{2})(?![\d:])"
)
"""An ISO 8601 instant with its offset, as ``datetime.isoformat`` and apps write them."""


def zone(name: str) -> ZoneInfo:
    """The IANA zone ``name``; ``ValueError`` for a name that is not one."""
    if not isinstance(name, str) or not name or name not in _known():
        raise ValueError(f"unknown timezone {name!r}")
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError(f"unknown timezone {name!r}") from exc


@cache
def _known() -> frozenset[str]:
    return frozenset(available_timezones()) | {"UTC"}


@dataclass(frozen=True, slots=True)
class UserZone:
    """A space's timezone setting and the zone it resolves to."""

    zone: str
    source: Source
    detected: str | None = None
    detected_at: str | None = None
    pinned: str | None = None
    pinned_at: str | None = None

    def info(self) -> tzinfo:
        """The resolved zone; plain UTC on a host with no tz database (nothing to look up)."""
        try:
            return ZoneInfo(self.zone)
        except (ZoneInfoNotFoundError, ValueError):
            return UTC

    def as_json(self) -> dict[str, Any]:
        """What the owner's route returns."""
        return {
            "zone": self.zone,
            "source": self.source,
            "detected": self.detected,
            "detected_at": self.detected_at,
            "pinned": self.pinned,
            "pinned_at": self.pinned_at,
        }


def _name(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    try:
        zone(value)
    except ValueError:
        return None
    return value


def read(value: Mapping[str, Any] | None, default: str) -> UserZone:
    """The setting in ``value`` (the stored record, or ``None``), resolved: pinned, else
    detected, else ``default``. A stored name this host does not know is ignored."""
    value = value or {}
    detected, pinned = _name(value.get("detected")), _name(value.get("pinned"))
    common = {
        "detected": detected,
        "detected_at": value.get("detected_at") if detected else None,
        "pinned": pinned,
        "pinned_at": value.get("pinned_at") if pinned else None,
    }
    if pinned is not None:
        return UserZone(zone=pinned, source="pinned", **common)
    if detected is not None:
        return UserZone(zone=detected, source="detected", **common)
    return UserZone(zone=_name(default) or "UTC", source="default", **common)


def detected_delta(value: Mapping[str, Any] | None, name: str, *, at: datetime) -> Delta | None:
    """The record with ``name`` as the detected zone, or ``None`` when it is already held."""
    zone(name)
    current = dict(value or {})
    if current.get("detected") == name:
        return None
    return Delta(
        key=TIMEZONE_KEY, value={**current, "detected": name, "detected_at": at.isoformat()}
    )


def pinned_delta(value: Mapping[str, Any] | None, name: str | None, *, at: datetime) -> Delta:
    """The record with ``name`` pinned (``None`` unpins: the detected zone applies again)."""
    if name is not None:
        zone(name)
    current = dict(value or {})
    return Delta(
        key=TIMEZONE_KEY,
        value={**current, "pinned": name, "pinned_at": at.isoformat() if name else None},
    )


def offset(tz: tzinfo, at: datetime) -> str:
    """``+08:00``: the zone's UTC offset at ``at``."""
    stamp = at.astimezone(tz).isoformat()
    return "+00:00" if stamp.endswith("Z") else stamp[-6:]


def localise(text: str, tz: tzinfo) -> str:
    """``text`` with every ISO 8601 instant in it written in ``tz``, offset kept (the same
    instant; ``2026-10-18T11:56:00+00:00`` → ``2026-10-18T19:56:00+08:00``). Text without one,
    and times without an offset, are left as they are."""

    def local(match: re.Match[str]) -> str:
        stamp, suffix = match.group(1), match.group(2)
        try:
            parsed = datetime.fromisoformat(f"{stamp}{'+00:00' if suffix == 'Z' else suffix}")
        except ValueError:
            return match.group(0)
        return parsed.astimezone(tz).isoformat()

    return _INSTANT.sub(local, text)


def instruction(tz: tzinfo, now: datetime) -> str:
    """What the model is told about the user's zone (appended to every request's instructions)."""
    name = getattr(tz, "key", None) or str(tz)
    return (
        f"The user lives in the timezone {name} (UTC{offset(tz, now)} now). Every time in this "
        f"request is shown in it. Write any time meant for the user in {name} local time, "
        "never in UTC, and keep the offset in times you return in JSON."
    )


def is_utc(tz: tzinfo | None) -> bool:
    """Whether ``tz`` is UTC itself or one of its zero-offset aliases (requests then stay exactly
    as before)."""
    return tz is None or tz is UTC or getattr(tz, "key", None) in _UTC_NAMES


_UTC_NAMES = frozenset(
    {
        *("UTC", "UCT", "Universal", "Zulu", "Etc/UTC", "Etc/UCT", "Etc/Universal", "Etc/Zulu"),
        *("GMT", "GMT0", "GMT+0", "GMT-0", "Greenwich"),
        *("Etc/GMT", "Etc/GMT0", "Etc/GMT+0", "Etc/GMT-0", "Etc/Greenwich"),
    }
)
