"""Which API replies also get a local shadow run, and how that choice is recorded (#773 §18.1).

The sampler answers one question: may this request — one the API is answering anyway — also be
asked of the local engine? Three rules shape it.

*Deterministic in the request.* The draw is a digest of the request id under the cohort seed, not
``hash()``: ``hash()`` is salted per process, so the same request would be sampled differently
after a restart, and a retry could turn a skipped request into a sampled one. A digest is the
same bytes on every platform and every run.

*The probability travels with the decision.* A score computed from samples is only an estimate of
the traffic if it is divided by the chance each request had of being drawn. Recording the rate
beside the verdict is what keeps a report from describing only the requests that happened to be
sampled — the doc is explicit that "the local model was fast and right" is not a sample.

*Warmup is deliberate, not a leak.* Until a cohort holds a first handful of comparable pairs there
is nothing to compare against, so the rate starts high and settles once a reference exists. The
shipped rates are the handoff's starting points, not measurements of anything.

The caller owns everything that comes before the dice — the owner's switch, a bound local engine,
the feature being on and room in the shadow queue — so this module holds no state and takes no
locks. Installation, comparison and publication are other modules' work.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from enum import StrEnum

from ppma.hyper_agent.ports.settings import ShadowSettings

WARMUP_PAIRS = 50
"""Comparable pairs after which warmup ends.

It is the doc's small first reference (50 requests with a technically valid API candidate), not a
quality bar: warmup asks for pairs densely so a first measurement is possible sooner, and then
settles so shadow runs stop costing the owner's machine and budget on most requests.
"""

_UNIT = 2.0**64


class SampleWindow(StrEnum):
    """Which rate the draw used, so a report can weight warmup and steady samples apart."""

    WARMUP = "warmup"
    STEADY = "steady"


class SkipReason(StrEnum):
    """Why a request got no shadow run, in the one place the statistics read it."""

    SWITCHED_OFF = "shadow learning is off"
    NO_LOCAL = "no local engine is attached"
    NOT_DRAWN = "not drawn this time"


@dataclass(frozen=True, slots=True)
class SampleDecision:
    """One request's sampling verdict, with the probability it was drawn at.

    ``probability`` is the rate in force when the draw happened (``0.0`` when the request could
    not be sampled at all), so a report divides by it rather than assuming a fixed rate. A
    ``skipped_reason`` is set whenever ``sampled`` is false; sampling itself has none.
    """

    sampled: bool
    probability: float
    window: SampleWindow
    skipped_reason: SkipReason | None = None


def unit_interval(request_id: str, cohort_seed: str) -> float:
    """A stable value in ``[0, 1)`` for one request under one cohort.

    BLAKE2b, so the value is identical on every platform and after every restart; the seed keeps
    two cohorts — another owner, a re-rolled evaluation — from drawing the same requests.
    """
    material = f"{cohort_seed}\x00{request_id}".encode()
    digest = hashlib.blake2b(material, digest_size=8).digest()
    return int.from_bytes(digest, "big") / _UNIT


def decide(
    request_id: str,
    *,
    cohort_seed: str,
    settings: ShadowSettings,
    pairs_collected: int,
    local_attached: bool = True,
) -> SampleDecision:
    """Whether this request may also be asked of the local engine, and at what probability.

    ``pairs_collected`` selects the window: below :data:`WARMUP_PAIRS` the warmup rate applies,
    at or above it the steady one. ``local_attached`` is the caller's statement that there is an
    engine to shadow on — without one the request is skipped for that reason rather than being
    drawn and failing later, so the statistics can tell "no engine" from "not drawn".
    """
    window = SampleWindow.WARMUP if pairs_collected < WARMUP_PAIRS else SampleWindow.STEADY
    rate = (
        settings.warmup_sample_rate
        if window is SampleWindow.WARMUP
        else settings.steady_sample_rate
    )
    if not settings.enabled:
        return SampleDecision(False, 0.0, window, SkipReason.SWITCHED_OFF)
    if not local_attached:
        return SampleDecision(False, 0.0, window, SkipReason.NO_LOCAL)
    if rate <= 0.0:
        return SampleDecision(False, 0.0, window, SkipReason.NOT_DRAWN)
    sampled = unit_interval(request_id, cohort_seed) < rate
    return SampleDecision(sampled, rate, window, None if sampled else SkipReason.NOT_DRAWN)
