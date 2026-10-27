"""Whether a model's agreement so far is enough evidence to start with it (#773 §18.3, §10.3).

The §20 cases this file carries by name: E04 (a profile belongs to one engine, one ask contract
*and* one runtime build, so a changed model, quantization, digest, template, framing, schema or
daemon version starts a new one instead of inheriting the old score), A06 (a row belongs to one
space, so two spaces' private
samples are never mixed) and H10 (a repeated or retried pair is one case, and an old model's pairs
never pollute a new profile). It also carries §18.3's worked example: 50 references, 43 supported,
2 unknown, one technical failure, and the three numbers that follow from them: 86%, a lower bound
of 73.81%, and 96% judged coverage.

H09 is here too: §18.3 asks a report to state the rate its sample was drawn at beside the share,
and to say what that sample cannot stand for. The rate is reported with its window and never
divided by, because these pairs are the hard asks the API answered first — so the tests below pin
that no rate moves the share, and that a rate which is not a probability is counted as unrated
rather than quietly dropped.

The point of these tests is that the numbers cannot flatter a model. A build with no rubric and no
price version must report blockers rather than a score it cannot support, and the middle of the
dial must stay closed for a reason a reader can check, not because a constant happens to be false.
"""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents import contract, shadow_profile
from ppma.hyper_agent.adapters.agents.contract import contract_key
from ppma.hyper_agent.adapters.agents.shadow_pairs import UNSTATED_ENGINE
from ppma.hyper_agent.adapters.agents.shadow_profile import (
    BLOCKER_COVERAGE_BELOW_FLOOR,
    BLOCKER_CRITICAL_NOT_ASSESSED,
    BLOCKER_NO_ANCHORS,
    BLOCKER_NO_COST_ESTIMATE,
    BLOCKER_TOO_FEW_REFERENCES,
    MIN_REFERENCES,
    UNRECORDED_CONTRACT,
    UNRECORDED_RUNTIME,
    EngineEvidence,
    has_reference,
    profiles,
    wilson_lower,
)
from ppma.hyper_agent.ports.ask import AskBudget, AskRequest, JsonShape, OptionsShape, TextShape
from ppma.hyper_agent.ports.shadow_pair import (
    DIFFERS,
    EQUIVALENT,
    REASON_NEEDS_RUBRIC,
    UNCOMPARABLE,
    EngineIdentity,
    ShadowPair,
    ShadowRecord,
    Verdict,
)

NOW = datetime(2026, 10, 24, 9, 0, tzinfo=UTC)
QWEN = EngineIdentity(provider="ollama", model="qwen2.5:7b", digest="sha256:aaaabbbbcccc")
LLAMA = EngineIdentity(provider="ollama", model="llama3.2:3b", digest="sha256:ddddeeeeffff")


def _request(
    shape: Any = None, *, space: str | None = None, instructions: str = "reply"
) -> AskRequest:
    return AskRequest(
        task="converse.reply",
        instructions=instructions,
        question="which one?",
        shape=shape if shape is not None else TextShape(),
        budget=AskBudget(max_seconds=30),
        space=space,
    )


_DRAWN = object()
"""The contract the router would record, for a pair built by hand below (§20 E04)."""


def _pair(
    *,
    request_id: str = "req-1",
    probability: float = 1.0,
    window: str = "warmup",
    shape: Any = None,
    space: str | None = None,
    instructions: str = "reply",
    api_text: str | None = "an answer",
    api_json: Any = None,
    api_options: Any = None,
    local_engine: EngineIdentity | None = QWEN,
    contract: Any = _DRAWN,
    runtime: str | None = None,
) -> ShadowPair:
    request = _request(shape, space=space, instructions=instructions)
    return ShadowPair(
        request_id=request_id,
        task="converse.reply",
        probability=probability,
        window=window,
        created_at=NOW,
        request=request,
        api_text=api_text,
        api_json=api_json,
        api_options=api_options,
        local_engine=local_engine,
        # What the router stamps at the draw site, so a hand-built pair is as current as a drawn
        # one unless a test is explicitly about an older or unrecorded contract.
        contract=contract_key(request) if contract is _DRAWN else contract,
        # The runtime build the binding's record named at draw time; ``None`` is a build nobody
        # recorded, which is its own row rather than the build running today (§20 E04).
        runtime_version=runtime,
    )


