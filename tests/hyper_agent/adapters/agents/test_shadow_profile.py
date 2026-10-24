"""Whether a model's agreement so far is enough evidence to start with it (#773 §18.3, §10.3).

The §20 cases this file carries by name: E04 (a profile belongs to one engine, so a changed model,
quantization or digest starts a new one instead of inheriting the old score) and H10 (a repeated or
retried pair is one case, and an old model's pairs never pollute a new profile). It also carries
§18.3's worked example: 50 references, 43 supported, 2 unknown, one technical failure, and the
three numbers that follow from them: 86%, a lower bound of 73.81%, and 96% judged coverage.

The point of these tests is that the numbers cannot flatter a model. A build with no rubric and no
price version must report blockers rather than a score it cannot support, and the middle of the
dial must stay closed for a reason a reader can check, not because a constant happens to be false.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.hyper_agent.adapters.agents import shadow_profile
from ppma.hyper_agent.adapters.agents.shadow_pairs import UNSTATED_ENGINE
from ppma.hyper_agent.adapters.agents.shadow_profile import (
    BLOCKER_COVERAGE_BELOW_FLOOR,
    BLOCKER_CRITICAL_NOT_ASSESSED,
    BLOCKER_NO_ANCHORS,
    BLOCKER_NO_COST_ESTIMATE,
    BLOCKER_TOO_FEW_REFERENCES,
    MIN_REFERENCES,
    EngineEvidence,
    has_reference,
    profiles,
    wilson_lower,
)
from ppma.hyper_agent.ports.ask import AskBudget, AskRequest, JsonShape, OptionsShape, TextShape
from ppma.hyper_agent.ports.shadow import (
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


def _request(shape: Any = None, *, space: str | None = None) -> AskRequest:
    return AskRequest(
        task="converse.reply",
        instructions="reply",
        question="which one?",
        shape=shape if shape is not None else TextShape(),
        budget=AskBudget(max_seconds=30),
        space=space,
    )


def _pair(
    *,
    request_id: str = "req-1",
    shape: Any = None,
    space: str | None = None,
    api_text: str | None = "an answer",
    api_json: Any = None,
    api_options: Any = None,
    local_engine: EngineIdentity | None = QWEN,
) -> ShadowPair:
    return ShadowPair(
        request_id=request_id,
        task="converse.reply",
        probability=1.0,
        window="warmup",
        created_at=NOW,
        request=_request(shape, space=space),
        api_text=api_text,
        api_json=api_json,
        api_options=api_options,
        local_engine=local_engine,
    )


def _record(
    *,
    request_id: str = "req-1",
    shape: Any = None,
    space: str | None = None,
    api_text: str | None = "an answer",
    api_json: Any = None,
    api_options: Any = None,
    local_engine: EngineIdentity | None = QWEN,
    verdict: Verdict | None = None,
    failure: str | None = None,
) -> ShadowRecord:
    return ShadowRecord(
        pair=_pair(
            request_id=request_id,
            shape=shape,
            space=space,
            api_text=api_text,
            api_json=api_json,
            api_options=api_options,
            local_engine=local_engine,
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
    assert sorted(found) == sorted([QWEN.key, LLAMA.key, UNSTATED_ENGINE])
    assert found[QWEN.key].equivalent == 1
    assert found[LLAMA.key].differs == 1
    assert found[UNSTATED_ENGINE].key == UNSTATED_ENGINE


def test_an_unnamed_engine_is_never_folded_into_a_named_one() -> None:
    """A pair that cannot say which model answered is unknown, not the bound one (E04)."""
    found = profiles([_agreed(local_engine=None), _agreed(request_id="req-2")])
    assert found[UNSTATED_ENGINE].references == 1
    assert found[QWEN.key].references == 1


def test_a_quantization_change_starts_a_new_profile() -> None:
    """The digest is in the key, so one model name at another precision is another engine."""
    requantized = EngineIdentity(
        provider="ollama", model="qwen2.5:7b", digest="sha256:999988887777"
    )
    found = profiles([_agreed(local_engine=QWEN), _agreed(local_engine=requantized)])
    assert len(found) == 2
    assert found[QWEN.key].references == 1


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
    assert sorted(found) == sorted([f"thesis/{QWEN.key}", f"home/{QWEN.key}"])
    for key, space in ((f"thesis/{QWEN.key}", "thesis"), (f"home/{QWEN.key}", "home")):
        assert found[key].references == 1
        assert found[key].space == space, "the space is carried on its own, not only in the key"
        assert found[key].key == QWEN.key, "the engine is still named, so E04 still applies"


def test_a_pair_with_no_space_is_never_added_to_a_named_space() -> None:
    """A06: "no space stated" is a fact about the ask, not a wildcard that joins every space."""
    found = profiles([_agreed(request_id="req-1"), _agreed(request_id="req-2", space="thesis")])
    assert sorted(found) == sorted([QWEN.key, f"thesis/{QWEN.key}"])
    assert found[QWEN.key].space is None
    assert found[QWEN.key].references == 1
    assert found[f"thesis/{QWEN.key}"].references == 1


def test_one_request_name_in_two_spaces_is_two_cases() -> None:
    """A06, H10: dedup is about a request *in a place*, so two spaces' cases never merge."""
    found = profiles(
        [
            _agreed(request_id="session-7", space="thesis"),
            _differed(request_id="session-7", space="home"),
        ]
    )
    assert found[f"thesis/{QWEN.key}"].equivalent == 1
    assert found[f"home/{QWEN.key}"].differs == 1
    assert sum(item.references for item in found.values()) == 2
