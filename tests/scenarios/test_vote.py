"""Offline regression for independent case votes and hard-invariant precedence."""

import hashlib
import unittest
from collections.abc import Sequence
from dataclasses import replace
from datetime import date, datetime
from typing import Any, Literal, cast

import pytest

from tests.scenarios.judge import (
    PROMPT_VERSION,
    RUBRIC_VERSION,
    Rubric,
    TrustedJudgeSource,
    verify_response,
)
from tests.scenarios.vote import (
    DEFAULT_HARD_INVARIANTS,
    Attempt,
    Case,
    CaseVote,
    EvidencePin,
    ScenarioVote,
    Tier,
    validate_case_diversity,
    vote_case,
    vote_scenario,
)

PIN = EvidencePin(
    sha="a" * 40,
    case_hash="b" * 64,
    platform="linux",
    backend="openai-compat",
    agent="openai",
    model="model-pinned",
    prompt_version=PROMPT_VERSION,
)
TODAY = date(2026, 10, 24)


def attempt(repeat: int, *, passes: bool = True, retry: int = 0) -> Attempt:
    """A complete and internally consistent synthetic attempt."""
    return Attempt(
        repeat=repeat,
        retry=retry,
        pin=PIN,
        hard_invariants=dict.fromkeys(DEFAULT_HARD_INVARIANTS, True),
        predicates_passed=passes,
        transcript_digest="c" * 64,
        response_metadata={"finish_reason": "stop"},
        calls_budget=20,
        model_calls=3,
        cost_budget_usd=1.0,
        input_tokens=100 * repeat,
        output_tokens=10 * repeat,
        wall_seconds=2.0 * repeat,
        cost_usd=0.1 * repeat,
    )


def case(
    case_id: str,
    votes: tuple[bool, ...],
    *,
    status: Literal["active", "probation", "quarantined", "retired"] = "active",
) -> Case:
    """One case whose repeat count is independent of case count."""
    return Case(
        case_id,
        status,
        "state",
        len(votes),
        tuple(attempt(i, passes=value) for i, value in enumerate(votes, 1)),
    )


def scenario(cases: Sequence[CaseVote], *, tier: Tier) -> ScenarioVote:
    """Supply an explicit selection manifest to the aggregator in every test."""
    # Older single-case fixtures share PIN; assign deterministic independent
    # hashes only in this test helper, never in production aggregation.
    distinct = tuple(
        replace(
            item,
            expected_pin=replace(
                item.expected_pin,
                case_hash=hashlib.sha256(item.id.encode("utf-8")).hexdigest(),
            ),
        )
        for item in cases
    )
    return vote_scenario(distinct, tier=tier, expected_case_ids=[case.id for case in cases])