def _record(
    *,
    request_id: str = "req-1",
    probability: float = 1.0,
    window: str = "warmup",
    shape: Any = None,
    space: str | None = None,
    instructions: str = "reply",
    api_text: str | None = "an answer",
    api_json: Any = None,
    api_options: Any = None,
    local_engine: EngineIdentity | None = QWEN,
    contract: Any = _DRAWN,
    runtime: str | None = None,
    verdict: Verdict | None = None,
    failure: str | None = None,
) -> ShadowRecord:
    return ShadowRecord(
        pair=_pair(
            request_id=request_id,
            probability=probability,
            window=window,
            shape=shape,
            space=space,
            instructions=instructions,
            api_text=api_text,
            api_json=api_json,
            api_options=api_options,
            local_engine=local_engine,
            contract=contract,
            runtime=runtime,
        ),
        local_text=None if failure is not None else "a local answer",
        failure=failure,
        finished_at=NOW,
        verdict=verdict,
    )


def _agreed(**kwargs: Any) -> ShadowRecord:
    return _record(verdict=Verdict(EQUIVALENT), **kwargs)


def _differed(**kwargs: Any) -> ShadowRecord:
    return _record(verdict=Verdict(DIFFERS), **kwargs)


def _unjudged(**kwargs: Any) -> ShadowRecord:
    return _record(verdict=Verdict(UNCOMPARABLE, REASON_NEEDS_RUBRIC), **kwargs)


def _failed(**kwargs: Any) -> ShadowRecord:
    return _record(failure="timeout", **kwargs)


def _one(records: list[ShadowRecord], *, key: str | None = None) -> EngineEvidence:
    """The single profile the records add up to, which is what most tests are about."""
    found = profiles(records)
    (wanted,) = [evidence for name, evidence in found.items() if key is None or name == key]
    return wanted


CURRENT = contract_key(_request())
"""The contract this build draws ``_request()`` under: the row a current pair lands in."""


def _row(
    space: str | None = None,
    *,
    contract: str | None = CURRENT,
    engine: EngineIdentity | str = QWEN,
    runtime: str | None = None,
) -> str:
    """The name ``profiles`` gives a row, spelled the way §18.3 reports it (E04, A06).

    Four parts, because a row is four things: ``space/engine#contract@runtime``. The engine names
    the weights, the contract names the question and the runtime names the daemon; a pair that
    recorded none of the last two keeps an ``unrecorded`` row of its own.
    """
    key = engine if isinstance(engine, str) else engine.key
    name = key if space is None else f"{space}/{key}"
    return f"{name}#{contract or UNRECORDED_CONTRACT}@{runtime or UNRECORDED_RUNTIME}"


def test_the_worked_example_reports_the_three_numbers_it_publishes() -> None:
    """§18.3's example: 43 of 50 supported is 86%, 73.81% at the lower bound, 96% judged.

    ``equivalent`` stands in for ``k_supported`` here because this build's comparison cannot
    evidence an anchored win: §18.2 keeps "better" out of a mechanical verdict. The arithmetic is
    therefore checked on the number the example names, and the counting below is checked on what
    the records in this build can actually express.
    """
    evidence = EngineEvidence(
        key=QWEN.key,
        references=50,
        judged=48,
        equivalent=43,
        differs=4,
        failed=1,
        unjudged=2,
    )
    assert evidence.agreement == pytest.approx(0.86)
    assert evidence.judged_coverage == pytest.approx(0.96)
    assert evidence.lower_bound == pytest.approx(0.7381, abs=5e-5)
    assert round(evidence.lower_bound or 0.0, 4) == 0.7381


def test_a_failure_is_a_judged_case_and_never_agreement() -> None:
    """§18.3 counts a technical failure as a known substitution failure, not as an unknown."""
    evidence = _one([_agreed(), _failed(request_id="req-2")])
    assert evidence.references == 2
    assert evidence.judged == 2
    assert evidence.failed == 1
    assert evidence.equivalent == 1
    assert evidence.agreement == pytest.approx(0.5)
    assert evidence.judged_coverage == pytest.approx(1.0)


def test_an_unjudged_pair_lowers_coverage_and_leaves_agreement_alone() -> None:
    """A pair nobody can judge is not a miss: it lowers coverage, never the numerator."""
    records = [_agreed(request_id=f"req-{index}") for index in range(8)]
    evidence = _one([*records, _unjudged(request_id="req-8"), _unjudged(request_id="req-9")])
    assert evidence.references == 10
    assert evidence.judged == 8
    assert evidence.unjudged == 2
    assert evidence.agreement == pytest.approx(0.8)
    assert evidence.judged_coverage == pytest.approx(0.8)


