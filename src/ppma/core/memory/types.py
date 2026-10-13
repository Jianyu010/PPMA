"""Boundary vocabulary for the memory kernel: enums, provenance and aware-UTC times.

Pure types only; this module imports nothing from the rest of ``ppma`` (ADR-0016 places
``ppma.core.memory`` at the bottom of the layer order). Every timestamp is a timezone-aware UTC
``datetime``; a naive value is rejected at the boundary.
"""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict


def ensure_utc(value: datetime) -> datetime:
    """Reject naive datetimes and normalize aware ones to UTC."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware (UTC)")
    return value.astimezone(UTC)


type AwareUtc = Annotated[datetime, AfterValidator(ensure_utc)]
"""A timezone-aware UTC ``datetime``."""

type JsonPrimitive = str | int | float | bool | None


type JsonValue = JsonPrimitive | list[JsonValue] | dict[str, JsonValue]
"""A JSON-serializable claim value supplied by integration as data."""


class Tier(StrEnum):
    """How an item changes (ADR-0016 §3): working vs consolidated memory."""

    STM = "stm"
    LTM = "ltm"


class Lifecycle(StrEnum):
    """An item's lifecycle (ADR-0016 §2). There is no delete; forgetting is ``deactivated``."""

    ACTIVE = "active"
    SUPERSEDED = "superseded"
    RESOLVED = "resolved"
    DEACTIVATED = "deactivated"


class Origin(StrEnum):
    """Where a belief came from (ADR-0016 §2).

    ``APP`` is an app-held record reported by its authoritative source (the app named by the
    category's identity source field): the app's own statement, not an inference. ``APP_FACT`` is
    any other fact an app sent, which PPMA may still treat as an adopted belief.
    """

    USER = "user"
    APP = "app"
    APP_FACT = "app_fact"
    INFERRED = "inferred"
    GUIDE = "guide"


class LinkRelation(StrEnum):
    """A typed relation between items (ADR-0016 §2, §3)."""

    CONTRADICTS = "contradicts"
    SUPPORTS = "supports"
    DERIVED_FROM = "derived_from"
    RELATED = "related"


class SourceRef(BaseModel):
    """One observation's origin: the app and the ledger event it came from."""

    model_config = ConfigDict(frozen=True)

    app: str
    event_id: str
    kind: Literal["event", "outcome", "timer", "dispatch", "user"] = "event"


class Provenance(BaseModel):
    """Who changed memory, on what basis (AGENTS.md invariant 9). Always recorded."""

    model_config = ConfigDict(frozen=True)

    at: AwareUtc
    actor: str = "epistemic.commit"
    trigger: str = ""
    decision_id: str | None = None
    event_ids: tuple[str, ...] = ()
    basis: tuple[str, ...] = ()
