"""Entries: the Core's working values (spec §4).

Frozen Pydantic models because entries are state values: ``model_dump(mode="json")`` and
``model_validate`` round-trip them. Every timestamp is a timezone-aware UTC ``datetime``; a naive
value is rejected at the boundary. The evidence list is the one part of an entry that never
leaves the Core (spec §14 rule 6): ``render`` shows only its count. The Committer stores
replicas out of line (#294); loaded entries carry the total count and no historical replicas.
"""

from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    SerializerFunctionWrapHandler,
    model_serializer,
    model_validator,
)

from ppma_contracts.flow import Sensitivity


def ensure_utc(value: datetime) -> datetime:
    """Reject naive datetimes and normalise aware ones to UTC."""
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("datetime must be timezone-aware (UTC)")
    return value.astimezone(UTC)


type AwareUtc = Annotated[datetime, AfterValidator(ensure_utc)]
"""A timezone-aware UTC ``datetime``."""

type JsonPrimitive = str | int | float | bool | None

type JsonValue = JsonPrimitive | list[JsonValue] | dict[str, JsonValue]
"""A JSON-serialisable value: claim data, verb arguments, rendered blocks."""


class Origin(StrEnum):
    """Where an entry came from (spec §4). Derived by the Core, never claimed by a model."""

    USER = "user"
    APP = "app"
    EXTRACTED = "extracted"
    INFERRED = "inferred"


class Tier(StrEnum):
    """Long-term (profile) or short-term (situation, carries an ``until``) (spec §2)."""

    PROFILE = "profile"
    SITUATION = "situation"


class LinkKind(StrEnum):
    """The typed relations between entries (spec §4)."""

    EVIDENCE_FOR = "evidence_for"
    DERIVED_FROM = "derived_from"
    ABOUT = "about"
    CONTRADICTS = "contradicts"
    PART_OF = "part_of"


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True)


class Link(_Frozen):
    """A typed link to another entry."""

    kind: LinkKind
    to: str


class EventSource(_Frozen):
    """The app and type of an event that shaped an entry (flow policy, ADR-0033 decision 2).

    The Core records it, never a model; labels are resolved from it at check time. Both ``None``
    is an unknown source (a record that predates the field), which counts as every sensitive label.
    """

    app: str | None = None
    type: str | None = None
    owner_label: Sensitivity | None = None
    """An exact-import owner pin, authenticated by the Core, never supplied by an extractor."""

    @model_serializer(mode="wrap")
    def serialize_source(self, handler: SerializerFunctionWrapHandler) -> dict[str, str | None]:
        """Keep the old provenance shape when no owner pin exists (supports Pydantic 2.9)."""
        value: dict[str, str | None] = handler(self)
        if self.owner_label is None:
            value.pop("owner_label", None)
        return value


UNKNOWN_SOURCE = EventSource()
"""An event source PPMA does not know: every sensitive label, no app."""


class Evidence(_Frozen):
    """A replica: one observation from one ledger event. Never rendered on a surface."""

    event_id: str
    at: AwareUtc
    summary: str


class Lifecycle(_Frozen):
    """Active or retired; a retired entry stays in history with its reason and successor."""

    state: Literal["active", "retired"] = "active"
    replaced_by: str | None = None
    reason: str | None = None


class Times(_Frozen):
    """When the entry was first seen, last seen (evidence), last changed and last stated."""

    first_seen: AwareUtc
    last_seen: AwareUtc
    last_changed: AwareUtc
    stated: AwareUtc | None = None
    """When its claim was made or last changed to something else (#1143): a link, an ``until``
    or evidence moves ``last_changed``, never this. ``None`` on a record stored before it."""

    @model_serializer(mode="wrap")
    def serialize_times(self, handler: SerializerFunctionWrapHandler) -> dict[str, JsonValue]:
        """No ``stated`` key on a record stored before it: records keep their old shape."""
        value: dict[str, JsonValue] = handler(self)
        if self.stated is None:
            value.pop("stated", None)
        return value

    @property
    def stated_at(self) -> datetime:
        """When the claim was last stated; ``first_seen`` for a record stored before."""
        return self.stated if self.stated is not None else self.first_seen


class Claim(_Frozen):
    """One readable line plus the structured data that matters, per the category."""

    text: str
    data: dict[str, JsonValue] = Field(default_factory=dict)


class Unplaced(_Frozen):
    """The event behind an entry responds to something PPMA has no record of (spec §6.3, #262).

    Intake's judgment, committed on the entry so the Commander reads it: ``presupposes`` names
    the earlier action the event takes for granted (an invitation, an ask, a booking), ``app``
    the app the event arrived in, where the user is told. Set only by the Core on an entry the
    event created; an entry that supersedes it (the user accounted for it) starts placed.
    """

    presupposes: str
    app: str | None = None


HOLDERS = ("user", "ppma", "other", "none", "unknown")
"""The holder values the Core knows; any other value reads as ``unknown`` (ADR-0024)."""

type HandoverKind = Literal["offered", "request", "answer"]
type ClaimState = Literal["pending", "won", "lost"]


