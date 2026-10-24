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
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from ppma.hyper_agent.ports.ask import Agent, AskRequest
from ppma.hyper_agent.ports.types import Usage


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
    """

    request_id: str
    task: str
    probability: float
    window: str
    created_at: datetime
    request: AskRequest
    api_text: str | None = None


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
    """

    pair: ShadowPair
    local_text: str | None = None
    failure: str | None = None
    finished_at: datetime | None = None
    local_usage: Usage | None = None

    @property
    def settled(self) -> bool:
        """Whether the local leg has been asked and has answered (or failed) already."""
        return self.finished_at is not None

    def with_answer(self, text: str, at: datetime, *, usage: Usage | None = None) -> ShadowRecord:
        """The record of a local answer, keeping the pair it answered and what the run spent."""
        return replace(self, local_text=text, failure=None, finished_at=at, local_usage=usage)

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
