"""A Worker's record and the messages of its transcript (ADR-0041 points 1, 2, 4 and 8).

Frozen Pydantic models, because they are state values: ``model_dump(mode="json")`` and
``model_validate`` round-trip them. Labels and sources are stored on every message so rule 13
can check the whole transcript per ask, against the engine the mission runs on then.
"""

from datetime import datetime
from enum import StrEnum
from typing import Annotated, Any, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, model_validator

from ppma.core.surface.entry import AwareUtc, EventSource, ensure_utc
from ppma.core.surface.render import estimate_tokens
from ppma_contracts.flow import Sensitivity


def _sorted_labels(value: tuple[Sensitivity, ...]) -> tuple[Sensitivity, ...]:
    return tuple(sorted(set(value)))


type Labels = Annotated[tuple[Sensitivity, ...], AfterValidator(_sorted_labels)]
"""Sensitivity labels, sorted and without repeats, so equal sets store as equal bytes."""


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class WorkerStatus(StrEnum):
    """A live Worker's status; a retired or archived one has only its skeleton node."""

    IDLE = "idle"
    RUNNING = "running"
    PENDING = "pending"
    """Inputs wait behind a running mission."""


class MessageKind(StrEnum):
    """What a transcript message is (ADR-0041 point 2)."""

    BASE = "base"
    """The linked entries plus one hop, and the handoff note in force, at creation or compaction."""
    DELTA = "delta"
    """One committed, change-stating delta from the space's track."""
    INPUT = "input"
    """An input the Worker was given."""
    REPORT = "report"
    """A mission's report: what it says it did and found, at most about 200 words."""
    VERDICT = "verdict"
    """The Core's verdict on that mission's proposals."""
    NOTE = "note"
    """A handoff note the Core accepted: kept as ``handoff_note``, never in the transcript until
    a compaction folds it into the new base (point 6)."""


class TranscriptMessage(_Frozen):
    """One message of a transcript, stored verbatim: never edited, re-rendered or removed."""

    kind: MessageKind
    text: str
    sequence: int | None = Field(default=None, ge=0)
    """For a delta: its number on the space's track."""
    sources: tuple[EventSource, ...] = ()
    """The events whose content the message carries (copied-content provenance, #448)."""
    labels: Labels = ()

    @model_validator(mode="after")
    def _sequence_only_on_deltas(self) -> Self:
        """A delta carries its track number; no other message has one."""
        if (self.sequence is not None) != (self.kind is MessageKind.DELTA):
            raise ValueError("a delta message needs its sequence, and only a delta has one")
        return self


class Partition(_Frozen):
    """What a Worker never crosses (ADR-0041 point 4); fixed at creation or reset."""

    space: str
    labels: Labels = ()
    """The clearance and sensitivity labels the Worker's messages may carry."""
    engine: str
    """The identity of the engine the last mission ran on, in the roster's own opaque form
    (``<kind>[@<slot>][:<model>]``): the trust generation is kept apart, so a switch of engine is
    a ``model`` reset and only a re-pin of the same engine is ``trust`` (ADR-0041 Amendment 2)."""
    model: str | None = None
    tool_scope: tuple[str, ...] = ()
    trust_generation: int = Field(default=0, ge=0)


class OwedReason(StrEnum):
    """Why an operation fell due while a mission ran (ADR-0041 points 6-8)."""

    RETIRED = "retired"
    SIZE = "size"
    REVIVAL = "revival"
    MODEL = "model"
    TRUST = "trust"
    CLEARANCE = "clearance"
    PARTITION = "partition"
    DRIFT = "drift"

    @property
    def operation(self) -> str:
        """``retire``, ``reset`` or ``compact``: what the reason asks for."""
        if self is OwedReason.RETIRED:
            return "retire"
        if self in (OwedReason.SIZE, OwedReason.REVIVAL):
            return "compact"
        return "reset"


class Owed(_Frozen):
    """One retirement, reset or compaction owed until the running mission's review."""

    reason: OwedReason
    at: AwareUtc


class PendingInput(_Frozen):
    """An input that arrived while the Worker's mission ran: it waits for that mission's review.

    ``request`` is the dispatch the Commander decided, in the shape a dispatch record keeps
    (``records.dispatch_request_fields``), so the next mission can be started from it."""

    events: tuple[str, ...] = ()
    """The ledger events that woke the decision, in arrival order."""
    decision_id: str
    request: dict[str, Any]
    at: AwareUtc


class WorkerRecord(_Frozen):
    """A live Worker (ADR-0041 point 1)."""

    key: str
    partition: Partition
    transcript: tuple[TranscriptMessage, ...] = ()
    handoff_note: TranscriptMessage | None = None
    """The last note the Core accepted; it enters the transcript only at a compaction."""
    base_tokens: int = Field(default=0, ge=0)
    """The base's estimated size, the measure of the compaction threshold (point 6)."""
    watermark: int = Field(ge=0)
    """The last track delta this Worker considered, appended or withheld by rule 13."""
    status: WorkerStatus = WorkerStatus.IDLE
    running: str | None = None
    """The dispatch id of the mission running on this Worker, if any."""
    current: TranscriptMessage | None = None
    """The input the running mission was given; it joins the transcript with that mission's
    report and verdict, at its review (point 2), so the mission itself saw it last, after the
    transcript, as the newest input."""
    pending: tuple[PendingInput, ...] = ()
    """Inputs that arrived while a mission ran, in arrival order."""
    owed: tuple[Owed, ...] = ()
    created_at: AwareUtc
    last_input_at: AwareUtc
    missions: int = Field(default=0, ge=0)
    dispatches: tuple[str, ...] = ()
    """The dispatch ids of the missions this Worker ran, in order; its node links them (#917)."""
    rejected_in_row: int = Field(default=0, ge=0)
    """Missions on this Worker the Core rejected in a row; two is topic drift (point 7)."""

    @property
    def size(self) -> int:
        """The transcript's estimated size in tokens."""
        return sum(estimate_tokens(message.text) for message in self.transcript)

    @property
    def labels(self) -> tuple[Sensitivity, ...]:
        """Every label any message in the transcript carries, for rule 13 per ask."""
        found = {label for message in self.transcript for label in message.labels}
        return tuple(sorted(found))

    def appended(self, *messages: TranscriptMessage, at: datetime | None = None) -> "WorkerRecord":
        """This record with ``messages`` added at the end; nothing earlier changes."""
        update: dict[str, object] = {"transcript": self.transcript + messages}
        if at is not None:
            update["last_input_at"] = ensure_utc(at)  # model_copy runs no validator (#921 F3)
        return self.model_copy(update=update)
