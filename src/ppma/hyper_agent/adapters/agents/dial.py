"""Which engine the middle of the dial asks first, as the handoff writes it (§10, §10.3 point 4).

The two ends of the dial are not this module's business: point 3 fixes ``0`` to start with the
local model and ``100`` to use only the API (ADR-0048). What
is left is ``1``-``99``, where point 4 allows the local model to be asked first only when a matching
profile carries enough evidence *and* the whole foreground path can be priced; otherwise the API
starts and the shadow keeps collecting. Both conditions are absent in this build (§20 B14, R13), so
every middle position answers "API first" - but it answers that from the formula rather than from a
hard-coded branch, so the day a price version exists the decision changes by supplying numbers
instead of by rewriting a rule.

The formula is transcribed from §10.3 verbatim, including its constants, which the handoff calls
versioned engineering initial values rather than measured advantages:

    lambda(s) = s / (100 - s)
    r_local   = max(1 - agreement_lower_bound, 1 - anchor_lower_bound)
    J_local   = E[API_cost | local_first] / C_api_reference
                + 0.25 * E[latency | local_first] / 30
                + lambda(s) * r_local
    J_api     = E[API_cost | api_first] / C_api_reference
                + 0.25 * E[latency | api_first] / 30
    first     = local if eligible_local and J_local < J_api else api

Two readings are load-bearing. First, both ``C`` and ``T`` price the *whole foreground path*,
including the expected fallback and the amortised comparison, not the first model call: a local
first attempt that falls back to the API is not free. Second, ``r_local`` is a risk index for
substitution, not a probability that the local answer is right (§10.1), and neither bound may be
replaced by an agreement share: the lower bound is what stops a small sample from looking settled.

Equal cost starts with the API, because the doc says so and because a tie is not evidence for the
local model. Nothing here is monotonic in outcomes: with candidates, profile, health, price and
input held fixed, raising ``s`` only raises the local risk penalty, so the set of positions that
start local can shrink but never grow; real fallback and shadow rates are not promised to move
with it (§10.3).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from ppma.hyper_agent.adapters.agents.shadow_profile import BLOCKER_NO_COST_ESTIMATE

Target = Literal["local", "api"]


class DialEvidence(Protocol):
    """The part of a profile this decision reads (§18.3).

    Named as a Protocol rather than taken as ``EngineEvidence`` because the decision needs three
    things and not the whole report: the named preconditions, the agreement lower bound, and
    whether the profile calls itself sufficient. A test can then answer for a profile no store could
    hold yet, and the real dataclass satisfies this without being changed for the test's sake.
    """

    @property
    def lower_bound(self) -> float | None:
        """The lower end of the agreement interval, or ``None`` with no references."""
        ...

    def blockers(self) -> tuple[str, ...]:
        """The §10.3 point 4 preconditions that do not hold."""
        ...

    def sufficient(self) -> bool:
        """Whether every precondition of point 4 holds, as the report states it."""
        ...


LATENCY_WEIGHT = 0.25
"""How much a second of waiting costs, relative to the 30-second bound (§10.3, versioned value)."""

BUDGET_SECONDS = 30.0
"""The original score's latency reference scale, not the 120-second request deadline.

