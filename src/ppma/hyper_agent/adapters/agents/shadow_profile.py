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
from ppma.hyper_agent.ports.shadow_pair import DIFFERS, EQUIVALENT, ShadowPair, ShadowRecord

Z_95 = 1.96
"""Two-sided 95%, the interval §18.3 asks for; it is a fixed constant, not a tunable."""

UNRECORDED_CONTRACT = "unrecorded"
"""The contract a bucket is named for when the pair's build recorded none (§18.3, §20 E04).

§18.3 refuses to publish a version it does not know, and the same reasoning applies to pooling one:
a pair already in the store and a pair drawn today cannot be shown to have been asked the same way
when the earlier one did not say. It keeps its own row rather than joining a known contract's.
"""

UNRECORDED_RUNTIME = "unrecorded"
"""The runtime build a bucket is named for when the pair's record did not name one (§18.3, E04).

Same reasoning as ``UNRECORDED_CONTRACT`` one axis over: an upgraded daemon answers differently
from the same weights, so a pair whose build nobody wrote down cannot be shown to belong with a
pair whose build is known. It keeps its own row, and ``None`` is never read as "the build running
today".
"""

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
    space: str | None = None
    """The space these pairs were drawn in, or ``None`` when nobody named one (§20 A06).

    Carried beside ``key`` because the key spells the space into a display string and a report also
    wants the space on its own: ``None`` is a sample of no particular space, which is a different
    statement from "the space called unstated" and is never mixed with a named one.
    """
    contract: str | None = None
    """The ask contract these pairs were drawn under (``contract.contract_key``, §20 E04).

    Beside ``key`` for the same reason as ``space``: §18.3 asks a report to keep the contract
    version with every bucket, and the row's name spells it too. ``None`` is the row of pairs whose
    build recorded none, which is its own row and never a known contract's.
    """
    runtime: str | None = None
    """The serving runtime's build these pairs were drawn against (§20 E04).

    Beside ``key`` for the same reason as ``space`` and ``contract``: a build that upgrades changes
    how the same weights answer, so its agreements are its own. ``None`` is the row of pairs whose
    build named no runtime, which is never pooled with a build somebody stated.
    """
    references: int = 0
    judged: int = 0
    equivalent: int = 0
    differs: int = 0
    failed: int = 0
    unjudged: int = 0
    anchors: int = 0
    critical_failures: int | None = None
    draw_rates: tuple[tuple[float, str, int], ...] = ()
    """The rate each case was drawn at, with the window it was drawn in, counting cases (§18.3).

    §18.3's last paragraph asks the report to carry the *sampling ratio* rather than a score alone,
    and this is that ratio: one ``(probability, window, count)`` per rate the sample was actually
    drawn under, most frequent rate first. The rate travels with the pair from ``decide`` (§10.3),
    so this is read from what happened rather than recomputed from a configuration that may have
    moved since.

    It is here to be *reported*, never divided by. Dividing a sample by its draw chance estimates
    the traffic it came from, and §18.3 refuses exactly that from this sample: the pairs held are
    the asks the API answered first and the draw said yes to, so a harder-than-average request is
    over-represented by construction and no rate can put back the easy ones nobody sampled. A
    reader who wants a share of traffic quality has to come with a local-first audit sample, which
    this build does not take. The two windows are kept apart for the same reason they exist: the
    warmup rate is not the steady one, and pooling them would report a mixture as a ratio.
    """
    unrated: int = 0
    """Cases whose own record carries no usable draw rate, so no ratio can be stated for them.

    A rate of zero on a stored pair contradicts itself — nothing with a zero chance is drawn — and
    a rate above one is not a probability; both are counted here rather than dropped, because a
    sample that quietly loses the pairs it cannot explain reports a cleaner ratio than it has. A
    hand-built or older record is what this is expected to catch; the live path always stamps the
    rate ``decide`` answered (§10.3).
    """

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
    """Group settled pairs by space, ask contract and engine — the three things that make one row.

    The key is the engine's own identity, so a model swap starts a new profile instead of adding to
    the old model's score (§20 E04, H10). A pair drawn before this build named its engines is
    counted under ``unstated`` and never under whichever model is bound when the report is read.

    The space is part of the bucket too (§20 A06). §18.3 says the private samples of different
    users/spaces are by default not mixed, and a profile is what §10.3 point 4 would read to decide
    whether the middle of the dial may start with the local model: one number pooled across the
    owner's spaces would let a space with easy, formal questions open a dial for a space full of
    private, hard ones. So a stated space gets its own row per engine, spelled ``space/engine``, and
    pairs whose space nobody named keep the engine's own key and are never added to a named space's
    row. A total across spaces is deliberately not offered here: the store's counters are where
    traffic is counted, and a profile that could be summed is exactly the mixture this forbids.

    The contract is the third part of the row, and it is always spelled, never implied (§20 E04).
    The engine identity covers the model and its quantized bytes; the contract covers how it was
    asked — the framing version, task, instructions and answer shape (``contract.contract_key``) —
    so two templates over the same installed bytes are two profiles rather than one. Every pair
    carries the digest its own draw recorded, so an old template's sample does not need to be
    detected at report time: it simply lands in its row, named ``space/engine#<contract>``. That is
    what makes a template, framing or schema change retire the evidence that predates it, and a pair
    whose build recorded none keeps its own ``#unrecorded`` row: §18.3 refuses a version nobody
    knows, so an unknown contract is never pooled with a known one. A caller that has a request in
    hand asks for this row with the same digest it would draw under, and a row it cannot name is
    evidence it does not have.

    The runtime build is the fourth part, spelled after an ``@``:
    ``space/engine#<contract>@<runtime>``. The engine identity names the weights and the contract
    names the question; neither says which
    daemon ran them, and upgrading a runtime in place changes how the same bytes answer. So a pair
    carries the build its binding's record named at draw time, and a build nobody recorded keeps its
    own ``@unrecorded`` row for the same reason the contract does — §18.3 line 513 publishes no
    version it does not know, and an unknown runtime is never pooled with a stated one.

    Only settled pairs are in the sample: a run still going has not said anything yet. Pairs whose
    API side is not a usable reference are not in it either, which is the one place where the
    denominator differs from the number of stored pairs.

    Pairs are deduplicated by request *within a space*, because a retried or re-offered request is
    one case and not two samples (§20 H10). Two spaces that name their requests the same way are
    still two cases, because they are two different turns. A promoted run is counted like any other:
    promotion says which answer a reply published, and this build does not mark it on the record, so
    nothing here can leave it out without also leaving out pairs that were never promoted.
    """
    grouped: dict[str, dict[tuple[str | None, str], ShadowRecord]] = {}
    rows: dict[str, tuple[str, str | None, str | None, str | None]] = {}
    for record in records:
        if not record.settled or not has_reference(record.pair):
            continue
        identity = record.pair.local_engine
        engine = identity.key if identity is not None else UNSTATED_ENGINE
        space = record.pair.request.space
        contract = record.pair.contract
        runtime = record.pair.runtime_version
        bucket = f"{engine}#{contract or UNRECORDED_CONTRACT}@{runtime or UNRECORDED_RUNTIME}"
        if space is not None:
            bucket = f"{space}/{bucket}"
        # The bucket names the space, the engine, the contract and the runtime build; the evidence
        # inside still names the *engine*, because that is the identity §20 E04 is about, and a
        # space is a place, a contract is a wording and a runtime is a build, not a model.
        rows.setdefault(bucket, (engine, space, contract, runtime))
        # First pair per request wins: later retries of the same request are the same case. The
        # space is in this key as well, so one space's retry never stands in for the other's case.
        grouped.setdefault(bucket, {}).setdefault((space, record.pair.request_id), record)

    return {
        bucket: _evidence(*rows[bucket], list(cases.values()))
        for bucket, cases in sorted(grouped.items())
    }