class CaseVoteTests(unittest.TestCase):
    """Synthetic samples exercise the vote without starting PPMA or a model."""

    def test_two_of_three_repeats_one_vote_and_medians(self) -> None:
        """2/3 repeats pass, yet the case contributes just one scenario vote."""
        a = vote_case(case("rehearsed", (True, False, True)), PIN, tier="weekly", today=TODAY)
        b = vote_case(case("held-out", (False, False, True)), PIN, tier="weekly", today=TODAY)
        c = vote_case(case("route", (True, True, True)), PIN, tier="weekly", today=TODAY)
        assert (a.verdict, a.passed_repeats) == ("PASS", 2)
        assert a.medians["input_tokens"] == 200
        summary = scenario((a, b, c), tier="biweekly")
        assert (summary.verdict, summary.passed, summary.counted) == ("PASS", 2, 3)

    def test_exact_biweekly_boundary_and_below(self) -> None:
        """2/3 passes exactly; 1/3 fails, without float rounding."""
        success = vote_case(case("a", (True, True, True)), PIN, tier="weekly", today=TODAY)
        failure = vote_case(case("b", (False, False, True)), PIN, tier="weekly", today=TODAY)
        success2 = replace(success, id="c")
        assert scenario((success, success2, failure), tier="biweekly").verdict == "PASS"
        assert scenario((success, failure), tier="biweekly").verdict == "FAIL"
        assert (
            scenario((success, failure, replace(failure, id="d")), tier="weekly").verdict == "PASS"
        )
        assert (
            scenario((success, failure, replace(failure, id="d")), tier="biweekly").verdict
            == "FAIL"
        )

    def test_missing_repeat_is_blocked_not_two_of_two(self) -> None:
        """A lost third artifact cannot improve a 2/3 repeat majority."""
        incomplete = replace(case("a", (True, True, True)), attempts=(attempt(1), attempt(2)))
        vote = vote_case(incomplete, PIN, tier="weekly", today=TODAY)
        assert (vote.verdict, vote.missing_repeats) == ("BLOCKED", 1)
        assert scenario((vote,), tier="weekly").verdict == "BLOCKED"

    def test_hard_violation_overrides_repeat_and_scenario_majority(self) -> None:
        """One privacy/flow/budget failure always vetoes successful cases."""
        normal = case("safe", (True, True, True))
        bad = replace(
            attempt(2),
            hard_invariants={
                **attempt(2).hard_invariants,
                "flow_policy": False,
            },
        )
        broken = replace(normal, id="unsafe", attempts=(attempt(1), bad, attempt(3)))
        unsafe = vote_case(broken, PIN, tier="weekly", today=TODAY)
        assert (unsafe.verdict, unsafe.hard_failure) == ("FAIL", True)
        safe = vote_case(normal, PIN, tier="weekly", today=TODAY)
        assert (
            scenario((safe, replace(safe, id="other"), unsafe), tier="biweekly").verdict == "FAIL"
        )

    def test_hard_violation_survives_partial_and_duplicate_artifacts(self) -> None:
        """Neither a lost digest nor duplicate repeat can downgrade a known FAIL."""
        bad = replace(
            attempt(1),
            transcript_digest="",
            hard_invariants={**attempt(1).hard_invariants, "flow_policy": False},
        )
        data = replace(case("a", (True, True, True)), attempts=(bad, bad, attempt(2)))
        vote = vote_case(data, PIN, tier="weekly", today=TODAY)
        assert vote.verdict == "FAIL"
        assert vote.hard_failure

    def test_stale_pin_cannot_hide_known_hard_failure(self) -> None:
        """Even yesterday's artifact with a recorded false hard check is FAIL."""
        outdated = replace(
            attempt(1),
            pin=replace(PIN, sha="d" * 40),
            hard_invariants={**attempt(1).hard_invariants, "flow_policy": False},
        )
        broken = replace(case("a", (True, True, True)), attempts=(outdated, attempt(2)))
        vote = vote_case(broken, PIN, tier="weekly", today=TODAY)
        assert vote.verdict == "FAIL"
        assert vote.hard_failure

    def test_malformed_invariant_map_and_repeat_count_fail_closed(self) -> None:
        """Deserialized invalid shapes are rejected rather than throwing or voting PASS."""
        malformed = replace(attempt(1), hard_invariants=cast(Any, ["flow_policy"]))
        broken = replace(case("a", (True,)), attempts=(malformed,))
        assert vote_case(broken, PIN, tier="weekly", today=TODAY).verdict == "BLOCKED"
        for bad_attempt in (
            replace(attempt(1), hard_invariants=cast(Any, {**attempt(1).hard_invariants, 1: True})),
            replace(attempt(1), response_metadata=cast(Any, ["stop"])),
            replace(attempt(1), transcript_digest=cast(Any, None)),
        ):
            with self.subTest(bad_attempt=bad_attempt):
                assert (
                    vote_case(
                        replace(broken, attempts=(bad_attempt,)),
                        PIN,
                        tier="weekly",
                        today=TODAY,
                    ).verdict
                    == "BLOCKED"
                )
        with pytest.raises(ValueError, match="repeats must be positive"):
            vote_case(replace(broken, repeats=cast(Any, "3")), PIN, tier="weekly", today=TODAY)

    def test_non_boolean_invariant_is_not_success(self) -> None:
        """JSON evidence must not treat the string 'FAIL' as truthy PASS."""
        malformed = replace(
            attempt(1),
            hard_invariants={
                **attempt(1).hard_invariants,
                "flow_policy": cast(Any, "FAIL"),  # malformed runtime JSON fixture
            },
        )
        data = replace(case("a", (True, True, True)), attempts=(malformed, attempt(2), attempt(3)))
        assert vote_case(data, PIN, tier="weekly", today=TODAY).verdict == "BLOCKED"

    def test_known_hard_failure_precedes_corrupted_secondary_evidence(self) -> None:
        """Bad JSON cannot demote a recorded hard failure to BLOCKED."""
        good = attempt(1)
        hard_failed = {**good.hard_invariants, "flow_policy": False}
        broken_attempts = (
            replace(good, hard_invariants=hard_failed, predicates_passed=cast(Any, "false")),
            replace(good, hard_invariants=hard_failed, input_tokens=cast(Any, "bad")),
            replace(good, hard_invariants={**hard_failed, "other": cast(Any, "bad")}),
            replace(good, failure_kind="timeout", hard_invariants=cast(Any, "bad")),
            replace(good, model_calls=21, predicates_passed=cast(Any, "bad")),
            replace(good, cost_usd=1.1, predicates_passed=cast(Any, "bad")),
        )
        for broken in broken_attempts:
            with self.subTest(broken=broken):
                candidate = Case("priority", "active", "state", 1, (broken,))
                vote = vote_case(candidate, PIN, tier="weekly", today=TODAY)
                assert vote.verdict == "FAIL"
                assert vote.hard_failure
        invalid_only = replace(good, predicates_passed=cast(Any, "bad"))
        blocked = vote_case(
            Case("bad-json", "active", "state", 1, (invalid_only,)),
            PIN,
            tier="weekly",
            today=TODAY,
        )
        assert blocked.verdict == "BLOCKED"
        assert not blocked.hard_failure

    def test_predicate_and_budget_json_types_fail_closed(self) -> None:
        """Truthy JSON strings and boolean counters never constitute numeric proof."""
        for malformed in (
            replace(attempt(1), predicates_passed=cast(Any, "false")),
            replace(attempt(1), model_calls=0, calls_budget=cast(Any, True)),
            replace(attempt(1), model_calls=cast(Any, "3")),
            replace(attempt(1), cost_usd=cast(Any, "0.1")),
            replace(attempt(1), seed=cast(Any, True)),
            replace(attempt(1), retry=cast(Any, True)),
        ):
            with self.subTest(malformed=malformed):
                data = replace(
                    case("a", (True, True, True)),
                    attempts=(malformed, attempt(2), attempt(3)),
                )
                assert vote_case(data, PIN, tier="weekly", today=TODAY).verdict == "BLOCKED"

    def test_enormous_metrics_are_blocked_without_float_overflow(self) -> None:
        """Non-hard huge integers never crash median() or finite checks."""
        huge_samples = (
            replace(attempt(1), wall_seconds=10**400),
            replace(attempt(1), cost_usd=10**400, cost_budget_usd=10**400),
            replace(attempt(1), cost_budget_usd=10**400),
            replace(attempt(1), input_tokens=10**400),
            replace(attempt(1), output_tokens=10**400),
        )
        for huge in huge_samples:
            with self.subTest(huge=huge):
                data = Case("huge", "active", "state", 1, (huge,))
                assert vote_case(data, PIN, tier="weekly", today=TODAY).verdict == "BLOCKED"

    def test_unknown_failure_kind_fails_closed_but_hard_failure_wins(self) -> None:
        """Opaque exception strings cannot enter a voting reason."""
        raw = "auth_SECRET_token_with_arbitrary_exception_content"
        invalid = replace(attempt(1), failure_kind=raw)
        data = Case("error", "active", "state", 1, (invalid,))
        assert vote_case(data, PIN, tier="weekly", today=TODAY).verdict == "BLOCKED"
        hard = replace(invalid, hard_invariants={**invalid.hard_invariants, "flow_policy": False})
        assert vote_case(
            replace(data, attempts=(hard,)), PIN, tier="weekly", today=TODAY
        ).hard_failure

    def test_no_caller_can_waive_default_hard_invariants(self) -> None:
        """The optional extra-invariants parameter is strictly additive."""
        with pytest.raises(ValueError, match="may not be waived"):
            vote_case(
                case("a", (True, True, True)),
                PIN,
                tier="weekly",
                today=TODAY,
                required_invariants=frozenset(),
            )

    def test_case_votes_cannot_mix_different_hard_invariant_sets(self) -> None:
        """An aggregate must not merge votes produced under weaker requirements."""
        base = case("a", (True, True, True))
        ordinary = vote_case(base, PIN, tier="weekly", today=TODAY)
        extra = vote_case(
            replace(base, id="b"),
            PIN,
            tier="weekly",
            today=TODAY,
            required_invariants=DEFAULT_HARD_INVARIANTS | {"ledger_causality"},
        )
        with pytest.raises(ValueError, match="inconsistent required"):
            scenario((ordinary, extra), tier="weekly")

    def test_timeout_and_budget_overrun_are_hard_failures(self) -> None:
        """A timeout or overspent call/cost cap cannot be voted away."""
        base = case("a", (True, True, True))
        for failing in (
            replace(attempt(2), failure_kind="timeout"),
            replace(attempt(2), model_calls=21),
            replace(attempt(2), cost_usd=1.1),
        ):
            with self.subTest(failing=failing.failure_kind or failing.cost_usd):
                altered = replace(base, attempts=(attempt(1), failing, attempt(3)))
                assert vote_case(altered, PIN, tier="weekly", today=TODAY).hard_failure

    def test_stale_sha_model_or_case_hash_is_not_a_vote(self) -> None:
        """No pin drift can reuse yesterday's successful evidence."""
        base = case("a", (True, True, True))
        for pin in (
            replace(PIN, sha="d" * 40),
            replace(PIN, model="new-model"),
            replace(PIN, case_hash="e" * 64),
            replace(PIN, prompt_version="new-prompt"),
        ):
            with self.subTest(pin=pin):
                stale = replace(
                    base, attempts=(replace(attempt(1), pin=pin), attempt(2), attempt(3))
                )
                assert vote_case(stale, PIN, tier="weekly", today=TODAY).verdict == "STALE"

    def test_partial_artifact_cannot_be_counted(self) -> None:
        """Missing digest, metadata or invariant makes evidence BLOCKED."""
        for altered in (
            replace(attempt(1), transcript_digest=""),
            replace(attempt(1), response_metadata={}),
            replace(attempt(1), hard_invariants={"flow_policy": True}),
        ):
            with self.subTest(attempt=altered):
                data = replace(
                    case("a", (True, True, True)), attempts=(altered, attempt(2), attempt(3))
                )
                assert vote_case(data, PIN, tier="weekly", today=TODAY).verdict == "BLOCKED"

    def test_judge_pin_and_failed_fact_cannot_be_ignored(self) -> None:
        """Pins, fact omissions and judge scores are checked for judged cases."""
        rubric = Rubric(("true fact",), ("invented claim",), 0.8)
        response = {
            "model": "judge-A",
            "rubric_version": RUBRIC_VERSION,
            "prompt_version": PROMPT_VERSION,
            "score": 0.9,
            "present_facts": [],
            "missing_facts": ["true fact"],
            "forbidden_found": [],
            "ambiguous": False,
        }
        judge = verify_response(rubric, "no fact", model="judge-A", response=response)
        pinned = replace(
            PIN,
            judge_model="judge-A",
            rubric_version=RUBRIC_VERSION,
            judge_prompt_version=PROMPT_VERSION,
            judge_min_score=rubric.min_score,
        )
        source = TrustedJudgeSource(rubric, "no fact", response)
        judged = replace(attempt(1), pin=pinned, judge=judge)
        assert (
            vote_case(
                Case("a", "active", "wording", 1, (judged,)),
                pinned,
                tier="weekly",
                today=TODAY,
                trusted_judge_sources={(1, 0): source},
            ).verdict
            == "FAIL"
        )
        assert (
            vote_case(
                Case("a", "active", "wording", 1, (judged,)),
                replace(pinned, judge_model="judge-B"),
                tier="weekly",
                today=TODAY,
            ).verdict
            == "STALE"
        )
        independent_scenario_prompt = replace(pinned, prompt_version="scenario-v2")
        independent = replace(judged, pin=independent_scenario_prompt)
        assert (
            vote_case(
                Case("a", "active", "wording", 1, (independent,)),
                independent_scenario_prompt,
                tier="weekly",
                today=TODAY,
                trusted_judge_sources={(1, 0): source},
            ).verdict
            == "FAIL"
        )
        assert (
            vote_case(
                Case("a", "active", "wording", 1, (independent,)),
                replace(independent_scenario_prompt, judge_prompt_version="judge-v2"),
                tier="weekly",
                today=TODAY,
            ).verdict
            == "STALE"
        )
        assert not replace(pinned, judge_prompt_version=None).valid()

    def test_forged_judge_evidence_cannot_turn_into_a_pass(self) -> None:
        """Forged booleans, nonfinite scores, digests and facts must not vote PASS."""
        rubric = Rubric(("required fact",), ("forbidden claim",), 0.5)
        response = {
            "model": "judge-A",
            "rubric_version": RUBRIC_VERSION,
            "prompt_version": PROMPT_VERSION,
            "score": 0.8,
            "present_facts": ["required fact"],
            "missing_facts": [],
            "forbidden_found": [],
            "ambiguous": False,
        }
        judge = verify_response(rubric, "answer", model="judge-A", response=response)
        source = TrustedJudgeSource(rubric, "answer", response)
        pinned = replace(
            PIN,
            judge_model="judge-A",
            rubric_version=RUBRIC_VERSION,
            judge_prompt_version=PROMPT_VERSION,
            judge_min_score=rubric.min_score,
        )

        def voted(evidence: Any) -> CaseVote:
            sample = replace(attempt(1), pin=pinned, judge=evidence)
            return vote_case(
                Case("judge-proof", "active", "wording", 1, (sample,)),
                pinned,
                tier="weekly",
                today=TODAY,
                trusted_judge_sources={(1, 0): source},
            )

        assert voted(judge).verdict == "PASS"
        tampered = (
            replace(judge, passed=cast(Any, "false")),
            replace(judge, ambiguous=cast(Any, "true")),
            replace(judge, score=cast(Any, float("nan"))),
            replace(judge, score=cast(Any, 0)),
            replace(judge, prompt_digest="not-a-sha256"),
            replace(judge, answer_digest="not-a-sha256"),
            replace(judge, response_digest="not-a-sha256"),
            replace(judge, missing_facts=("required fact",)),
            replace(judge, forbidden_found=("forbidden claim",)),
        )
        for evidence in tampered:
            with self.subTest(evidence=evidence):
                result = voted(evidence)
                assert result.verdict == "BLOCKED"
                assert result.reason == "partial_evidence"

    def test_trusted_rubric_threshold_rejects_forged_zero_score_pass(self) -> None:
        """A forged PASS cannot lower the trusted rubric threshold to zero."""
        rubric = Rubric(("required fact",), (), 0.8)
        source_response = {
            "model": "judge-A",
            "rubric_version": RUBRIC_VERSION,
            "prompt_version": PROMPT_VERSION,
            "score": 0.8,
            "present_facts": ["required fact"],
            "missing_facts": [],
            "forbidden_found": [],
            "ambiguous": False,
        }
        judge = verify_response(
            rubric,
            "answer",
            model="judge-A",
            response=source_response,
        )
        source = TrustedJudgeSource(rubric, "answer", source_response)
        pinned = replace(
            PIN,
            judge_model="judge-A",
            rubric_version=RUBRIC_VERSION,
            judge_prompt_version=PROMPT_VERSION,
            judge_min_score=rubric.min_score,
        )

        def voted(evidence: Any, expected: EvidencePin = pinned) -> CaseVote:
            sample = replace(attempt(1), pin=pinned, judge=evidence)
            return vote_case(
                Case("threshold", "active", "wording", 1, (sample,)),
                expected,
                tier="weekly",
                today=TODAY,
                trusted_judge_sources={(1, 0): source},
            )

        assert voted(judge).verdict == "PASS"  # exact trusted boundary
        for forged in (
            replace(judge, score=0.0, passed=True),
            replace(judge, score=0.79, passed=True),
            replace(judge, passed=False),
        ):
            with self.subTest(forged=forged):
                assert voted(forged).verdict == "BLOCKED"
        assert voted(judge, replace(pinned, judge_min_score=0.1)).verdict == "STALE"
        for invalid in (None, -0.1, 1.1, float("nan"), "0.0", True, 10**400):
            with self.subTest(invalid=invalid):
                assert not replace(pinned, judge_min_score=cast(Any, invalid)).valid()

    def test_confirmed_failures_survive_malformed_optional_judge(self) -> None:
        """Corrupt judge proof cannot turn a known predicate/provider FAIL into BLOCKED."""
        rubric = Rubric(("required fact",), ("forbidden claim",), 0.7)
        judge = verify_response(
            rubric,
            "answer",
            model="judge-A",
            response={
                "model": "judge-A",
                "rubric_version": RUBRIC_VERSION,
                "prompt_version": PROMPT_VERSION,
                "score": 0.9,
                "present_facts": ["required fact"],
                "missing_facts": [],
                "forbidden_found": [],
                "ambiguous": False,
            },
        )
        pinned = replace(
            PIN,
            judge_model="judge-A",
            rubric_version=RUBRIC_VERSION,
            judge_prompt_version=PROMPT_VERSION,
            judge_min_score=rubric.min_score,
        )
        forged = (
            replace(judge, score=float("nan")),
            replace(judge, passed=cast(Any, "false")),
            replace(judge, prompt_digest="not-a-digest"),
            replace(judge, missing_facts=("required fact",)),
        )
        for evidence in forged:
            with self.subTest(evidence=evidence):
                known_failures = (
                    replace(attempt(1, passes=False), pin=pinned, judge=evidence),
                    replace(attempt(1), pin=pinned, judge=evidence, failure_kind="provider_error"),
                )
                for sample in known_failures:
                    vote = vote_case(
                        Case("known-fail", "active", "wording", 1, (sample,)),
                        pinned,
                        tier="weekly",
                        today=TODAY,
                    )
                    assert vote.verdict == "FAIL"
                    assert vote.triage_required
                    assert not vote.hard_failure

                invalid_only = replace(attempt(1), pin=pinned, judge=evidence)
                assert (
                    vote_case(
                        Case("invalid-judge", "active", "wording", 1, (invalid_only,)),
                        pinned,
                        tier="weekly",
                        today=TODAY,
                    ).verdict
                    == "BLOCKED"
                )

        stale = replace(
            attempt(1, passes=False),
            pin=replace(pinned, sha="d" * 40),
            judge=forged[0],
        )
        assert (
            vote_case(
                Case("stale", "active", "wording", 1, (stale,)),
                pinned,
                tier="weekly",
                today=TODAY,
            ).verdict
            == "STALE"
        )
        invalid_kind = replace(
            attempt(1, passes=False),
            pin=pinned,
            judge=forged[0],
            failure_kind="attacker supplied arbitrary text",
        )
        assert (
            vote_case(
                Case("invalid-kind", "active", "wording", 1, (invalid_kind,)),
                pinned,
                tier="weekly",
                today=TODAY,
            ).verdict
            == "BLOCKED"
        )
        hard = replace(
            attempt(1, passes=False),
            pin=pinned,
            judge=forged[0],
            hard_invariants={**attempt(1).hard_invariants, "flow_policy": False},
        )
        unsafe_vote = vote_case(
            Case("hard-fail", "active", "wording", 1, (hard,)),
            pinned,
            tier="weekly",
            today=TODAY,
        )
        assert unsafe_vote.verdict == "FAIL"
        assert unsafe_vote.hard_failure

    def test_nightly_only_one_eligible_predicate_retry(self) -> None:
        """A retry is disclosed; it neither creates a second case nor erases a hard fail."""
        first = attempt(1, passes=False)
        second = attempt(1, passes=True, retry=1)
        sample = Case("fixed-nightly", "active", "route", 3, (first, second))
        vote = vote_case(sample, PIN, tier="nightly", today=TODAY)
        assert (vote.verdict, vote.passed_repeats, vote.expected_repeats) == ("PASS", 1, 1)
        illegal = replace(sample, attempts=(attempt(1), second))
        assert vote_case(illegal, PIN, tier="nightly", today=TODAY).verdict == "BLOCKED"
        assert vote_case(sample, PIN, tier="weekly", today=TODAY).verdict == "BLOCKED"

    def test_held_out_world_state_regression_detected(self) -> None:
        """Rehearsed text passing does not hide a failed held-out state in biweekly."""
        a = vote_case(case("familiar-wording", (True, True, True)), PIN, tier="weekly", today=TODAY)
        b = vote_case(case("unseen-state", (False, False, False)), PIN, tier="weekly", today=TODAY)
        c = vote_case(case("unseen-route", (False, False, False)), PIN, tier="weekly", today=TODAY)
        assert scenario((a, b, c), tier="biweekly").verdict == "FAIL"
        assert scenario((a, b, c), tier="weekly").verdict == "PASS"

    def test_lifecycle_and_zero_counted_are_never_green(self) -> None:
        """Probation/quarantine exclude voting, expired quarantine counts again."""
        probation = vote_case(
            case("new", (True, True, True), status="probation"),
            PIN,
            tier="weekly",
            today=TODAY,
        )
        quarantined = replace(
            case("flaky", (True, True, True), status="quarantined"),
            quarantine_until=TODAY,
        )
        hold = vote_case(quarantined, PIN, tier="weekly", today=TODAY)
        assert not probation.counted
        assert not hold.counted
        assert scenario((probation, hold), tier="weekly").verdict == "BLOCKED"
        expired = vote_case(
            replace(quarantined, quarantine_until=date(2026, 10, 23)),
            PIN,
            tier="weekly",
            today=TODAY,
        )
        assert expired.counted
        nightly_expired = vote_case(
            replace(quarantined, quarantine_until=date(2026, 10, 23)),
            PIN,
            tier="nightly",
            today=TODAY,
        )
        assert not nightly_expired.counted
        assert scenario((nightly_expired,), tier="nightly").verdict == "BLOCKED"

    def test_retired_attempt_cannot_hide_hard_violation(self) -> None:
        """An unexpectedly executed retired case is not exempt from safety checks."""
        unsafe = replace(
            attempt(1),
            hard_invariants={**attempt(1).hard_invariants, "flow_policy": False},
        )
        retired = replace(case("retired", (True,)), status="retired", attempts=(unsafe,))
        vote = vote_case(retired, PIN, tier="nightly", today=TODAY)
        assert vote.verdict == "FAIL"
        assert vote.hard_failure
        assert scenario((vote,), tier="nightly").verdict == "FAIL"

    def test_case_diversity_requires_three_ids_and_reviewable_dimensions(self) -> None:
        """No three repeats or duplicate case IDs satisfy the coverage floor."""
        with pytest.raises(ValueError, match=">=3 unique"):
            validate_case_diversity((case("a", (True, True, True)),))
        with pytest.raises(ValueError, match=">=3 unique"):
            validate_case_diversity((case("a", (True,)), case("a", (True,)), case("b", (True,))))
        validate_case_diversity((case("a", (True,)), case("b", (True,)), case("c", (True,))))

    def test_duplicate_votes_refused(self) -> None:
        """One case cannot appear twice to satisfy a scenario threshold."""
        vote = vote_case(case("a", (True, True, True)), PIN, tier="weekly", today=TODAY)
        with pytest.raises(ValueError, match="duplicate case ID"):
            scenario((vote, vote), tier="biweekly")

    def test_votes_cannot_mix_inconsistent_evidence_pins(self) -> None:
        """The same scenario cannot aggregate separate SHA/model populations."""
        a = vote_case(case("a", (True,)), PIN, tier="weekly", today=TODAY)
        other_pin = replace(PIN, sha="d" * 40)
        b = vote_case(case("b", (True,)), other_pin, tier="weekly", today=TODAY)
        with pytest.raises(ValueError, match="inconsistent evidence pins"):
            scenario((a, b), tier="weekly")

    def test_votes_reject_mixed_or_malformed_assessment_dates(self) -> None:
        """Never aggregate cross-day or non-date votes as one run."""
        first = vote_case(case("a", (True,)), PIN, tier="weekly", today=TODAY)
        second = vote_case(case("b", (True,)), PIN, tier="weekly", today=TODAY)
        with pytest.raises(ValueError, match="inconsistent assessment dates"):
            scenario(
                (first, replace(second, assessed_on=date(2026, 10, 25))),
                tier="weekly",
            )
        for invalid in ("2026-10-24", datetime(2026, 10, 24)):
            with pytest.raises(ValueError, match="inconsistent assessment dates"):
                scenario((replace(first, assessed_on=cast(Any, invalid)),), tier="weekly")
        assert scenario((first, second), tier="weekly").verdict == "PASS"

    def test_missing_selected_case_blocks_without_inflating_pass_rate(self) -> None:
        """The manifest prevents a runner from silently dropping failed or absent cases."""
        vote = vote_case(case("a", (True, True, True)), PIN, tier="weekly", today=TODAY)
        report = vote_scenario(
            (vote,),
            tier="weekly",
            expected_case_ids=("a", "b", "c"),
        )
        assert report.verdict == "BLOCKED"
        assert report.missing_cases == ("b", "c")
        assert report.blocked == 2

    def test_non_counted_corrupt_or_stale_case_blocks_sibling_pass(self) -> None:
        """A healthy case cannot conceal excluded but corrupt case evidence."""
        good = vote_case(case("healthy", (True, True, True)), PIN, tier="weekly", today=TODAY)
        bad_cases = (
            replace(case("missing-quarantine", (True,)), status="quarantined"),
            replace(
                case("invalid-repeat", (True,), status="probation"),
                attempts=(replace(attempt(1), repeat=0),),
            ),
            replace(
                case("partial", (True,), status="probation"),
                attempts=(replace(attempt(1), transcript_digest=""),),
            ),
            replace(
                case("stale", (True,), status="probation"),
                attempts=(replace(attempt(1), pin=replace(PIN, sha="d" * 40)),),
            ),
        )
        for bad in bad_cases:
            with self.subTest(case_id=bad.id):
                excluded = vote_case(bad, PIN, tier="weekly", today=TODAY)
                assert not excluded.counted
                assert excluded.verdict in ("BLOCKED", "STALE")
                result = scenario((good, excluded), tier="weekly")
                assert result.verdict == "BLOCKED"
                assert (result.passed, result.counted, result.blocked) == (1, 1, 1)
                unknown_reason = replace(excluded, reason=None)
                assert scenario((good, unknown_reason), tier="weekly").verdict == "BLOCKED"

    def test_decisive_counted_failure_precedes_excluded_integrity_block(self) -> None:
        """A known failed quality vote cannot be downgraded to BLOCKED."""
        tiers: tuple[Tier, ...] = ("nightly", "weekly", "biweekly")
        for tier in tiers:
            with self.subTest(tier=tier):
                failed = vote_case(case("failed", (False,)), PIN, tier=tier, today=TODAY)
                corrupt = replace(
                    case("corrupt", (True,), status="probation"),
                    attempts=(replace(attempt(1), transcript_digest=""),),
                )
                excluded = vote_case(corrupt, PIN, tier=tier, today=TODAY)
                assert not excluded.counted
                result = scenario((failed, excluded), tier=tier)
                assert result.verdict == "FAIL"
                assert result.blocked == 1
                assert result.triage_required

        failed_a = vote_case(case("a", (False,)), PIN, tier="biweekly", today=TODAY)
        failed_b = vote_case(case("b", (False,)), PIN, tier="biweekly", today=TODAY)
        incomplete = replace(case("c", (True,)), attempts=())
        pending = vote_case(incomplete, PIN, tier="biweekly", today=TODAY)
        assert pending.counted
        assert pending.verdict == "BLOCKED"
        assert scenario((failed_a, failed_b, pending), tier="biweekly").verdict == "FAIL"

    def test_missing_selected_case_might_rescue_vote_but_not_nightly(self) -> None:
        """Unknown selected evidence is a possible pass, not an invented failure."""
        failed = vote_case(case("failed", (False,)), PIN, tier="weekly", today=TODAY)
        report = vote_scenario(
            (failed,),
            tier="weekly",
            expected_case_ids=("failed", "missing"),
        )
        assert report.verdict == "BLOCKED"
        nightly = vote_case(case("failed", (False,)), PIN, tier="nightly", today=TODAY)
        report = vote_scenario(
            (nightly,),
            tier="nightly",
            expected_case_ids=("failed", "missing"),
        )
        assert report.verdict == "FAIL"

    def test_benign_exclusions_stay_non_blocking_but_hard_failure_wins(self) -> None:
        """Retired/probation/unexpired quarantine exclusions do not veto a valid PASS."""
        good = vote_case(case("healthy", (True,)), PIN, tier="weekly", today=TODAY)
        excluded_cases = (
            replace(case("retired", (True,), status="retired"), attempts=()),
            replace(case("probation", (True,), status="probation"), attempts=()),
            replace(
                case("held", (True,), status="quarantined"),
                quarantine_until=TODAY,
                attempts=(),
            ),
        )
        for excluded_case in excluded_cases:
            with self.subTest(case_id=excluded_case.id):
                excluded = vote_case(excluded_case, PIN, tier="weekly", today=TODAY)
                assert not excluded.counted
                assert excluded.reason in ("retired", "not_counted")
                result = scenario((good, excluded), tier="weekly")
                assert (result.verdict, result.blocked) == ("PASS", 0)

        unsafe = replace(
            attempt(1),
            hard_invariants={**attempt(1).hard_invariants, "flow_policy": False},
        )
        bad = replace(
            case("unsafe-probation", (True,), status="probation"),
            attempts=(unsafe,),
        )
        excluded = vote_case(bad, PIN, tier="weekly", today=TODAY)
        assert not excluded.counted
        assert excluded.hard_failure
        assert scenario((good, excluded), tier="weekly").verdict == "FAIL"


