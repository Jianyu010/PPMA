"""The shadow pair's contract: what is kept from one API reply, and who may keep it (#773 §18).

A shadow run asks the local engine the question the API just answered, so a later comparison has
two answers to one frozen request. The pair is therefore a *record of one request*, not a new
question: the request is the same immutable value both engines saw, labels and shape included
(H01), and the record carries the probability the request was drawn at, because a score computed
from samples is only an estimate of traffic if it is divided by the chance each request had of
being drawn (H03, H09).

Nothing here decides anything. The rates, the switch and the opportunity belong to the sampler;
the running of the second leg belongs to the store and the router that calls it. This module only
fixes the values those pieces have to agree on, so the store can be tested without a socket and a
comparison can be written without re-reading the router.

One of those values is the verdict. §18.2 orders the comparison itself — a structured answer is
judged mechanically first (the same schema, the same key decisions, the Core's own tolerances),
and only free text needs a registered evaluation task to say which of two answers is better. So
the vocabulary below is deliberately poorer than a score: ``equivalent``, ``differs`` and
``uncomparable`` can all be said from the two answers alone, while "the local one is worse" cannot
— the doc forbids reading a mismatch as the API winning (§18.2, §18.3), and a verdict that needs a
rubric is reported as missing rather than guessed.

One of those agreements is promotion (§13 point 7). A shadow is normally something the owner never
sees, but when the API is the preferred target and it fails, the local run already in flight — or
already finished — for the same request is the one qualified backup the reply is allowed to take:
it is not a second local send, it is the run that was already happening. The record therefore has
to be findable by the request it answers and repay its spend to whoever used it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Protocol

from ppma.hyper_agent.ports.ask import Agent, AskRequest
from ppma.hyper_agent.ports.types import ModelProvenance, Usage

UNSTATED_MODEL = "unstated"
"""What an identity says instead of a model name when the build does not know one.