def _evidence(
    key: str,
    space: str | None,
    contract: str | None,
    runtime: str | None,
    records: list[ShadowRecord],
) -> EngineEvidence:
    """Count one engine's settled pairs of one space, contract and runtime into §18.3's buckets.

    A failure is a judged case and is checked first, because a run that failed has no verdict to
    read: §18.3 counts a technical failure as a known substitution failure, which is what keeps it
    out of ``unjudged`` while still keeping it out of ``equivalent``.

    The draw rates are counted over the same cases — every pair in the sample was offered, so every
    one of them has a ratio to report — and a case whose rate is not a probability in ``(0, 1]`` is
    counted as unrated instead of being folded into a rate it was not drawn at.
    """
    equivalent = differs = failed = unjudged = 0
    rates: dict[tuple[float, str], int] = {}
    unrated = 0
    for record in records:
        probability = record.pair.probability
        if 0.0 < probability <= 1.0:
            drawn_at = (probability, record.pair.window)
            rates[drawn_at] = rates.get(drawn_at, 0) + 1
        else:
            unrated += 1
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
        space=space,
        contract=contract,
        runtime=runtime,
        references=len(records),
        judged=equivalent + differs + failed,
        equivalent=equivalent,
        differs=differs,
        failed=failed,
        unjudged=unjudged,
        draw_rates=tuple(
            sorted(
                ((rate, window, count) for (rate, window), count in rates.items()),
                key=lambda item: (-item[0], item[1]),
            )
        ),
        unrated=unrated,
    )
