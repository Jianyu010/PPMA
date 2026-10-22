"""Calendar-owned shapes, manifest and effect comparisons; independent of other Apps."""

import hashlib
import json
from datetime import UTC, datetime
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
            )
        ],
    )
