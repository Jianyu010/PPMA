"""The shadow pair's contract: what is kept from one API reply, and who may keep it (#773 §18).

A shadow run asks the local engine the question the API just answered, so a later comparison has
two answers to one frozen request. The pair is therefore a *record of one request*, not a new
question: the request is the same immutable value both engines saw, labels and shape included
(H01), and the record carries the probability the request was drawn at, because a score computed
from samples is only an estimate of traffic if it is divided by the chance each request had of
being drawn (H03, H09).

Nothing here decides anything. The rates, the switch and the opportunity belong to the sampler;
the running of the second leg belongs to the store and the router that calls it; the comparison
belongs to the quality slice, which does not exist yet. This module only fixes the values those
pieces have to agree on, so the store can be tested without a socket and a comparison can be
written without re-reading the router.

One of those agreements is promotion (§13 point 7). A shadow is normally something the owner never
sees, but when the API is the preferred target and it fails, the local run already in flight — or
already finished — for the same request is the one qualified backup the reply is allowed to take:
it is not a second local send, it is the run that was already happening. The record therefore has
to be findable by the request it answers and repay its spend to whoever used it.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from ppma.hyper_agent.ports.ask import Agent, AskRequest
from ppma.hyper_agent.ports.types import ModelProvenance, Usage


@dataclass(frozen=True, slots=True)
class ShadowPair:
    """One request the API answered, frozen so the local engine can be asked the same thing.

    ``request`` is the exact value the foreground sent — a frozen dataclass, so "the same input,
    shape and labels" is identity rather than a claim anyone has to re-check (H01). ``api_text``
    is the answer that was actually published; ``None`` records that the API leg answered in a
    shape this slice cannot compare (a JSON or options answer), which is a pair kept for coverage
    rather than for comparison.

    ``probability`` is the rate in force when the draw happened and ``window`` names the rate it
    came from, put on the pair rather than read back later, so a report weights warmup and steady
    samples apart and never describes only the requests that happened to be sampled.

    ``policy_version`` is the routing policy the pair was drawn under. Together with the frozen
    request it is what makes one pair substitutable for another ask: §13 point 7 only lets a
    running or finished shadow stand in as the API's one backup when it is the *same* version,
    input and labels, and a policy change is exactly the case where it is not.
    """

    request_id: str
    task: str
    probability: float
    window: str
    created_at: datetime
    request: AskRequest
    api_text: str | None = None
    policy_version: str = ""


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
    """

    pair: ShadowPair
    local_text: str | None = None
    failure: str | None = None
    finished_at: datetime | None = None
    local_usage: Usage | None = None
    local_provenance: ModelProvenance | None = None

    @property
    def settled(self) -> bool:
        """Whether the local leg has been asked and has answered (or failed) already."""
        return self.finished_at is not None

    def with_answer(
        self,
        text: str,
        at: datetime,
        *,
        usage: Usage | None = None,
        provenance: ModelProvenance,
    ) -> ShadowRecord:
        """The record of a local answer, keeping the pair it answered and what the run spent.

        ``provenance`` is required because an answer that can be promoted into a reply must be
        able to say who answered it; a record without one could only be reported as a comparison
        sample, and the store never keeps an answer it cannot attribute.
        """
        return replace(
            self,
            local_text=text,
            failure=None,
            finished_at=at,
            local_usage=usage,
            local_provenance=provenance,
        )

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
