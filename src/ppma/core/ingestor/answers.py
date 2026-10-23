"""The answer shapes of the Ingestor's asks (prompts doc §1-§4, §7).

Pydantic models because they are parsed from a model's answer: ``Asks.json`` validates the
answer against each model's JSON Schema and raises ``AnswerShapeError`` when it does not fit.
Unknown fields are ignored (tolerant reader); a model cannot smuggle an origin, a source app or
an entry id through them, because the Core derives those itself (spec §14 rules 4-5).
"""

import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from ppma.core.surface.verb_types import ExtractRecord, VerbApplication

_NAMES_NOTHING = re.compile(
    r"\s*(nothing|none|n/?a|null|nil|not applicable|no)(\W.*)?", re.IGNORECASE | re.DOTALL
)
"""A model's "no" written into ``unplaced`` ("nothing — the user opened the PR himself",
"none"): it names no presupposition (#1278)."""


def presupposes(text: str) -> bool:
    """Whether an ``unplaced`` item names something: neither blank nor a "nothing" (#1278)."""
    return bool(text.strip()) and _NAMES_NOTHING.fullmatch(text) is None


class _Answer(BaseModel):
    model_config = ConfigDict(frozen=True, extra="ignore")


class GateAnswer(_Answer):
    """``ingest.gate``: noise or worth digesting, and the categories touched (§1).

    ``fast`` is the gate's say on whether the user is waiting on this event right now (#405): the
    facade wakes the Commander on it before extract and jurisdiction run, and only when the
    ``fast_events`` setting is on. A model that never sets it changes nothing.
    """

    verdict: Literal["digest", "noise"]
    categories: list[str] = Field(default_factory=list)
    reason: str = ""
    fast: bool = False


class ExtractAnswer(_Answer):
    """``ingest.extract``: the records of the offered categories, plus other categories seen (§2).

    ``asserted`` on a record is the model's say on whether it is the source app's own record;
    the Core still grants ``origin: app`` only to a record of that app's own event (plan §12
    deviation 1).
    """

    records: list[ExtractRecord] = Field(default_factory=list)
    other_categories: list[str] = Field(default_factory=list)


class JurisdictionAnswer(_Answer):
    """``ingest.jurisdiction``, ``ingest.batch_jurisdiction``, ``ingest.trim``: verb applications
    and the deviations noticed (§3, §4, §7)."""

    apply: list[VerbApplication] = Field(default_factory=list)
    deviations: list[str] = Field(default_factory=list)
    unplaced: list[str] = Field(default_factory=list)
    """``ingest.jurisdiction`` only: what earlier action of PPMA's the event responds to that
    PPMA has no record of (spec §6.3, #262); empty when it responds to nothing or to known work.
    An item that is blank or says "nothing" is dropped (#1278)."""

    @field_validator("unplaced")
    @classmethod
    def _named(cls, value: list[str]) -> list[str]:
        return [item for item in value if presupposes(item)]


class IntakeAnswer(_Answer):
    """``ingest.intake``: a user event's records and what they do to memory, in one answer (#858).

    A verb's ``record`` indexes ``records``.
    """

    records: list[ExtractRecord] = Field(default_factory=list)
    other_categories: list[str] = Field(default_factory=list)
    apply: list[VerbApplication] = Field(default_factory=list)
    deviations: list[str] = Field(default_factory=list)


class BatchRecord(ExtractRecord):
    """A record of batch extract: it names the event it came from (§4)."""

    event_id: str  # required here, optional on ExtractRecord


class BatchExtractAnswer(_Answer):
    """``ingest.batch_extract``: the records of every event in the chunk, each with its
    ``event_id`` (§4)."""

    records: list[BatchRecord] = Field(default_factory=list)


class BurstUnplaced(BaseModel):
    """One ``unplaced`` item of ``ingest.burst_jurisdiction``: what the event it names takes
    for granted that PPMA has no record of (#859)."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    event_id: str
    what: str


class BurstJurisdictionAnswer(_Answer):
    """``ingest.burst_jurisdiction``: one jurisdiction over a burst of app events — the same
    applications and deviations as the single-event answer, with ``unplaced`` per event (#859,
    prompts doc §3a)."""

    apply: list[VerbApplication] = Field(default_factory=list)
    deviations: list[str] = Field(default_factory=list)
    unplaced: list[BurstUnplaced] = Field(default_factory=list)

    @field_validator("unplaced")
    @classmethod
    def _named(cls, value: list[BurstUnplaced]) -> list[BurstUnplaced]:
        """An item that is blank or says "nothing" names no presupposition (#1278)."""
        return [item for item in value if presupposes(item.what)]
