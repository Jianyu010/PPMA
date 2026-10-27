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

_NEGATIONS = ("not applicable", "nothing", "none", "null", "nil", "n a", "na", "no")
"""How a model says "no" in ``unplaced``, as normalised words (``N/A`` reads ``n a``)."""
_LEADS = (
    *(
        f"{subject} {verb} "
        for subject in ("there", "it", "that", "this")
        for verb in ("is", "are", "was", "were", "s")
    ),
    "i found ", "i see ", "found ",
)  # fmt: skip
"""Words a "no" may come after: "There's nothing unplaced", "I found nothing", "It was nothing".
The same leads ``_REASONED`` accepts (#1326 F3)."""
_UNKNOWN = tuple(
    f"{lead}{cannot} {verb}"
    for lead in ("", "i ")
    for cannot in ("cannot", "can not", "can t", "unable to")
    for verb in ("determine", "tell", "say")
)
"""How a model says it does not know, which names nothing: "cannot determine whether PPMA sent
it" (#1326 F7)."""
_FILLER = frozenset(
    {
        "a", "above", "all", "any", "applicable", "applies", "apply", "are", "at", "be", "change",
        "changed", "changes", "detected", "found", "here", "identified", "is", "issue", "issues",
        "item", "items", "missing", "needed", "new", "noted", "observed", "of", "pending",
        "presupposition", "presuppositions", "present", "problem", "problems", "record",
        "recorded", "records", "relevant", "report", "required", "s", "seen", "so", "that",
        "the", "to", "unplaced", "was", "were", "yet",
    }
)  # fmt: skip
"""Words that, after a "no", still say nothing: "None detected", "nothing was found"."""
_EXCEPT = frozenset({"beyond", "but", "except", "besides", "other", "else"})
"""Words after a "nothing" or "none" that point past it: "nothing beyond the recorded status"
(#1278) points at what is on record, "none other than Alex accepted PPMA's invitation" names
what PPMA did (#1313 F7, #1326 F4). What follows them is a finding when it names PPMA."""
_REASONED = re.compile(
    r"\s*(?:(?:(?:there|it|that|this)\s*(?:is|are|was|were|'s|\u2019s)|i\s+(?:found|see)|found)\s+)?"
    r"(?:not\s+applicable|nothing|none|null|nil|n/a|n\.a\.?|na|no)"
    r"\s*(?:[\u2014\u2013:;,(]|-\s)",
    re.IGNORECASE,
)
"""A "no" followed by its reason after a separator: "nothing — the user opened the PR
himself", "nil: nothing to place" (#1278, #1305 review F3). What follows is not read: no word
rule tells a reason from a finding such as "no, Alex never received PPMA's invitation", so a
finding written after "It's nothing —" against the prompt is dropped with it (#1326 F2)."""


def presupposes(text: str) -> bool:
    """Whether an ``unplaced`` item names something PPMA has no record of (#1278, #1282).

    It names nothing when it has no letter or digit; when a "no" (after an optional "There is",
    "I found", "It was") is followed by its reason after a separator; when the "no" is followed
    only by filler words, or by an except-word ("beyond", "but", "other than") and words that
    name no PPMA; or when it says it cannot tell. A "no" that goes on to name what PPMA did ("no
    invitation from PPMA was sent", "nothing PPMA sent reached Alex", "nothing other than Alex
    accepted PPMA's invitation") is a finding, kept.
    """
    if not any(char.isalnum() for char in text) or _REASONED.match(text):
        return False
    words = " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())
    if any(words == unknown or words.startswith(f"{unknown} ") for unknown in _UNKNOWN):
        return False
    for lead in _LEADS:
        if words.startswith(lead):
            words = words[len(lead) :]
            break
    for negation in _NEGATIONS:
        if words == negation or words.startswith(f"{negation} "):
            rest = words[len(negation) :].split()
            if rest and rest[0] in _EXCEPT:
                return "ppma" in rest
            return not all(word in _FILLER for word in rest)
    return True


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
