"""Whether what a model has agreed with so far is enough evidence to start with it (§18.3).

The dial's middle positions wait on a profile (§10.3 point 4), and a profile is a claim about one
model: how often its answer matched the API reference, and how much of the sample anyone could
judge at all. This module only counts what the traceable records support. It does not decide
anything, and it never turns "not enough evidence" into a score.

Three readings are kept apart on purpose (§10.1): availability is the store's business, agreement
is this module's, and cost, anchors and critical failures are named as missing rather than counted
as zero. A blocker list is therefore the answer for every model in this build; that is the honest
report of a build with no rubric and no price version, not a placeholder to be tuned until the
dial opens.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass

from ppma.hyper_agent.adapters.agents.shadow_pairs import UNSTATED_ENGINE
from ppma.hyper_agent.ports.ask import JsonShape, OptionsShape
from ppma.hyper_agent.ports.shadow import DIFFERS, EQUIVALENT, ShadowPair, ShadowRecord

Z_95 = 1.96
"""Two-sided 95%, the interval §18.3 asks for; it is a fixed constant, not a tunable."""

MIN_REFERENCES = 50
"""References a bucket needs before its agreement means anything (§10.3 point 4)."""

MIN_JUDGED_COVERAGE = 0.80
"""Share of the bucket someone had to be able to judge (§10.3 point 4)."""

MIN_ANCHORS = 30
"""Distinct frozen independent anchors (§10.3 point 4), counted by the anchor store, not here."""

BLOCKER_TOO_FEW_REFERENCES = "too_few_references"
BLOCKER_COVERAGE_BELOW_FLOOR = "coverage_below_floor"
BLOCKER_NO_ANCHORS = "no_anchor_results"
BLOCKER_CRITICAL_NOT_ASSESSED = "critical_failure_not_assessed"
BLOCKER_NO_COST_ESTIMATE = "no_cost_estimate"

COST_KNOWN = False
"""Whether this build can price the whole foreground path (§10.3 point 4, §20 B14).

