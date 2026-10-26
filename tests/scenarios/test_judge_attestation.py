"""Strict zero-network proof that JudgeEvidence is not its own trust anchor (#1286)."""

import json
import socket
import urllib.request
from dataclasses import replace
from typing import NoReturn

import pytest

from tests.scenarios.judge import (
    PROMPT_VERSION,
    RUBRIC_VERSION,
    JudgeEvidence,
    Rubric,
    TrustedJudgeSource,
    verify_response,
)
from tests.scenarios.report import render_scenario
from tests.scenarios.test_vote import PIN, TODAY, attempt
from tests.scenarios.vote import (
    DEFAULT_HARD_INVARIANTS,
    Case,
    EvidencePin,
    vote_case,
    vote_scenario,
)


def _receipt(
    score: float = 0.9,
) -> tuple[EvidencePin, JudgeEvidence, TrustedJudgeSource]:
    """Simulate an authorized runner holding a response independently of the vote."""
    rubric = Rubric(("required fact",), ("forbidden claim",), 0.8)
    response = {
        "model": "judge-A",
        "rubric_version": RUBRIC_VERSION,
        "prompt_version": PROMPT_VERSION,
        "score": score,
        "present_facts": ["required fact"],
        "missing_facts": [],
        "forbidden_found": [],
        "ambiguous": False,
    }
    source = TrustedJudgeSource(rubric, "PRIVATE-ANSWER-DO-NOT-LOG", response)
    evidence = verify_response(rubric, source.answer, model="judge-A", response=response)
    pin = replace(
        PIN,
        judge_model="judge-A",
        rubric_version=RUBRIC_VERSION,
        judge_prompt_version=PROMPT_VERSION,
        judge_min_score=rubric.min_score,
    )
    return pin, evidence, source


def _case(judge: JudgeEvidence, pin: EvidencePin, *, repeats: int = 1) -> Case:
    """Make repeat attempts without implying separate voting cases."""
    return Case(
        "case-a",
        "active",
        "wording",
        repeats,
        tuple(replace(attempt(n), pin=pin, judge=judge) for n in range(1, repeats + 1)),
    )


def test_trusted_source_required_for_success_and_auditable_report() -> None:
    """Even an authentic-looking digest cannot independently establish a PASS."""
    pin, judge, source = _receipt()
    original = _case(judge, pin)
    assert vote_case(original, pin, tier="weekly", today=TODAY).verdict == "BLOCKED"
    with_source = {(1, 0): source}
    vote = vote_case(original, pin, tier="weekly", today=TODAY, trusted_judge_sources=with_source)
    assert vote.verdict == "PASS"
    summary = vote_scenario((vote,), tier="weekly", expected_case_ids=("case-a",))
    with pytest.raises(ValueError, match="case vote differs"):
        render_scenario(
            summary,
            (original,),
            pin,
            run_id="untrusted",
            expected_case_ids=("case-a",),
            required_invariants=DEFAULT_HARD_INVARIANTS,
            assessed_on=TODAY,
            tier="weekly",
        )
    report = render_scenario(
        summary,
        (original,),
        pin,
        run_id="trusted",
        expected_case_ids=("case-a",),
        required_invariants=DEFAULT_HARD_INVARIANTS,
        assessed_on=TODAY,
        tier="weekly",
        trusted_judge_sources={"case-a": with_source},
    )
    assert report["verdict"] == "PASS"
    assert report["cases"][0]["attempts"][0]["judge"]["response_digest"] == judge.response_digest
    serialized = json.dumps(report, allow_nan=False)
    assert "PRIVATE-ANSWER-DO-NOT-LOG" not in serialized
    assert "present_facts" not in serialized