def test_a_pair_the_api_never_answered_is_not_a_reference() -> None:
    """§18.3 leaves a request with no usable API candidate out of the denominator entirely."""
    assert profiles([_agreed(api_text=None), _failed(api_text=None)]) == {}
    # The pair nobody could judge had a reference, so it is in the sample and counted as unknown.
    evidence = _one([_agreed(api_text=None), _unjudged(request_id="req-2")])
    assert evidence.references == 1
    assert evidence.unjudged == 1
    assert evidence.judged == 0


def test_an_answer_in_another_shape_is_not_a_reference() -> None:
    """A reference the request did not ask for is not one either, in either direction."""
    shape = OptionsShape(("yes", "no"))
    assert has_reference(_pair(shape=shape, api_text=None, api_options=("no", "yes")))
    assert not has_reference(_pair(shape=shape, api_text=None, api_options=("yes", "maybe")))
    assert not has_reference(_pair(shape=shape, api_text=None))
    schema = JsonShape({"type": "object"})
    assert has_reference(_pair(shape=schema, api_text=None, api_json={"a": 1}))
    assert not has_reference(_pair(shape=schema, api_text=None))


def test_no_reference_means_no_share_rather_than_zero() -> None:
    """A model with no sample has no bound at all: zero would read as "it never agrees" (§18.3)."""
    empty = EngineEvidence(key=QWEN.key)
    assert empty.agreement is None
    assert empty.judged_coverage is None
    assert empty.lower_bound is None
    disagreed = EngineEvidence(key=QWEN.key, references=10, judged=10, differs=10)
    assert disagreed.lower_bound == pytest.approx(0.0)
    assert disagreed.agreement == pytest.approx(0.0)


def test_a_duplicate_request_is_one_case() -> None:
    """A retried or re-offered request is one case, so it cannot count twice (H10)."""
    evidence = _one([_agreed(), _agreed(), _differed()])
    assert evidence.references == 1
    assert evidence.equivalent == 1


def test_a_pair_still_running_is_not_evidence_yet() -> None:
    """A run that has not finished has said nothing, so it is in no bucket (§18.3 sample)."""
    pending = ShadowRecord(pair=_pair(), local_text=None)
    evidence = _one([pending, _agreed(request_id="req-2")])
    assert evidence.references == 1
    assert evidence.unjudged == 0


def test_each_engine_gets_its_own_profile() -> None:
    """A profile belongs to one engine, so a swapped model starts at nothing (E04)."""
    found = profiles(
        [
            _agreed(request_id="req-1", local_engine=QWEN),
            _differed(request_id="req-2", local_engine=LLAMA),
            _agreed(request_id="req-3", local_engine=None),
        ]
    )
    assert sorted(found) == sorted(
        [_row(engine=QWEN), _row(engine=LLAMA), _row(engine=UNSTATED_ENGINE)]
    )
    assert found[_row(engine=QWEN)].equivalent == 1
    assert found[_row(engine=LLAMA)].differs == 1
    assert found[_row(engine=UNSTATED_ENGINE)].key == UNSTATED_ENGINE


def test_an_unnamed_engine_is_never_folded_into_a_named_one() -> None:
    """A pair that cannot say which model answered is unknown, not the bound one (E04)."""
    found = profiles([_agreed(local_engine=None), _agreed(request_id="req-2")])
    assert found[_row(engine=UNSTATED_ENGINE)].references == 1
    assert found[_row()].references == 1


def test_a_quantization_change_starts_a_new_profile() -> None:
    """The digest is in the key, so one model name at another precision is another engine."""
    requantized = EngineIdentity(
        provider="ollama", model="qwen2.5:7b", digest="sha256:999988887777"
    )
    found = profiles([_agreed(local_engine=QWEN), _agreed(local_engine=requantized)])
    assert len(found) == 2
    assert found[_row()].references == 1


def test_every_missing_precondition_is_named() -> None:
    """A closed dial reports why, so a reader can tell an empty sample from a missing rubric."""
    fresh = EngineEvidence(key=QWEN.key)
    assert fresh.blockers() == (
        BLOCKER_TOO_FEW_REFERENCES,
        BLOCKER_COVERAGE_BELOW_FLOOR,
        BLOCKER_NO_ANCHORS,
        BLOCKER_CRITICAL_NOT_ASSESSED,
        BLOCKER_NO_COST_ESTIMATE,
    )
    assert not fresh.sufficient()