A word rather than an empty string, because it appears in a count beside real model names and
"unstated" reads as a missing fact while ``""`` reads as a model with no name.
"""


@dataclass(frozen=True, slots=True)
class EngineIdentity:
    """Which engine produced one side of a pair, so a sample can be attributed (#773 H10, E04).

    A number computed from pairs is a statement about *a model*, not about models in general: when
    the owner swaps ``llama3.2:3b`` for ``qwen3:4b`` the old pairs are evidence about an engine that
    is no longer installed. §20 E04 says the old profile lapses and does not inherit another
    model's score, and that rule can only be applied by something able to tell the two apart,
    which is what this value is for.

    ``provider`` is the runtime the answer came from — ``ollama`` for a local binding, the adapter
    id (``openai``, ``claude-code``, …) for the API side. ``model`` is the model name when the build
    knows one, and ``None`` when it does not, which is stated rather than guessed: an attached
    runtime the owner started themselves may answer without ever telling PPMA its model name.
    ``digest`` is the pinned manifest digest of a managed install (§8.4), and ``None`` for a model
    whose bytes PPMA did not choose — a tag can be re-pointed and this build refuses to invent the
    hash it would need to tell two builds of the same tag apart.

    Nothing here ranks the engines. Two identities are the same engine or they are not; the
    comparison is a string, which is the only thing this build is entitled to say about them.
    """

    provider: str
    model: str | None = None
    digest: str | None = None

    @property
    def key(self) -> str:
        """A short stable spelling, so counts can be grouped by engine without the values.

        Deliberately not the tuple: a card or a report shows this beside a number, and a reader
        comparing "ollama/llama3.2:3b" with "ollama/qwen3:4b" learns which sample is which without
        being handed an internal repr. The digest is truncated to twelve characters for the same
        reason the install record shows short hashes: enough to tell two builds apart, not a claim
        that the reader should compare 64 characters by eye.
        """
        model = self.model or UNSTATED_MODEL
        if self.digest:
            return f"{self.provider}/{model}@{self.digest[:12]}"
        return f"{self.provider}/{model}"


@dataclass(frozen=True, slots=True)
class ShadowPair:
    """One request the API answered, frozen so the local engine can be asked the same thing.

    ``request`` is the exact value the foreground sent — a frozen dataclass, so "the same input,
    shape and labels" is identity rather than a claim anyone has to re-check (H01). The answer the
    API published is kept in the field its shape names: ``api_text`` for free text, ``api_json``
    for a schema-validated object, ``api_options`` for the probability per option a System-1 ask
    returns. Exactly one of them is set for a pair drawn from a real reply, so both sides of the
    comparison are the answers the two engines actually gave rather than a re-parse of them.

    ``api_*`` is the owner's own words and the model's answer, so it is held under the same rules as
    everything else here: memory only, bounded, and forgotten after a day (H08). A shape this build
    cannot compare is still kept — a pair is a record of what was asked, and coverage is counted
    whether or not a verdict follows.

    ``probability`` is the rate in force when the draw happened and ``window`` names the rate it
    came from, put on the pair rather than read back later, so a report weights warmup and steady
    samples apart and never describes only the requests that happened to be sampled.

    ``policy_version`` is the routing policy the pair was drawn under. Together with the frozen
    request it is what makes one pair substitutable for another ask: §13 point 7 only lets a
    running or finished shadow stand in as the API's one backup when it is the *same* version,
    input and labels, and a policy change is exactly the case where it is not.

    The pair's space is the one its frozen ``request`` names (§20 A06). A turn happens in one of the
    owner's spaces and its pair is that space's private sample, so §18.3's "different users/spaces
    are by default not mixed" is a rule about which pairs may be matched, promoted or counted
    together. Reading it from the request rather than copying it onto the pair is what keeps the two
    from ever disagreeing, and a pair drawn before the space existed is a pair with none.

    ``local_engine`` and ``api_engine`` say which two models produced the answers, so a sample can
    be attributed to an engine rather than to "the local model" in general (H10, §20 E04). Both are
    optional because a pair is still worth keeping when one side's name is unknown, and a missing
    identity is recorded as unknown rather than filled in from whatever is bound now — the pair is
    about the engine that answered it, which may not be the one installed today.

    ``contract`` is the digest of how this build asked (``contract.contract_key``): the framing
    version, the task, the instructions and the answer shape, and never the owner's words.
    ``local_engine`` covers the model and its quantization; this covers the prompt and the schema,
    so §20 E04's "a changed template or schema retires the old profile" has something to read. A
    pair whose contract is not the one this build would draw today is its own row in the profile,
    and ``None`` is "the build that drew it recorded none" — stated rather than assumed current.
    """

    request_id: str
    task: str
    probability: float
    window: str
    created_at: datetime
    request: AskRequest
    api_text: str | None = None
    policy_version: str = ""
    api_json: Any | None = None
    api_options: Mapping[str, float] | None = None
    local_engine: EngineIdentity | None = None
    api_engine: EngineIdentity | None = None
    contract: str | None = None

    runtime_version: str | None = None
    """The build of the runtime that served the local leg, when PPMA's record knew one (§20 E04).

    ``local_engine`` names the model and its quantized bytes; this names the daemon around them.
    Upgrading the runtime in place changes how the same weights answer, so a score earned under one
    build may not be inherited by another — and §18.3 line 513 refuses to publish a version it does
    not know, which is why ``None`` is a value here rather than a default filled in at report time.
    Read from the binding's own record at draw time (``LocalEngineView.runtime_version``), never
    from whatever is installed when the report is written.
    """


EQUIVALENT = "equivalent"
"""Both engines published the same answer in the shape the request asked for (§18.2 first row).

A mechanical judgement only: the same object under the Core's tolerances, or the same option at the
top of both probability maps. It says nothing about a *better* answer, which needs a rubric.
"""

DIFFERS = "differs"
"""The two answers are not the same, and this build may not say which one is right (§18.2).

The doc's warning is explicit: a mismatch must not default to the API winning. So a difference is
recorded as a difference — a disagreement between the two targets — and whether it is a local
failure or the API's is left to the rubric that does not exist yet (§18.2, §18.3).
"""

UNCOMPARABLE = "uncomparable"
"""Nothing mechanical can judge this pair, and ``Verdict.reason`` names the part that is missing.

This is the honest answer for free text (§18.4: a real evaluation task, not a non-empty check) and
for a pair whose two sides answered in different shapes. It is a verdict, not a failure: the run
answered, and counting it as broken would make the failure rate say the model is worse than it is.
"""

REASON_NEEDS_RUBRIC = "needs_rubric"
"""The pair is free text: two answers are comparable only through a registered evaluation task."""

REASON_DIFFERENT_SHAPE = "different_shape"
"""The two sides are not in the same shape, so there is nothing to compare field by field."""

REASON_NO_REFERENCE = "no_reference"
"""The pair has no API-side value for its shape, so there is no reference to compare against."""

REASON_AMBIGUOUS_CHOICE = "ambiguous_choice"
"""The probability map has no single top option, so "which option was chosen" is not a fact."""

REASON_TOO_DEEP = "too_deep"
"""The object is nested deeper than this build walks, so equality cannot be established."""


@dataclass(frozen=True, slots=True)
class Verdict:
    """How one settled pair compares, and the reason when it cannot be judged (§18.2, §18.3).

    ``name`` is one of ``EQUIVALENT``, ``DIFFERS`` or ``UNCOMPARABLE``; ``reason`` is empty for the
    two verdicts that speak for themselves and a short stable word otherwise, so a report can say
    *why* the judged count is below the reference count instead of only that it is (§18.5).
    """

    name: str
    reason: str = ""


@dataclass(frozen=True, slots=True)
class ShadowRecord:
    """A pair and, once the local engine has been asked, what it said.

    ``local_text`` and ``failure`` are exclusive: a run either produced an answer or named why it
    did not, and a failure is kept as a failure rather than as an empty answer, so a comparison
    cannot read "the model broke" as "the model said nothing" (H05). ``finished_at`` is ``None``
    while the run is still going, which is how a caller tells a pending pair from a settled one.

    ``local_usage`` is what the run reported it spent, and it is deliberately not part of the pair:
    it is a number about the machine, not about the owner's words, so forgetting a pair (a switch
    turned off, a full store, a day gone by) need not forget what the comparison already cost
    (§20 B07, B08). ``None`` means the run reported nothing — a failure, or an engine that does not
    count — and never that it was free.

    ``local_provenance`` is the local engine's own record of who answered and when, kept so a
    promoted shadow can name the engine that actually produced the words rather than the API the
    reply started with (§13 point 7, line 452: the winner's provenance names the real answerer).

    ``verdict`` is what the comparison said about the pair, and it is ``None`` until something has
    compared it — a pending run, or a run that failed, has no opinion about answers it does not
    have. An answered run always carries one, including ``UNCOMPARABLE``: "nobody can judge this
    yet" is a finding about the build, and keeping it silent would let an unjudged corpus read as
    a judged one (§18.5).
    """

    pair: ShadowPair
    local_text: str | None = None
    failure: str | None = None
    finished_at: datetime | None = None
    local_usage: Usage | None = None
    local_provenance: ModelProvenance | None = None
    verdict: Verdict | None = None

    @property
    def settled(self) -> bool:
        """Whether the local leg has been asked and has answered (or failed) already."""
        return self.finished_at is not None

    @property
    def answered(self) -> bool:
        """Whether the local leg produced an answer of *any* shape, rather than a failure.

        Separate from ``local_text is not None`` because a JSON or options answer is an answer:
        reading it as a failure would charge a model that answered correctly to the broken-run
        count, which is the one number a reader uses to decide the local target is unusable.
        """
        return self.finished_at is not None and self.failure is None

    def with_answer(
        self,
        text: str | None,
        at: datetime,
        *,
        usage: Usage | None = None,
        provenance: ModelProvenance,
    ) -> ShadowRecord:
        """The record of a local answer, keeping the pair it answered and what the run spent.

        ``provenance`` is required because an answer that can be promoted into a reply must be
        able to say who answered it; a record without one could only be reported as a comparison
        sample, and the store never keeps an answer it cannot attribute. ``text`` is ``None`` for an
        answer in a structured shape, which ``with_structured_answer`` is the readable way to say.
        """
        return replace(
            self,
            local_text=text,
            failure=None,
            finished_at=at,
            local_usage=usage,
            local_provenance=provenance,
        )

    def with_structured_answer(
        self, at: datetime, *, usage: Usage | None = None, provenance: ModelProvenance
    ) -> ShadowRecord:
        """The record of a JSON or options answer: an answer, with no text to stand for it.

        Such a record is never promoted by this build — the reply path rebuilds a text answer, and
        handing it an empty string would be a wrong answer rather than an early one — but it is
        still an answered sample, and it still names the engine that answered it.
        """
        return self.with_answer(None, at, usage=usage, provenance=provenance)

    def with_verdict(self, verdict: Verdict) -> ShadowRecord:
        """Attach what the comparison said, without changing what the run answered."""
        return replace(self, verdict=verdict)

    def with_failure(
        self, reason: str, at: datetime, *, usage: Usage | None = None
    ) -> ShadowRecord:
        """The record of a local failure, kept apart from an answer that was merely empty.

        ``usage`` is passed when the run spent something before it failed — a truncated or
        unusable answer still cost the machine its tokens (§20 B07), and a failure that counted
        nothing must stay countable as "nothing was reported" rather than being priced at zero.
        """
        return replace(self, local_text=None, failure=reason, finished_at=at, local_usage=usage)


class ShadowSink(Protocol):
    """Where a drawn pair goes, and how the router hands it over without waiting for it.

    ``offer`` schedules the local leg and returns at once with what became of the pair, so an
    interactive reply never waits on a shadow run (H02). The outcome is a short word rather than
    an exception: a full store or a busy engine is a normal reason to skip one sample, not a
    failure of the reply the owner is waiting for.
    """

    async def offer(self, pair: ShadowPair, agent: Agent) -> str:
        """Hand one drawn pair to the store and answer with the outcome of the offer."""
        ...

    def collected(self) -> int:
        """How many pairs this build holds, which selects the sampler's warmup or steady rate."""
        ...

    def note_skip(self, reason: str) -> None:
        """Count one request that got no shadow run, and why (H03).

        A drop with no denominator is indistinguishable from a bug: without this, "no pairs
        answered" cannot be told apart from "no pairs were ever drawn", and a coverage claim would
        be unfalsifiable (H05). ``reason`` is a short stable word, never a request's content.
        """
        ...

    def shadow_for(self, request: AskRequest, *, policy_version: str) -> ShadowRecord | None:
        """The pair already kept for this exact request under this policy, if there is one.

        This is the lookup §13 point 7 turns on: when the API is tried first and fails, a local
        shadow for the same version, input and labels is already a qualified target, so it may be
        promoted instead of sending the question to the local engine a second time. "The same
        input and labels" is the request's own identity — its clock is not part of it, since a
        retry carries a new deadline for the same question — and "the same version" is the policy
        the pair was drawn under, because a policy change is what makes an old pair a different
        ask. ``None`` means this request was never shadowed, which is not an error: the router
        then falls back to asking the local engine like any other switch.
        """
        ...

    async def settle(self, record: ShadowRecord, *, timeout: float) -> ShadowRecord | None:
        """Wait up to ``timeout`` for a pending run to settle, and answer with it if it did.

        Promotion is the one place a reply may wait on a shadow, and it only does so after the
        API has already failed: the run is using time the reply would otherwise spend asking the
        local engine itself, so waiting for it costs nothing extra (§13 point 7: "use the
        remaining time"). A ``None`` answer means the run did not settle in time; it keeps
        running, its spend is still counted, and the caller must not start a second local send.
        """
        ...

    def promote(self, record: ShadowRecord) -> Usage:
        """Hand a settled record over to the reply that is using it, and count the spend once.

        The tokens were spent once and must be charged once (line 452): the reply reports what
        ``promote`` returns, and the store keeps the amount apart from the pairs nothing used, so
        a report can show the learning spend and the promoted spend separately instead of adding
        them up twice. A record the run answered for free — or one already promoted — returns an
        empty usage rather than a made-up number, and a promoted answer stops being an independent
        comparison sample: it is the reply now.
        """
        ...