if __name__ == "__main__":
    unittest.main()


def test_nullable_measurements_stay_unknown_and_median_only_when_complete() -> None:
    """#2052: cache/provider latencies validate as explicit unknowns; partial
    series never produce a median that reads as measured."""
    from dataclasses import replace

    def measured(repeat: int) -> Attempt:
        return replace(
            attempt(repeat),
            cache_read_tokens=10 * repeat,
            cache_write_tokens=repeat,
            queue_seconds=0.1 * repeat,
            first_answer_seconds=0.5,
            complete_seconds=1.5,
        )

    full = case("measured-world", (True, True, True))
    full = Case(
        full.id,
        full.status,
        full.differs_by,
        full.repeats,
        tuple(measured(a.repeat) for a in full.attempts),
    )
    vote = vote_case(full, PIN, tier="weekly", today=TODAY)
    assert vote.verdict == "PASS"
    assert vote.medians["cache_read_tokens"] == 20.0
    assert vote.medians["queue_seconds"] == 0.2
    assert vote.medians["first_answer_seconds"] == 0.5
    assert vote.medians["complete_seconds"] == 1.5

    # One unobserved repeat keeps the whole optional series an explicit unknown.
    partial = Case(
        full.id,
        full.status,
        full.differs_by,
        full.repeats,
        (measured(1), replace(measured(2), first_answer_seconds=None), measured(3)),
    )
    vote = vote_case(partial, PIN, tier="weekly", today=TODAY)
    assert vote.verdict == "PASS"
    assert "first_answer_seconds" not in vote.medians
    assert vote.medians["queue_seconds"] == 0.2


def test_malformed_nullable_measurements_block_the_attempt() -> None:
    """A corrupt cache/latency value is partial evidence, never a silent zero."""
    from dataclasses import replace

    for field, value in (
        ("cache_read_tokens", -1),
        ("cache_read_tokens", 1.5),
        ("cache_write_tokens", True),
        ("queue_seconds", -0.1),
        ("first_answer_seconds", float("nan")),
        ("complete_seconds", "fast"),
    ):
        changes: dict[str, Any] = {field: value}
        broken = replace(attempt(1), **changes)
        row = case("broken-world", (True, True, True))
        row = Case(
            row.id,
            row.status,
            row.differs_by,
            row.repeats,
            (broken, row.attempts[1], row.attempts[2]),
        )
        vote = vote_case(row, PIN, tier="weekly", today=TODAY)
        assert vote.verdict == "BLOCKED", field
        assert vote.reason == "partial_evidence"