class Hold(_Frozen):
    """The holder record of one piece of an app's work (ADR-0039 point 2)."""

    work: str
    holder: str
    """``user``, ``ppma``, ``other``, ``none`` or ``unknown``, as the Core attributes it."""
    strength: Literal["hard", "soft"] = "hard"
    who: str | None = None
    offered: bool = False
    until: AwareUtc | None = None
    event_id: str
    """The report (or the Core's own trigger) that set the current state."""
    held_since: AwareUtc
    handover: str | None = None
    """What handed the work to PPMA: the ``user.request``, the answer or the ``offered`` report."""
    handover_kind: HandoverKind | None = None
    handover_at: AwareUtc | None = None
    claim: str | None = None
    """PPMA's claim in force: the claim command's id, or ``internal:<decision>``. With a ``None``
    ``claim_state`` it is the attempt that may still be in force (its outcome never came back)."""
    claim_state: ClaimState | None = None
    claim_handover: str | None = None
    """Handover at claim issue; empty means none, None means a legacy/settled claim."""
    claim_failure: str | None = None
    """The last unsuccessful claim's reported cause; not evidence of a competing holder."""
    claimed_as: tuple[str, str | None, str] | None = None
    """The ``(holder, who, strength)`` the app reported for PPMA's claim: its refresh is PPMA's."""
    claims: tuple[str, ...] = ()
    """Claim commands PPMA issued that may still be in force, oldest first: the app settles a race
    by the earliest claim, so a report caused by any of them is PPMA's (ADR-0039 point 6)."""
    claimed_at: AwareUtc | None = None
    """When the claim in force was issued: a claim the app never confirmed is not tried again
    before rule 15's ``CLAIM_RETRY``, so a failing app is never hammered."""
    released: tuple[str, ...] = ()
    """Claim ids PPMA released: a report they caused no longer reads as ``ppma``."""
    asked: str | None = None
    """Rule 15's open ``ui.ask`` on this work (a soft hold of the user's)."""
    asked_for: AwareUtc | None = None
    """The ``held_since`` of the soft hold rule 15 asked about: never asked twice."""

    @property
    def triple(self) -> tuple[str, str | None, str]:
        return (self.holder, self.who, self.strength)

    def effective(self, now: datetime) -> str:
        """The holder as rule 15 reads it: a lapsed soft hold, or an unknown value, is unknown."""
        if self.holder not in HOLDERS:
            return "unknown"
        if self.strength == "soft" and self.until is not None and self.until <= now:
            return "unknown"
        return self.holder

    @property
    def handed_over_to_ppma(self) -> bool:
        return self.handover is not None


type HandleBy = Literal["own", "identity", "model", "rule-20", "legacy"]
"""How a handle joined its entry (ADR-0046 point 1); ``legacy`` is derived from an entry stored
before handles (point 7) and never stored."""


class Handle(_Frozen):
    """One app's address of the item an entry is about (ADR-0046): set only by the Core."""

    app: str
    item_id: str
    container: str | None = None
    """The calendar, list or repository the item lives in, as the app names it."""
    kind: str | None = None
    """``calendar`` or ``list`` when the app's report names the container."""
    changeable: bool | None = None
    """Whether PPMA may change the item through this app; ``None`` when no report said."""
    event_id: str
    """The report that last stated this handle."""
    seen_at: AwareUtc
    by: HandleBy = "own"


class Entry(_Frozen):
    """One thing PPMA holds: identity, current claim, origin, confidence, tier, links, evidence."""

    entry_id: str
    category: str
    claim: Claim
    origin: Origin
    source_app: str | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    tier: Tier
    tier_reason: str | None = None
    until: AwareUtc | None = None
    until_default: bool = False
    """The ``until`` is the Core's own attention default, not an end anyone stated (rule 4): rule
    16 never reads it as a deadline, so a Core-set week never makes a commitment look like it ends
    before the plan does. Set only by the Core, never a verb; ``set_until`` clears it."""
    links: tuple[Link, ...] = ()
    lifecycle: Lifecycle = Lifecycle()
    times: Times
    evidence: tuple[Evidence, ...] = ()
    evidence_count: int = Field(default=0, ge=0)
    """Total replicas, including those stored out of line; ``evidence`` holds pending replicas."""
    unplaced: Unplaced | None = None
    shaped_by: tuple[EventSource, ...] | None = None
    """The events that created, changed or evidenced the entry (ADR-0033); ``None`` on an entry
    stored before the field existed (unknown). Kept inside the Core, like the evidence."""
    hold: Hold | None = None
    """Who holds this piece of an app's work (ADR-0039): set only by the Core, never a verb."""
    handles: tuple[Handle, ...] = ()
    """Each reporting app's address of the item (ADR-0046): set only by the Core, never a verb."""

    @model_serializer(mode="wrap")
    def serialize_entry(self, handler: SerializerFunctionWrapHandler) -> dict[str, JsonValue]:
        """No ``hold``, ``handles`` or ``until_default`` key on an entry that carries none: records
        keep their old shape."""
        value: dict[str, JsonValue] = handler(self)
        if self.hold is None:
            value.pop("hold", None)
        if not self.handles:
            value.pop("handles", None)
        if not self.until_default:
            value.pop("until_default", None)
        return value

    @model_validator(mode="after")
    def legacy_evidence_count(self) -> Self:
        """Old inline entries and freshly constructed entries derive their count from replicas."""
        if "evidence_count" not in self.model_fields_set:
            object.__setattr__(self, "evidence_count", len(self.evidence))
        return self

    @property
    def is_unplaced(self) -> bool:
        """True while the entry is active and responds to something PPMA has no record of."""
        return self.active and self.unplaced is not None

    @property
    def active(self) -> bool:
        """True while the entry is on a surface (not retired)."""
        return self.lifecycle.state == "active"

    def has_link(self, kind: LinkKind, to: str) -> bool:
        """True when ``kind -> to`` is already recorded."""
        return any(link.kind is kind and link.to == to for link in self.links)


type Entries = dict[str, Entry]
"""A working copy of a space's entries by id; the primitives mutate it in place."""
