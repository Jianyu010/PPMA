"""Calendar-owned shapes, manifest and effect comparisons; independent of other Apps."""

import hashlib
import json
from datetime import UTC, datetime, timedelta
from datetime import date as CalendarDate
from typing import Any, Self

from pydantic import AwareDatetime, BaseModel, Field, model_validator

from ppma_contracts.flow import Sensitivity
from ppma_contracts.manifest import AppManifest, EventTypeDecl, ResourceDecl, ToolDecl, ToolEffect


class Block(BaseModel):
    """One timed block; Google Calendar receives the same title and instants PPMA requested."""

    title: str = Field(min_length=1)
    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("block end must follow start")
        return self

    def record(self) -> dict[str, Any]:
        return {
            "summary": self.title,
            "start": {"dateTime": self.start.isoformat()},
            "end": {"dateTime": self.end.isoformat()},
        }

    def matches(self, record: dict[str, Any]) -> bool:
        """A later user edit keeps private properties, but must still become a new fact."""
        try:
            other = Block(
                title=record["summary"],
                start=record["start"]["dateTime"],
                end=record["end"]["dateTime"],
            )
            return other == self and record.get("status") != "cancelled"
        except (ValueError, KeyError, TypeError):
            return False


def _instant(value: Any) -> datetime | None:
    """The instant a Calendar time field names, or ``None`` when it names none or one we cannot
    read."""
    if not isinstance(value, dict):
        return None
    text = value.get("dateTime")
    if not isinstance(text, str):
        return None
    try:
        parsed = datetime.fromisoformat(text)  # Python 3.12 reads Google's trailing ``Z``
    except ValueError:
        return None
    # A time with no offset cannot be compared with an aware instant; read it as none.
    return parsed if parsed.tzinfo is not None else None


class BlockMove(BaseModel):
    """One new time for a block PPMA created; its title and tags stay as the calendar has them."""

    upstream_id: str = Field(min_length=1, pattern=r"^[a-zA-Z0-9_-]+$")
    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("block end must follow start")
        return self

    def record(self) -> dict[str, Any]:
        return {
            "start": {"dateTime": self.start.isoformat()},
            "end": {"dateTime": self.end.isoformat()},
        }

    def matches(self, record: dict[str, Any]) -> bool:
        """The block sits at the asked instants: the effect a move is verified by (#1001)."""
        if record.get("status") == "cancelled":
            return False
        return _instant(record.get("start")) == self.start and (
            _instant(record.get("end")) == self.end
        )


FREE_BUSY_DAYS = 62
"""The longest availability range one read may ask for: a bounded suggestion, not a whole year."""


class FreeBusyRange(BaseModel):
    """One bounded, offset-aware availability window; a naive or inverted range is refused."""

    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("availability window must end after it starts")
        if self.end - self.start > timedelta(days=FREE_BUSY_DAYS):
            raise ValueError(f"availability windows are at most {FREE_BUSY_DAYS} days")
        return self


class BusyWindow(BaseModel):
    """One provider-reported busy interval; an unreadable or empty one is refused."""

    start: AwareDatetime
    end: AwareDatetime

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("busy window must end after it starts")
        return self


def _intervals(busy: list[tuple[datetime, datetime]]) -> list[tuple[datetime, datetime]]:
    """Merge overlapping busy windows so the inferred free time never double-counts a gap."""
    merged: list[tuple[datetime, datetime]] = []
    for start, end in sorted(busy):
        if merged and start <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], end))
        else:
            merged.append((start, end))
    return merged


