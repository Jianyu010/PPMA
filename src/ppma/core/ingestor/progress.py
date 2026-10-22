"""Durable per-event ingestion progress: what one event's handling still owes (#405).

One record per event at ``ingest/<event_id>`` holds the three things a restart must not confuse:
the gate's verdict, kept so a continuation resumes instead of asking the gate a second time; the
early-wake branch's status; and the full-ingestion branch's status. It is committed in the same
transaction as the decision that produced it — a separate commit could leave a decision on record
for an event whose progress was lost, or the other way round — so the two can never disagree.
That is what lets ``core.facade.recovery`` tell "an early answer is out, the rest is still owed"
from "this event is done" (design §2).

The record lives under ``ingest/``, which is deliberately inert: ``SURFACE_TRIGGER_PREFIXES``
never matches it (no extra Commander wake) and ``records.view_of`` never matches it (no extra
``ppma.memory_updated`` announcement). Writing one per handled event therefore adds state and
nothing else.

Nothing here asks a model or reads the surface: these are the Core's own bookkeeping, and
``reapply``-safe because the facade builds the delta once and re-adds it on every rebuild.
"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from ppma.core.decisions import Delta
from ppma.core.surface.entry import AwareUtc

INGEST_PREFIX = "ingest/"
"""Prefix of a space's per-event progress records."""

FAST_WAKE = "fast_event"
"""The wake kind of an early Commander wake: the gate said the user is waiting on this event
(design §1). The Commander's ``wakes.KINDS`` reads it as an unknown kind and keeps it as text."""

PENDING = "pending"
COMMITTED = "committed"
FAILED = "failed"


def progress_key(event_id: str) -> str:
    """``ingest/<event_id>``: one event's durable progress."""
    return f"{INGEST_PREFIX}{event_id}"


class GateCheckpoint(BaseModel):
    """The gate's verdict, kept so a continuation resumes past the gate rather than asking again.

    Category *names*, not the registry's objects: the continuation resolves them against the
    plug-ins registered by then, and notes any that are gone (a plug-in may be unregistered while
    PPMA is down).
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    verdict: Literal["digest", "noise"]
    categories: tuple[str, ...] = ()
    unknown: tuple[str, ...] = ()
    reason: str = ""
    patterns: tuple[str, ...] = ()
    """The event's intake-filter patterns (``core.filters.patterns_of``), counted once against
    this verdict in the commit that records it (ADR-0042). Empty for an event never filtered."""
    labels: tuple[str, ...] | None = None
    """The labels of the ask that wrote ``reason`` (#447 review F4): the summary is model text,
    so a continuation that carries it must be stamped as the gate's ask was. ``None`` for a
    checkpoint recorded before this field: the summary then counts as every sensitive label."""


class EarlyWake(BaseModel):
    """The early-wake branch: the decision that woke the Commander before ingestion finished.

    ``status`` is written by exactly one thing, the continuation, and it records what the
    continuation found: ``taken`` when the space no longer holds the wake record (a wake consumed
    it — and that wake may have decided or failed, its decision is on record either way), ``due``
    when it is still there. No wake restamps this record: the wake does not reach into the
    Ingestor's bookkeeping. So while ingestion is owed, the live answer to "has the early wake run
    yet?" is the presence of the wake record, and ``status`` is what the last continuation saw.
    Neither is a claim that the Commander decided anything useful.
    """

    model_config = ConfigDict(frozen=True, extra="ignore")

    decision_id: str
    status: Literal["due", "taken"] = "due"

    def taken(self) -> "EarlyWake":
        """This early wake as the one a wake has since consumed."""
        return self.model_copy(update={"status": "taken"})


class Ingestion(BaseModel):
    """The full-ingestion branch: whether extract and jurisdiction have committed."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    status: Literal["pending", "committed", "failed"]
    reason: str = ""


class IngestProgress(BaseModel):
    """What one event's handling has done and still owes (#405 §2)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    event_id: str
    at: AwareUtc
    gate: GateCheckpoint | None = None
    """The gate's verdict. ``None`` for the paths the gate never saw (rule 1 events)."""
    early: EarlyWake | None = None
    """Set only by a fast branch: ingestion is owed and a wake is already out."""
    ingestion: Ingestion | None = None
    hooks_version: int | None = None
    """Committed entry version whose announcement/size hooks are still owed."""

    def owed(self) -> bool:
        """Whether the full ingestion is still unfinished.

        A record that says nothing about ingestion is read as owed: the conservative answer is to
        resume an event rather than to drop it (rule 1). What recovery *queues* for is narrower
        (:func:`resumable`): a continuation has to have a gate verdict to resume from.
        """
        return self.ingestion is None or self.ingestion.status == PENDING


def parse(value: object) -> IngestProgress | None:
    """The progress a stored record holds, or ``None`` when it does not parse (tolerant reader)."""
    if not isinstance(value, dict):
        return None
    try:
        return IngestProgress.model_validate(value)
    except ValidationError:
        return None


def resumable(progress: IngestProgress | None) -> bool:
    """Whether this record is one a continuation can finish, and so one recovery owes (#405 §2).

    Both halves are needed: the ingestion must be unfinished (``owed``), *and* the run must have
    stopped at a digest gate — the only way a fast branch leaves work behind. A record saying
    otherwise was not written by that branch (an older version's, or one whose shape drifted), and
    calling it owed would pin its event out of ``unhandled``'s re-route path forever, since the
    continuation it queued could only ever answer NOOP. Not owing it instead lets the ordinary
    recovery route the event again.
    """
    return (
        progress is not None
        and (progress.owed() or progress.hooks_version is not None)
        and progress.gate is not None
        and progress.gate.verdict == "digest"
    )


def delta(progress: IngestProgress) -> Delta:
    """The state delta of one progress record."""
    return Delta(key=progress_key(progress.event_id), value=progress.model_dump(mode="json"))