def test_forged_high_score_and_digest_do_not_change_genuine_failure() -> None:
    """A self-consistent fabricated PASS fails against the real raw judge response."""
    pin, failed, source = _receipt(0.25)
    original = _case(failed, pin)
    assert vote_case(original, pin, tier="weekly", today=TODAY).verdict == "BLOCKED"
    verified = vote_case(
        original, pin, tier="weekly", today=TODAY, trusted_judge_sources={(1, 0): source}
    )
    assert verified.verdict == "FAIL"
    assert verified.triage_required
    high_response = dict(source.response)
    high_response["score"] = 1.0
    fabricated = verify_response(
        source.rubric, source.answer, model="judge-A", response=high_response
    )
    assert fabricated.passed
    for injected in (
        replace(failed, score=1.0, passed=True),
        fabricated,
        replace(fabricated, response_digest=failed.response_digest),
        replace(fabricated, answer_digest="f" * 64),
    ):
        changed = _case(injected, pin)
        result = vote_case(
            changed,
            pin,
            tier="weekly",
            today=TODAY,
            trusted_judge_sources={(1, 0): source},
        )
        assert result.verdict == "BLOCKED"
        assert result.reason == "partial_evidence"

    # Independently proven failures keep their precedence over corrupt judge data.
    predicate = replace(
        original, attempts=(replace(original.attempts[0], predicates_passed=False),)
    )
    assert vote_case(predicate, pin, tier="weekly", today=TODAY).verdict == "FAIL"
    provider = replace(
        original, attempts=(replace(original.attempts[0], failure_kind="provider_error"),)
    )
    assert vote_case(provider, pin, tier="weekly", today=TODAY).verdict == "FAIL"
    hard = replace(
        original,
        attempts=(
            replace(
                original.attempts[0],
                hard_invariants={**original.attempts[0].hard_invariants, "flow_policy": False},
            ),
        ),
    )
    hard_vote = vote_case(hard, pin, tier="weekly", today=TODAY)
    assert hard_vote.verdict == "FAIL"
    assert hard_vote.hard_failure


def test_repeat_receipts_are_independent_and_never_three_case_votes() -> None:
    """Repeat sources cannot be borrowed from a sibling repeat or scenario."""
    pin, passed, source = _receipt()
    original = _case(passed, pin, repeats=3)
    full_sources = {(1, 0): source, (2, 0): source, (3, 0): source}
    vote = vote_case(original, pin, tier="weekly", today=TODAY, trusted_judge_sources=full_sources)
    assert vote.verdict == "PASS"
    assert vote.passed_repeats == 3
    scenario = vote_scenario((vote,), tier="weekly", expected_case_ids=("case-a",))
    assert (scenario.passed, scenario.counted) == (1, 1)
    missing = vote_case(
        original,
        pin,
        tier="weekly",
        today=TODAY,
        trusted_judge_sources={(1, 0): source, (2, 0): source},
    )
    assert missing.verdict == "BLOCKED"
    assert (
        vote_case(
            original,
            pin,
            tier="weekly",
            today=TODAY,
            trusted_judge_sources={(1, 0): source, (2, 0): source, (4, 0): source},
        ).verdict
        == "BLOCKED"
    )


def test_changed_answer_rubric_or_model_cannot_reuse_source() -> None:
    """The raw answer and rubric are independently part of the digest evidence."""
    pin, judge, source = _receipt()
    for other in (
        replace(source, answer="another answer"),
        replace(source, rubric=Rubric(("required fact",), (), 0.9)),
        replace(source, response={**source.response, "score": 0.1}),
        replace(source, response={**source.response, "model": "judge-B"}),
    ):
        result = vote_case(
            _case(judge, pin),
            pin,
            tier="weekly",
            today=TODAY,
            trusted_judge_sources={(1, 0): other},
        )
        assert result.verdict == "BLOCKED"


def test_trusted_verifier_never_uses_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """CI synthetic judge proof cannot touch sockets, HTTP or a model client."""

    def forbidden(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("network reached")

    with monkeypatch.context() as patch:
        patch.setattr(socket, "socket", forbidden)
        patch.setattr(socket, "create_connection", forbidden)
        patch.setattr(urllib.request, "urlopen", forbidden)
        pin, judge, source = _receipt()
        assert (
            vote_case(
                _case(judge, pin),
                pin,
                tier="weekly",
                today=TODAY,
                trusted_judge_sources={(1, 0): source},
            ).verdict
            == "PASS"
        )