def test_a_healthy_sample_still_names_what_this_build_cannot_know() -> None:
    """Agreement alone does not open the middle: anchors, a rubric and a price are missing too."""
    evidence = EngineEvidence(
        key=QWEN.key,
        references=MIN_REFERENCES,
        judged=MIN_REFERENCES,
        equivalent=MIN_REFERENCES,
    )
    assert evidence.blockers() == (
        BLOCKER_NO_ANCHORS,
        BLOCKER_CRITICAL_NOT_ASSESSED,
        BLOCKER_NO_COST_ESTIMATE,
    )
    anchored = EngineEvidence(
        key=QWEN.key,
        references=MIN_REFERENCES,
        judged=MIN_REFERENCES,
        equivalent=MIN_REFERENCES,
        anchors=30,
        critical_failures=0,
    )
    assert anchored.blockers() == (BLOCKER_NO_COST_ESTIMATE,)


def test_a_known_price_is_the_one_thing_a_constant_can_add(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A price version is a statement about the build, so flipping it is the whole change."""
    monkeypatch.setattr(shadow_profile, "COST_KNOWN", True)
    evidence = EngineEvidence(
        key=QWEN.key,
        references=MIN_REFERENCES,
        judged=MIN_REFERENCES,
        equivalent=MIN_REFERENCES,
        anchors=30,
        critical_failures=0,
    )
    assert evidence.blockers() == ()
    assert evidence.sufficient()


def test_a_critical_failure_nobody_could_assess_stays_a_blocker() -> None:
    """§18.2 and §18.4: calling an answer bad needs a rubric, so ``None`` is not zero."""
    evidence = EngineEvidence(
        key=QWEN.key,
        references=MIN_REFERENCES,
        judged=1,
        equivalent=1,
        anchors=30,
        critical_failures=None,
    )
    assert evidence.critical_failures is None
    assert BLOCKER_CRITICAL_NOT_ASSESSED in evidence.blockers()
    assert evidence.blockers() == (
        BLOCKER_COVERAGE_BELOW_FLOOR,
        BLOCKER_CRITICAL_NOT_ASSESSED,
        BLOCKER_NO_COST_ESTIMATE,
    )


def test_a_small_sample_is_named_before_its_share_is_read() -> None:
    """Forty-nine agreeing references are still too few to start with (§10.3 point 4)."""
    evidence = EngineEvidence(
        key=QWEN.key,
        references=MIN_REFERENCES - 1,
        judged=MIN_REFERENCES - 1,
        equivalent=MIN_REFERENCES - 1,
    )
    assert evidence.agreement == pytest.approx(1.0)
    assert evidence.blockers()[0] == BLOCKER_TOO_FEW_REFERENCES


def test_a_bound_refuses_more_successes_than_trials() -> None:
    """An impossible count is a bug in the caller, not a number to be clamped."""
    with pytest.raises(ValueError, match="between zero and trials"):
        wilson_lower(4, 3)


def test_a_profile_is_one_space_of_one_engine() -> None:
    """A06, §18.3: two spaces' private samples are not mixed, so one engine gets one row per space.

    The two spaces here asked the very same words — an empty surface and the same turn is a real
    case — and the local model gave the same answer in both. Pooled, that would be one row of two
    references, and a dial opened on it would be opening on evidence from somewhere else.
    """
    found = profiles(
        [_agreed(request_id="req-1", space="thesis"), _agreed(request_id="req-2", space="home")]
    )
    assert sorted(found) == sorted([_row("thesis"), _row("home")])
    for key, space in ((_row("thesis"), "thesis"), (_row("home"), "home")):
        assert found[key].references == 1
        assert found[key].space == space, "the space is carried on its own, not only in the key"
        assert found[key].key == QWEN.key, "the engine is still named, so E04 still applies"


def test_a_pair_with_no_space_is_never_added_to_a_named_space() -> None:
    """A06: "no space stated" is a fact about the ask, not a wildcard that joins every space."""
    found = profiles([_agreed(request_id="req-1"), _agreed(request_id="req-2", space="thesis")])
    assert sorted(found) == sorted([_row(), _row("thesis")])
    assert found[_row()].space is None
    assert found[_row()].references == 1
    assert found[_row("thesis")].references == 1


def test_one_request_name_in_two_spaces_is_two_cases() -> None:
    """A06, H10: dedup is about a request *in a place*, so two spaces' cases never merge."""
    found = profiles(
        [
            _agreed(request_id="session-7", space="thesis"),
            _differed(request_id="session-7", space="home"),
        ]
    )
    assert found[_row("thesis")].equivalent == 1
    assert found[_row("home")].differs == 1
    assert sum(item.references for item in found.values()) == 2


def test_two_templates_over_the_same_bytes_are_two_profiles() -> None:
    """E04's remaining half: the engine identity covers the model, not how it was asked.

    Same installed bytes, same digest, same space — and the pairs were drawn under two different
    templates. Read as one row, the agreement the owner earned with the old template would be the
    evidence for starting the middle of the dial with the new one, which is exactly what §20 E04
    forbids. Each row is named by its own contract, so the split is visible in the report.
    """
    current = _agreed(request_id="req-1")
    recorded = "0123456789abcdef"
    older = _agreed(request_id="req-2")
    older = replace(older, pair=replace(older.pair, contract=recorded))

    found = profiles([current, older])

    assert sorted(found) == sorted([_row(), _row(contract=recorded)])
    assert found[_row()].references == 1, "the current template's own sample only"
    assert found[_row(contract=recorded)].references == 1
    assert found[_row()].contract == CURRENT
    assert found[_row(contract=recorded)].contract == recorded
    for evidence in found.values():
        assert evidence.key == QWEN.key, "the engine is one identity; only the contract splits it"


def test_a_pair_from_another_framing_version_is_another_row() -> None:
    """E04: a build that renders different bytes never reports its sample as the new one's.

    Every pair stamped before a framing change carries the old digest, so it lands in the old row
    without a migration step and without the report having to detect anything. The row that the
    bumped build would draw today simply has no references until it has drawn some.
    """
    with pytest.MonkeyPatch.context() as bump:
        bump.setattr(contract, "FRAMING_VERSION", contract.FRAMING_VERSION + 1)
        later = contract_key(_request())
    assert later != CURRENT

    before = _agreed(request_id="req-1")
    after = _agreed(request_id="req-2", contract=later)
    found = profiles([before, after])

    assert sorted(found) == sorted([_row(), _row(contract=later)])
    assert found[_row()].references == 1
    assert found[_row(contract=later)].contract == later


def test_a_pair_with_no_recorded_contract_is_never_pooled_with_a_known_one() -> None:
    """§18.3: an unknown version is not published, and here it is not pooled either.

    A pair whose build recorded no contract cannot be shown to have been asked the way this build
    asks, so it keeps its own ``#unrecorded`` row instead of borrowing a known template's standing.
    The known row stays at one reference, so the sample a dial decision would read is the sample
    that can actually be attributed.
    """
    found = profiles([_agreed(request_id="req-1"), _agreed(request_id="req-2", contract=None)])
    assert sorted(found) == sorted([_row(), _row(contract=None)])
    assert found[_row()].references == 1
    assert found[_row(contract=None)].references == 1
    assert found[_row(contract=None)].contract is None


def test_two_turns_asked_the_same_way_still_pool_under_one_contract() -> None:
    """The digest must not be so fine that no profile can ever be earned (E04, read the other way).

    Two converse turns with different words and different request ids, asked through the same
    template: one row of two references. If the owner's words were in the digest this would be two
    rows of one, and §10.3 point 4's fifty references would never be reachable.
    """
    found = profiles(
        [
            _agreed(request_id="req-1"),
            _differed(request_id="req-2"),
            _agreed(request_id="req-3", instructions="reply\n\nAnswer in 简体中文."),
        ]
    )
    assert found[_row()].references == 2, "the two English-framed turns are one contract"
    other = [name for name in found if name != _row()]
    assert len(other) == 1, "a different framing text is a different contract, and only that"
    assert found[other[0]].references == 1
    assert found[other[0]].contract != CURRENT


def test_a_runtime_upgrade_over_the_same_bytes_is_another_profile() -> None:
    """§20 E04: the same weights under another runtime build do not inherit the old score.

    The engine key already separates models and quantizations, and the contract separates how they
    were asked; neither separates *who* ran them. An upgraded daemon answers differently from the
    same installed bytes, so the two builds' agreements are two rows, and the row names the build
    it belongs to rather than leaving a reader to guess which one produced the number.
    """
    found = profiles(
        [
            _agreed(request_id="req-1", runtime="0.32.4"),
            _differed(request_id="req-2", runtime="0.32.4"),
            _agreed(request_id="req-3", runtime="0.31.0"),
        ]
    )
    assert found[_row(runtime="0.32.4")].references == 2
    assert found[_row(runtime="0.32.4")].runtime == "0.32.4"
    assert found[_row(runtime="0.32.4")].equivalent == 1
    assert found[_row(runtime="0.31.0")].references == 1
    assert found[_row(runtime="0.31.0")].equivalent == 1, "the upgraded build's own sample"
    assert len(found) == 2, "two builds of one model under one contract are two rows"


def test_a_pair_with_no_recorded_runtime_is_never_pooled_with_a_known_one() -> None:
    """§18.3 line 513, one axis over: a build nobody recorded is not published as a known one.

    An owner-attached runtime, or a record written before this build kept the version, leaves the
    pair with ``None``. That is its own row: pooling it with a stated build would let an unknown
    daemon's agreements be read as evidence for a build somebody named.
    """
    found = profiles([_agreed(request_id="req-1", runtime="0.32.4"), _agreed(request_id="req-2")])
    assert found[_row(runtime="0.32.4")].references == 1
    assert found[_row()].references == 1, "the unnamed build keeps the unrecorded row"
    assert found[_row()].runtime is None
    assert len(found) == 2, "an unknown runtime never joins a known one"


def test_the_rate_a_sample_was_drawn_at_is_reported_beside_its_share() -> None:
    """H09, §18.3: the ratio travels with the share, and a reader can see what it came from.

    One row, three cases at a tenth and one at a whole: the report says so with counts, highest
    rate first. The shares themselves are one agreement out of four either way — the ratio is
    context for the number, not an input to it.
    """
    evidence = _one(
        [
            _differed(request_id="req-1", probability=0.1),
            _differed(request_id="req-2", probability=0.1),
            _differed(request_id="req-3", probability=0.1),
            _agreed(request_id="req-4", probability=1.0),
        ]
    )
    assert evidence.draw_rates == ((1.0, "warmup", 1), (0.1, "warmup", 3))
    assert evidence.references == 4
    assert evidence.agreement == pytest.approx(0.25), "the share is what happened, not a rate"
    assert evidence.unrated == 0


def test_a_rate_never_scales_the_share_it_was_drawn_at() -> None:
    """H09, §18.3's last paragraph: the sampling ratio is reported, never divided by.

    The same four cases drawn at a tenth and at a whole must report the same share. Weighting by
    the draw chance would turn this sample into an estimate of all traffic, and §18.3 refuses that
    estimate from a sample that only holds the asks the API answered first: the easy ones nobody
    sampled would be counted as if the rate could conjure them back.
    """
    rare = [_agreed(request_id="req-1", probability=0.1), _differed(request_id="req-2")]
    common = [_agreed(request_id="req-1", probability=1.0), _differed(request_id="req-2")]
    assert _one(rare).agreement == _one(common).agreement
    assert _one(rare).lower_bound == _one(common).lower_bound
    assert _one(rare).sufficient() == _one(common).sufficient()
    assert _one(rare).draw_rates != _one(common).draw_rates, "only the ratio differs"


def test_the_warmup_rate_and_the_steady_rate_are_reported_apart() -> None:
    """H09: two windows are two rates, and pooling them would report a mixture as one.

    The same chance in both windows still counts twice, because it is two stages of the sampler:
    warmup decides how much of the traffic gets drawn at all and the steady rate is the one that
    governs a running build (§10.3). A reader who saw ``(0.5, 4)`` could not tell which stage that
    came from, and §18.3 line 513 keeps the stages of a run apart for the same reason.
    """
    evidence = _one(
        [
            _agreed(request_id="req-1", probability=0.5, window="warmup"),
            _differed(request_id="req-2", probability=0.5, window="steady"),
            _differed(request_id="req-3", probability=0.5, window="steady"),
        ]
    )
    assert evidence.draw_rates == ((0.5, "steady", 2), (0.5, "warmup", 1))
    assert sum(count for _, _, count in evidence.draw_rates) == evidence.references


def test_a_rate_that_is_not_a_probability_is_counted_rather_than_drawn() -> None:
    """H09: a case whose record cannot state a ratio is counted, so the sample cannot look clean.

    Zero is "never drawn" and nothing above one is a chance; a build that dropped both would report
    the rate of the pairs it liked and say nothing about the rest. They stay in the sample's
    references all the same — the case happened — and ``unrated`` is where a reader sees them.
    """
    evidence = _one(
        [
            _agreed(request_id="req-1"),
            _agreed(request_id="req-2", probability=0.0),
            _differed(request_id="req-3", probability=1.5),
        ]
    )
    assert evidence.draw_rates == ((1.0, "warmup", 1),)
    assert evidence.unrated == 2
    assert evidence.references == 3, "an unstated rate does not remove the case from the sample"