Retaining the scale retains the worked forecast's weights; changing a wait bound does not
silently recalibrate the cost/latency tradeoff (ADR-0048).
"""

REASON_LOCAL_CHEAPER = "local_cheaper"
REASON_API_CHEAPER = "api_cheaper"
REASON_TIE_KEEPS_API = "tie_keeps_api"
REASON_NO_SUFFICIENT_PROFILE = "no_sufficient_profile"
REASON_NO_ANCHOR_BOUND = "no_anchor_bound"
REASON_NO_PRICE_VERSION = "no_price_version"


def dial_risk(dial: int) -> float:
    """``lambda(s)``: how strongly a middle position penalises the local model's substitution risk.

    Only ``1``-``99`` are defined here. ``0`` and ``100`` are the fixed ends of point 3 and are
    asked before this module is reached, so accepting them would let two different rules both claim
    the same dial position.
    """
    if not 1 <= dial <= 99:
        raise ValueError("the middle of the dial is 1..99; 0 and 100 are the fixed ends")
    return dial / (100 - dial)


def substitution_risk(agreement_lower_bound: float, anchor_lower_bound: float) -> float:
    """``r_local``: the worse of the two independent lower bounds, as a risk of being wrong.

    The two bounds answer different questions - how often this model matched the reference, and how
    often it failed a frozen independent anchor - and the doc takes the worse one so that a large
    agreement sample cannot hide an anchor failure (§10.2). A share is not accepted here: a point
    estimate over a small sample is exactly what the lower bound exists to discount.
    """
    for name, bound in (
        ("agreement", agreement_lower_bound),
        ("anchor", anchor_lower_bound),
    ):
        if not 0.0 <= bound <= 1.0:
            raise ValueError(f"{name} lower bound must fall in [0, 1]")
    return max(1.0 - agreement_lower_bound, 1.0 - anchor_lower_bound)


@dataclass(frozen=True, slots=True)
class Forecast:
    """The money and the waiting that §10's formula needs, for the whole foreground path.

    ``api_reference_cost`` is ``C_api_reference``: it must be positive *and* name the price version
    the figures came from, because the doc forbids inventing an exact dollar amount. The two costs
    include the expected fallback and the amortised comparison, and the two latencies are seconds
    for the whole reply rather than for the first call.
    """

    api_reference_cost: float
    api_cost_local_first: float
    api_cost_api_first: float
    latency_local_first: float
    latency_api_first: float
    price_version: str | None = None

    def usable(self) -> bool:
        """Whether these figures may be compared at all (§10.3 point 4, §20 B14)."""
        return self.price_version is not None and self.api_reference_cost > 0.0


@dataclass(frozen=True, slots=True)
class Choice:
    """What the middle of the dial starts with, and the reason a reader can check.

    ``local_cost`` and ``api_cost`` are the two ``J`` values when the comparison ran, and ``None``
    when it did not: an unrun comparison has no cost, and reporting a zero there would look like a
    local win. ``blockers`` carries the profile's own named preconditions so a report never has to
    paraphrase them.
    """

    target: Target
    reason: str
    blockers: tuple[str, ...] = ()
    local_cost: float | None = None
    api_cost: float | None = None


def first_target(
    dial: int,
    *,
    evidence: DialEvidence | None,
    forecast: Forecast | None,
    anchor_lower_bound: float | None = None,
) -> Choice:
    """Which engine a middle dial position starts with, and why (§10.3 point 4).

    Every early return is the doc's conservative path, not a shortcut: no matching profile, a
    profile whose preconditions do not all hold, an anchor bound that was never measured, or no
    price version all mean "ask the API first and keep collecting shadow evidence". The comparison
    runs only when every input it needs exists, which is the same statement as point 4.

    The cost precondition is read from ``forecast`` rather than from the profile's own blocker list.
    A profile is a statement about one engine and says "no cost estimate" because nothing in it can
    price a call; the figures, when they exist, are handed in here. Taking both would make this
    decision wait for a flag that no forecast could ever satisfy, which is a bug, not caution.
    """
    dial_risk(dial)  # Range check before anything is answered for a position that does not exist.
    if evidence is None:
        return Choice("api", REASON_NO_SUFFICIENT_PROFILE)
    blockers = tuple(
        blocker for blocker in evidence.blockers() if blocker != BLOCKER_NO_COST_ESTIMATE
    )
    if blockers:
        return Choice("api", REASON_NO_SUFFICIENT_PROFILE, blockers)
    agreement = evidence.lower_bound
    if agreement is None:
        return Choice("api", REASON_NO_SUFFICIENT_PROFILE, blockers)
    if anchor_lower_bound is None:
        return Choice("api", REASON_NO_ANCHOR_BOUND, blockers)
    if forecast is None or not forecast.usable():
        return Choice("api", REASON_NO_PRICE_VERSION, blockers)

    risk = substitution_risk(agreement, anchor_lower_bound)
    local_cost = (
        _j(
            forecast.api_cost_local_first,
            forecast.latency_local_first,
            forecast.api_reference_cost,
        )
        + dial_risk(dial) * risk
    )
    api_cost = _j(
        forecast.api_cost_api_first,
        forecast.latency_api_first,
        forecast.api_reference_cost,
    )
    if local_cost < api_cost:
        return Choice("local", REASON_LOCAL_CHEAPER, blockers, local_cost, api_cost)
    reason = REASON_TIE_KEEPS_API if local_cost == api_cost else REASON_API_CHEAPER
    return Choice("api", reason, blockers, local_cost, api_cost)


def _j(cost: float, latency: float, reference: float) -> float:
    """The two terms of §10's ``J`` that neither the dial nor the risk index scales."""
    return cost / reference + LATENCY_WEIGHT * latency / BUDGET_SECONDS