def freebusy_fact(
    answer: dict[str, Any], *, calendar_id: str, window: FreeBusyRange, now: datetime
) -> dict[str, Any]:
    """The calendar's observed busy windows and the free time inferred between them (#1001).

    Only the selected calendar may appear, and a calendar that reports an error has unknown
    availability: both are refused, because a missing or partial answer must never read as
    "free". Busy windows are what the provider observed; free windows are their complement inside
    the requested range and are labelled as inferred.
    """
    calendars = answer.get("calendars")
    if not isinstance(calendars, dict) or set(calendars) != {calendar_id}:
        raise ValueError("free/busy names a calendar other than the selected one")
    entry = calendars[calendar_id]
    if not isinstance(entry, dict):
        raise ValueError("free/busy entry is not an object")
    if entry.get("errors"):
        raise ValueError("the selected calendar reported an error")
    raw = entry.get("busy", [])
    if not isinstance(raw, list):
        raise ValueError("free/busy busy list is not a list")
    observed = [BusyWindow.model_validate(item) for item in raw]
    clipped = [(max(item.start, window.start), min(item.end, window.end)) for item in observed]
    busy = _intervals([(start, end) for start, end in clipped if end > start])
    free: list[tuple[datetime, datetime]] = []
    cursor = window.start
    for start, end in busy:
        if start > cursor:
            free.append((cursor, start))
        cursor = max(cursor, end)
    if cursor < window.end:
        free.append((cursor, window.end))

    def iso(instant: datetime) -> str:
        return instant.astimezone(UTC).isoformat()

    return {
        "calendar_id": calendar_id,
        "range": {"start": iso(window.start), "end": iso(window.end)},
        "busy": [{"start": iso(start), "end": iso(end)} for start, end in busy],
        "free": [{"start": iso(start), "end": iso(end)} for start, end in free],
        "free_is_inferred": True,
        "source": "google.freebusy",
        "updated_at": now.astimezone(UTC).isoformat(),
    }


class EventTime(BaseModel):
    """Keep Calendar time fields, preserving all-day dates and named timezones."""

    date: CalendarDate | None = None
    dateTime: datetime | None = None
    timeZone: str | None = None


class CalendarEvent(BaseModel):
    """Only business fields cross north; private provider metadata stays in Bridge."""

    id: str = Field(min_length=1, pattern=r"^[a-zA-Z0-9_-]+$")
    etag: str | None = None
    updated: AwareDatetime | None = None
    summary: str = ""
    status: str = "confirmed"
    start: EventTime = Field(default_factory=EventTime)
    end: EventTime = Field(default_factory=EventTime)
    recurrence: list[str] = Field(default_factory=list)

    @property
    def revision(self) -> str:
        """Google cancellation tombstones guarantee an id, but may omit other fields."""
        return (
            self.etag
            or hashlib.sha256(
                json.dumps(self.model_dump(mode="json"), sort_keys=True).encode()
            ).hexdigest()
        )

    def fact(self) -> dict[str, Any]:
        return {
            "upstream_id": self.id,
            "revision": self.revision,
            "title": self.summary,
            "status": self.status,
            "start": self.start.model_dump(mode="json", exclude_none=True),
            "end": self.end.model_dump(mode="json", exclude_none=True),
            "recurrence": self.recurrence,
            "updated_at": self.updated.astimezone(UTC).isoformat() if self.updated else None,
        }


def manifest() -> AppManifest:
    """The connector is an ordinary specialist App with one actuator whose create is upstream.

    ``gcal.add_block`` creates a Calendar event outside the SDK store, so it registers through
    ``tool()`` with a ``reconcile`` hook that verifies an interrupted write (#551).
    """
    return AppManifest(
        app="gcal",
        version="0.1.0",
        display_name="Google Calendar",
        emits=[
            EventTypeDecl(
                type="gcal.event_changed",
                description="A Calendar event was observed or changed.",
                payload_schema={
                    "type": "object",
                    "required": ["upstream_id", "revision", "status"],
                },
                sensitivity=Sensitivity.PERSONAL,
            ),
            EventTypeDecl(
                type="gcal.write_verified",
                description="An uncertain PPMA write was subsequently verified upstream.",
                payload_schema={
                    "type": "object",
                    "required": ["upstream_id", "revision", "command_id"],
                },
                sensitivity=Sensitivity.PERSONAL,
            ),
        ],
        tools=[
            ToolDecl(
                name="gcal.add_block",
                description="Add one timed block to the connected test calendar.",
                effect=ToolEffect.CREATE,
                reversible=True,
                default_threshold=0.5,
                input_schema=Block.model_json_schema(),
            ),
            ToolDecl(
                name="gcal.move_block",
                description=(
                    "Move a block PPMA created to a new time; a block it did not create is refused."
                ),
                effect=ToolEffect.UPDATE,
                reversible=True,
                default_threshold=0.5,
                input_schema=BlockMove.model_json_schema(),
            ),
        ],
        resources=[
            ResourceDecl(
                uri_template="gcal://event/{id}",
                name="Calendar event",
                description="Read an event from this calendar.",
                mime_type="application/json",
            ),
            ResourceDecl(
                uri_template="gcal://freebusy/{start}/{end}",
                name="Calendar availability",
                description=(
                    "Busy windows in a bounded range of the selected calendar, with the gaps"
                    " between them reported as inferred free time."
                ),
                mime_type="application/json",
            ),
        ],
    )