With no price version (#367) the merchant cost of either target is unknown, so the cheaper target
may not be preferred and the middle of the dial stays closed. This is a statement about the build,
not about a model, so it lives here rather than in a per-engine record: the day a price version
exists, flipping this flag is the whole change.
"""


def wilson_lower(successes: int, trials: int, *, z: float = Z_95) -> float | None:
    """The lower end of the Wilson score interval for ``successes`` out of ``trials``.

    §18.3 asks for the lower bound rather than the share itself, so a small sample cannot look
    better than a large one with the same share. ``None`` means there is no sample to bound, which
    is different from a bound of zero: a model that agreed with nothing has a sample and a floor.
    """
    if trials <= 0:
        return None
    if successes < 0 or successes > trials:
        raise ValueError("successes must fall between zero and trials")
    share = successes / trials
    denominator = 1.0 + z * z / trials
    centre = (share + z * z / (2.0 * trials)) / denominator
    spread = z * math.sqrt(share * (1.0 - share) / trials + z * z / (4.0 * trials * trials))
    return max(centre - spread / denominator, 0.0)


def has_reference(pair: ShadowPair) -> bool:
    """Whether the API side of ``pair`` is a reference the comparison could have used (§18.3).

    This is the sample's door, and it is the same rule the comparison applies: a request the API
    never answered, or answered in a shape the request did not ask for, is not a case where the
    local model could have substituted anything, so it is not in the denominator at all. Keeping
    that decision here as a function of the pair, rather than reading it back from a verdict,
    means a pair that was never compared is still counted correctly.
    """
    shape = pair.request.shape
    if isinstance(shape, OptionsShape):
        return pair.api_options is not None and set(pair.api_options) == set(shape.options)
    if isinstance(shape, JsonShape):
        return pair.api_json is not None
    return pair.api_text is not None


@dataclass(frozen=True, slots=True)
class EngineEvidence:
    """What the settled pairs of one engine support, and what they do not.

    ``references`` is §18.3's ``n_reference``: unique requests that had a usable API reference.
    ``equivalent`` is ``k_supported`` in this build, because a mechanical comparison can say the
    two answers agree and nothing more: §18.2 keeps "better" out of it, so there is no anchored win
    to add. ``failed`` is a technical failure of the local leg, which §18.3 counts as a known
    substitution failure rather than as an unjudged case, and ``unjudged`` is everything nobody
    could judge yet, which lowers coverage without lowering agreement.

    ``anchors`` is zero and ``critical_failures`` is ``None`` because neither is knowable from a
    pair: anchors come from frozen independent questions that this build does not have, and a
    critical failure needs a rubric to call an answer bad (§18.2, §18.4). Those two are what keep
    the middle of the dial closed, so they are reported as missing instead of guessed.
    """

    key: str
    references: int = 0
    judged: int = 0
    equivalent: int = 0
    differs: int = 0
    failed: int = 0
    unjudged: int = 0
    anchors: int = 0
    critical_failures: int | None = None

    @property
    def agreement(self) -> float | None:
        """The share of references the local answer matched, or ``None`` with no references.

        A relative substitution index for this model on this sample, never a calibrated
        probability that the model is right (§10.1).
        """
        if self.references <= 0:
            return None
        return self.equivalent / self.references

    @property
    def judged_coverage(self) -> float | None:
        """The share of references someone could judge, which §18.3 reports beside the bound."""
        if self.references <= 0:
            return None
        return self.judged / self.references

    @property
    def lower_bound(self) -> float | None:
        """The lower bound of ``agreement``, applied to the whole reference set (§18.3)."""
        return wilson_lower(self.equivalent, self.references)

    def blockers(self) -> tuple[str, ...]:
        """Why this evidence is not yet enough to start a middle-position call with it.

        Every entry names a precondition of §10.3 point 4 that does not hold, so a report can say
        what is missing instead of only that the dial is closed. The last one is about the build
        when ``COST_KNOWN`` is false, and about this model otherwise.
        """
        found = []
        if self.references < MIN_REFERENCES:
            found.append(BLOCKER_TOO_FEW_REFERENCES)
        coverage = self.judged_coverage
        if coverage is None or coverage < MIN_JUDGED_COVERAGE:
            found.append(BLOCKER_COVERAGE_BELOW_FLOOR)
        if self.anchors < MIN_ANCHORS:
            found.append(BLOCKER_NO_ANCHORS)
        if self.critical_failures is None:
            found.append(BLOCKER_CRITICAL_NOT_ASSESSED)
        if not COST_KNOWN:
            found.append(BLOCKER_NO_COST_ESTIMATE)
        return tuple(found)

    def sufficient(self) -> bool:
        """Whether every precondition of §10.3 point 4 holds for this engine, right now."""
        return not self.blockers()


def profiles(records: Iterable[ShadowRecord]) -> dict[str, EngineEvidence]:
    """Group settled pairs by the engine that answered them and count what they support (§18.3).

    The key is the engine's own identity, so a model swap starts a new profile instead of adding to
    the old model's score (§20 E04, H10). A pair drawn before this build named its engines is
    counted under ``unstated`` and never under whichever model is bound when the report is read.

    Only settled pairs are in the sample: a run still going has not said anything yet. Pairs whose
    API side is not a usable reference are not in it either, which is the one place where the
    denominator differs from the number of stored pairs.

    Pairs are deduplicated by request, because a retried or re-offered request is one case and not
    two samples (§20 H10). A promoted run is counted like any other: promotion says which answer a
    reply published, and this build does not mark it on the record, so nothing here can leave it
    out without also leaving out pairs that were never promoted.
    """
    grouped: dict[str, dict[str, ShadowRecord]] = {}
    for record in records:
        if not record.settled or not has_reference(record.pair):
            continue
        identity = record.pair.local_engine
        key = identity.key if identity is not None else UNSTATED_ENGINE
        # First pair per request wins: later retries of the same request are the same case.
        grouped.setdefault(key, {}).setdefault(record.pair.request_id, record)

    return {key: _evidence(key, list(cases.values())) for key, cases in sorted(grouped.items())}


def _evidence(key: str, records: list[ShadowRecord]) -> EngineEvidence:
    """Count one engine's settled pairs into the buckets §18.3 names.

    A failure is a judged case and is checked first, because a run that failed has no verdict to
    read: §18.3 counts a technical failure as a known substitution failure, which is what keeps it
    out of ``unjudged`` while still keeping it out of ``equivalent``.
    """
    equivalent = differs = failed = unjudged = 0
    for record in records:
        if record.failure is not None:
            failed += 1
        elif record.verdict is not None and record.verdict.name == EQUIVALENT:
            equivalent += 1
        elif record.verdict is not None and record.verdict.name == DIFFERS:
            differs += 1
        else:
            unjudged += 1
    return EngineEvidence(
        key=key,
        references=len(records),
        judged=equivalent + differs + failed,
        equivalent=equivalent,
        differs=differs,
        failed=failed,
        unjudged=unjudged,
    )
