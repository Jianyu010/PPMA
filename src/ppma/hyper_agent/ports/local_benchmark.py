"""What "it works on this machine" has to be measured to mean (#773 §8.4, D13, D14).

An install finishes on a synthetic test, not on the download's 100%: the model has to load, answer,
produce the shape this app asks for, obey an answer-length cap and take a long input. Those are four
different claims, and one latency number cannot stand for all of them, so a profile is a list of
checks with what each one actually did.

Three rules keep the profile honest:

* Every check is synthetic. No entry, event or question of the owner's is ever sent to a model that
  is being installed (D14), so a failed install cannot leak anything.
* A number without a judgement is a measurement, and a judgement without a measurement is a guess.
  Each check carries both: what came back, and whether that answers the question the check asks.
  ``unproven`` exists because a runtime that does not report a token count cannot be said to have
  obeyed a cap — "not assessed" is never the same as "passed".
* The benchmark decides whether an install is *technically* usable, not whether answers are good.
  Quality is measured later, against real requests (§8.2, §15). A fast wrong answer and a slow right
  one both read here as text that arrived, and nothing in this module may be quoted as accuracy.
"""

from __future__ import annotations

from enum import StrEnum

from pydantic import BaseModel, Field


class SyntheticCheck(StrEnum):
    """The four synthetic questions an install asks, each proving a different claim (§8.4, D13)."""

    TEXT = "text"
    """Can it answer at all? Asked twice, so a cold first answer and a warm one are both known."""
    JSON = "json"
    """Can it return a JSON object? The Core's questions are typed, so prose alone is not enough."""
    TRUNCATION = "truncation"
    """Does it stop at the answer-length cap, and does the runtime say the answer was cut?"""
    WINDOW = "window"
    """Does a long input still get an answer? Bounded: this is not the advertised window."""


class SyntheticAsk(BaseModel):
    """One synthetic request, fixed by the install flow: the owner never supplies any of it."""

    check: SyntheticCheck
    prompt: str = Field(min_length=1)
    max_tokens: int = Field(gt=0)
    """The answer-length cap the check wants enforced, in tokens."""
    json_object: bool = False
    """Ask the runtime for a JSON document rather than prose, when it can be asked at all."""


class Measurement(BaseModel):
    """What one synthetic call took, in PPMA's clock and in the runtime's own numbers.

    ``seconds`` is the wall time from handing over the whole input to having the whole answer, which
    is what the owner waits for. The token counts and ``load_seconds`` are the runtime's account and
    are ``None`` when it does not give them; a missing count is missing, never zero.
    """

    text: str = ""
    seconds: float = Field(ge=0.0)
    prompt_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    load_seconds: float | None = Field(default=None, ge=0.0)
    stopped_at_token_cap: bool | None = None
    """Whether the runtime says the answer was cut off by the cap; ``None`` when it is silent."""


class CheckOutcome(StrEnum):
    """What one check concluded, kept apart so "it did not say" cannot pass for "it did"."""

    ANSWERED = "answered"
    UNPROVEN = "unproven"
    """It answered, but this build cannot judge the claim — e.g. no token count to compare."""
    REFUSED = "refused"
    """It answered something the check rejects: nothing, prose where an object was asked for, ..."""
    FAILED = "failed"
    """The call did not complete at all: the service went away or refused the request."""


class CheckResult(BaseModel):
    """One check's measurement and conclusion, as it goes into the job record."""

    check: SyntheticCheck
    cold: bool = False
    """Whether this was the first call of the run, whose timing includes loading the weights."""
    outcome: CheckOutcome
    seconds: float = Field(ge=0.0)
    prompt_tokens: int | None = Field(default=None, ge=0)
    output_tokens: int | None = Field(default=None, ge=0)
    stopped_at_token_cap: bool | None = None
    detail: str | None = None
    """One bounded sentence when the check did not simply pass; never an answer's text."""


class MemoryPressure(StrEnum):
    """What the run saw about memory, which is less than what it knows about it.

    Nothing here measures a process's memory: a loopback runtime reports no such number, and an
    install does not own the service it attaches to. These are the signatures a memory shortage
    actually leaves behind on this platform, and ``none_observed`` means only that these five calls
    did not run out — never that the machine has room for a real request (D05, D13).
    """

    UNKNOWN = "unknown"
    NONE_OBSERVED = "none_observed"
    NAMED_BY_RUNTIME = "named_by_runtime"
    """The runtime's own words named memory: the clearest signal, and the one worth showing."""
    SERVICE_LOST = "service_lost"
    """The service stopped answering mid-run — how a killed model process looks from outside."""


class BenchmarkVerdict(StrEnum):
    """What the profile is willing to say about this model on this machine (§8.4, D13).

    ``unsuitable`` is the only value that ends the install: the model that cannot answer the
    synthetic questions is not usable at all. The other three all leave a working install, and
    differ in what the owner is told instead of a flat "ready".
    """

    READY = "ready"
    SLOW = "slow"
    """It works, but a warm answer is slower than a reply can afford here: a lighter model fits."""
    LIMITED = "limited"
    """It answers text but not the shape or the cap this app needs; usable only with that caveat."""
    UNSUITABLE = "unsuitable"
    """It did not answer what the install must prove, so the job fails rather than claims ready."""


class BenchmarkProfile(BaseModel):
    """The whole install test: every check, the two timings, and what memory looked like."""

    checks: tuple[CheckResult, ...] = ()
    verdict: BenchmarkVerdict
    memory: MemoryPressure
    cold_seconds: float | None = Field(default=None, ge=0.0)
    warm_seconds: float | None = Field(default=None, ge=0.0)
    advice: str | None = None
    """One sentence for the owner when the verdict is not ``ready``; never a demand to download."""

    def check(self, which: SyntheticCheck, *, cold: bool | None = None) -> CheckResult | None:
        """One check's result, so a reader names what it wants rather than indexing a list."""
        for result in self.checks:
            if result.check is which and (cold is None or result.cold is cold):
                return result
        return None
