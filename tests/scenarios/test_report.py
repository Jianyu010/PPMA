"""Offline audit-report and human-triage evidence regressions (#1286)."""

import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import date, datetime, timedelta
from typing import Any, cast

import pytest

from tests.scenarios.judge import (
    PROMPT_VERSION,
    RUBRIC_VERSION,
    Rubric,
    TrustedJudgeSource,
    verify_response,
)
from tests.scenarios.report import (
    TriageRecord,
    triage_templates,
    validate_triage,
)
from tests.scenarios.report import (
    render_scenario as render_trusted_scenario,
)
from tests.scenarios.test_vote import PIN, TODAY, attempt, case
from tests.scenarios.vote import (
    DEFAULT_HARD_INVARIANTS,
    Case,
    EvidencePin,
    ScenarioVote,
    Tier,
    vote_case,
    vote_scenario,
)


def render_scenario(
    result: ScenarioVote,
    cases: Sequence[Case],
    expected_pin: EvidencePin,
    *,
    run_id: str,
    expected_case_ids: Sequence[str] | None = None,
    required_invariants: frozenset[str] = DEFAULT_HARD_INVARIANTS,
    assessed_on: date = TODAY,
    tier: Tier | None = None,
    trusted_judge_sources: Mapping[str, Mapping[tuple[int, int], TrustedJudgeSource]] | None = None,
    case_pins: Mapping[str, EvidencePin] | None = None,
    environment_digest: str | None = None,
    environment_drift: bool = False,
) -> dict[str, Any]:
    """Tests supply trusted runner inputs; default tier only for existing fixtures."""
    manifest = tuple(case.id for case in cases) if expected_case_ids is None else expected_case_ids
    return render_trusted_scenario(
        result,
        cases,
        expected_pin,
        run_id=run_id,
        expected_case_ids=manifest,
        required_invariants=required_invariants,
        assessed_on=assessed_on,
        tier=result.tier if tier is None else tier,
        trusted_judge_sources=trusted_judge_sources,
        case_pins=case_pins,
        environment_digest=environment_digest,
        environment_drift=environment_drift,
    )


def test_report_records_every_repeat_and_discloses_denominator() -> None:
    """A single case vote still exposes three attempts and median usage."""
    original = case("held-out-world", (True, False, True))
    vote = vote_case(original, PIN, tier="weekly", today=TODAY)
    summary = vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,))
    report = render_scenario(summary, (original,), PIN, run_id="weekly-2026-10-24")
    assert report["vote"]["passed"] == 1
    assert report["vote"]["counted"] == 1
    assert report["cases"][0]["passed_repeats"] == 2
    assert len(report["cases"][0]["attempts"]) == 3
    assert report["cases"][0]["medians"]["input_tokens"] == 200
    assert report["cases"][0]["attempts"][0]["pin"]["sha"] == PIN.sha
    assert report["cases"][0]["attempts"][0]["transcript_digest"] == "c" * 64
    assert "Tennis with Sam" not in json.dumps(report)


def test_report_exposes_missing_cases_and_empty_denominator() -> None:
    """A missing selected case cannot disappear from the serialized vote."""
    original = case("only-present", (True, True, True))
    vote = vote_case(original, PIN, tier="biweekly", today=TODAY)
    summary = vote_scenario(
        (vote,), tier="biweekly", expected_case_ids=(original.id, "absent-case")
    )
    report = render_scenario(
        summary,
        (original,),
        PIN,
        run_id="two-cases",
        expected_case_ids=(original.id, "absent-case"),
    )
    assert report["verdict"] == "BLOCKED"
    assert report["vote"]["missing_cases"] == ["absent-case"]
    assert report["vote"]["blocked"] == 1


def test_scenario_specific_hard_invariants_are_pinned_in_report() -> None:
    """Extra required ledger checks cannot show PASS in the audit if unreported."""
    original = case("held-out-ledger", (True, True, True))
    strict = DEFAULT_HARD_INVARIANTS | {"ledger_causality"}
    vote = vote_case(original, PIN, tier="weekly", today=TODAY, required_invariants=strict)
    assert vote.verdict == "BLOCKED"
    summary = vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,))
    report = render_scenario(
        summary,
        (original,),
        PIN,
        run_id="extra-invariant",
        required_invariants=strict,
    )
    assert report["verdict"] == "BLOCKED"
    assert "ledger_causality" in report["required_hard_invariants"]
    assert all(item["verdict"] == "BLOCKED" for item in report["cases"][0]["attempts"])

    valid = replace(
        original,
        attempts=tuple(
            replace(item, hard_invariants={**item.hard_invariants, "ledger_causality": True})
            for item in original.attempts
        ),
    )
    valid_vote = vote_case(valid, PIN, tier="weekly", today=TODAY, required_invariants=strict)
    valid_summary = vote_scenario((valid_vote,), tier="weekly", expected_case_ids=(valid.id,))
    valid_report = render_scenario(
        valid_summary,
        (valid,),
        PIN,
        run_id="extra-invariant-ok",
        required_invariants=strict,
    )
    assert valid_report["verdict"] == "PASS"
    assert all(item["verdict"] == "PASS" for item in valid_report["cases"][0]["attempts"])
    assert all(
        item["hard_invariants"]["ledger_causality"] is True
        for item in valid_report["cases"][0]["attempts"]
    )

    with pytest.raises(ValueError, match="disagree on required"):
        render_scenario(
            replace(valid_summary, required_invariants=DEFAULT_HARD_INVARIANTS),
            (valid,),
            PIN,
            run_id="tampered-requirements",
            required_invariants=strict,
        )


def test_unsafe_response_metadata_never_leaks_into_report() -> None:
    """Unrecognized metadata blocks proof and the report omits its value."""
    unsafe = replace(
        attempt(1), response_metadata={"finish_reason": "stop", "authorization": "SECRET-TOKEN"}
    )
    original = replace(case("a", (True,)), attempts=(unsafe,))
    vote = vote_case(original, PIN, tier="weekly", today=TODAY)
    assert vote.verdict == "BLOCKED"
    report = render_scenario(
        vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,)),
        (original,),
        PIN,
        run_id="unsafe-metadata",
    )
    assert "SECRET-TOKEN" not in json.dumps(report)
    assert report["cases"][0]["attempts"][0]["response_metadata"] == {"finish_reason": "stop"}


def test_nonfinite_metrics_refuse_serialization() -> None:
    """A malformed metric remains BLOCKED but the audit is still produced."""
    invalid = replace(attempt(1), wall_seconds=float("nan"))
    original = replace(case("a", (True,)), attempts=(invalid,))
    vote = vote_case(original, PIN, tier="weekly", today=TODAY)
    assert vote.verdict == "BLOCKED"
    report = render_scenario(
        vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,)),
        (original,),
        PIN,
        run_id="nan-metric",
    )
    assert report["verdict"] == "BLOCKED"
    assert report["cases"][0]["attempts"][0]["metrics"]["wall_seconds"] is None
    assert "NaN" not in json.dumps(report, allow_nan=False)


def test_malformed_attempt_shapes_are_redacted_and_auditable() -> None:
    """Every invalid JSON field is reported, never allowed to abort run.json."""
    base = attempt(1)
    malformed = (
        replace(base, response_metadata=cast(Any, ["SECRET-METADATA"])),
        replace(base, hard_invariants=cast(Any, ["SECRET-INVARIANT"])),
        replace(base, pin=cast(Any, {"secret": "SECRET-PIN"})),
        replace(base, transcript_digest=cast(Any, {"secret": "SECRET-DIGEST"})),
        replace(base, input_tokens=cast(Any, "SECRET-TOKENS")),
        replace(base, seed=cast(Any, {"secret": "SECRET-SEED"})),
    )
    for invalid in malformed:
        original = replace(case("malformed", (True,)), attempts=(invalid,))
        vote = vote_case(original, PIN, tier="weekly", today=TODAY)
        assert vote.verdict in ("BLOCKED", "STALE")
        report = render_scenario(
            vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,)),
            (original,),
            PIN,
            run_id="malformed",
        )
        rendered = json.dumps(report, allow_nan=False)
        assert "SECRET-" not in rendered
        assert report["verdict"] == "BLOCKED"
        assert report["cases"][0]["attempts"][0]["verdict"] in ("BLOCKED", "STALE")


def test_corrupt_attempt_judge_min_score_pin_cannot_abort_or_leak_json() -> None:
    """A stale, forged numeric pin cannot crash or leak into the report."""
    trusted = replace(
        PIN,
        judge_model="judge-A",
        rubric_version="1.0.0",
        judge_prompt_version="1.0.0",
        judge_min_score=0.8,
    )
    malformed = (
        float("nan"),
        float("inf"),
        float("-inf"),
        "SECRET-PIN",
        {"secret": "SECRET-PIN"},
        datetime(2026, 10, 26),
        10**400,
    )
    for value in malformed:
        forged = replace(trusted, judge_min_score=cast(Any, value))
        original = replace(
            case("judge-pin", (True,)),
            attempts=(replace(attempt(1), pin=forged),),
        )
        case_vote = vote_case(original, trusted, tier="weekly", today=TODAY)
        assert case_vote.verdict == "STALE"
        summary = vote_scenario((case_vote,), tier="weekly", expected_case_ids=(original.id,))
        report = render_scenario(summary, (original,), trusted, run_id="corrupt-judge-threshold")
        audit = report["cases"][0]["attempts"][0]
        assert report["verdict"] == "BLOCKED"
        assert audit["verdict"] == "STALE"
        assert audit["pin"] is None
        assert "SECRET-PIN" not in json.dumps(report, allow_nan=False)

    # Valid pins remain available for audit, even if judge evidence is missing.
    original = replace(
        case("valid-pin", (True,)),
        attempts=(replace(attempt(1), pin=trusted),),
    )
    case_vote = vote_case(original, trusted, tier="weekly", today=TODAY)
    report = render_scenario(
        vote_scenario((case_vote,), tier="weekly", expected_case_ids=(original.id,)),
        (original,),
        trusted,
        run_id="trusted-pin",
    )
    assert report["cases"][0]["attempts"][0]["pin"]["judge_min_score"] == 0.8


def test_tampered_judge_dataclass_is_blocked_and_redacted() -> None:
    """A forged PASS cannot leak untrusted judge fact text into run.json."""
    rubric = Rubric(("required fact",), (), 0.5)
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
    forged = replace(judge, missing_facts=("SECRET-UNTRUSTED-JUDGE-TEXT",))
    pinned = replace(
        PIN,
        judge_model="judge-A",
        rubric_version=RUBRIC_VERSION,
        judge_prompt_version=PROMPT_VERSION,
        judge_min_score=rubric.min_score,
    )
    original = replace(
        case("judge", (True,)),
        attempts=(replace(attempt(1), pin=pinned, judge=forged),),
    )
    vote = vote_case(original, pinned, tier="weekly", today=TODAY)
    assert vote.verdict == "BLOCKED"
    report = render_scenario(
        vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,)),
        (original,),
        pinned,
        run_id="tampered-judge",
    )
    assert report["cases"][0]["attempts"][0]["judge"] is None
    assert "SECRET-UNTRUSTED" not in json.dumps(report, allow_nan=False)


def test_failed_judge_fact_text_redacted_and_bad_pin_types_blocked() -> None:
    """A failed judge cannot leak facts or crash a JSON audit on bad pin types."""
    rubric = Rubric(("required fact",), ("SECRET-JUDGE-TEXT",), 0.5)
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
    pinned = replace(
        PIN,
        judge_model="judge-A",
        rubric_version=RUBRIC_VERSION,
        judge_prompt_version=PROMPT_VERSION,
        judge_min_score=rubric.min_score,
    )

    def audit(
        evidence: Any, source: TrustedJudgeSource | None = None
    ) -> tuple[str, dict[str, Any]]:
        original = replace(
            case("judge", (True,)),
            attempts=(replace(attempt(1), pin=pinned, judge=evidence),),
        )
        source_map = {(1, 0): source} if source is not None else None
        vote = vote_case(
            original, pinned, tier="weekly", today=TODAY, trusted_judge_sources=source_map
        )
        summary = vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,))
        report = render_scenario(
            summary,
            (original,),
            pinned,
            run_id="judge-redaction",
            trusted_judge_sources={"judge": source_map} if source_map is not None else None,
        )
        json.dumps(report, allow_nan=False)
        return vote.verdict, report["cases"][0]["attempts"][0]

    # Tampered failures without original source are BLOCKED, never trusted judge FAIL.
    for field in ("missing_facts", "forbidden_found"):
        if field == "missing_facts":
            forged = replace(judge, passed=False, missing_facts=("SECRET-JUDGE-TEXT",))
        else:
            forged = replace(judge, passed=False, forbidden_found=("SECRET-JUDGE-TEXT",))
        verdict, row = audit(forged)
        assert verdict == "BLOCKED"
        assert row["judge"] is None
        assert "SECRET-JUDGE-TEXT" not in json.dumps(row, allow_nan=False)

    # Authenticated negative judge receipts still count FAIL; no raw facts are logged.
    for field in ("missing_facts", "forbidden_found"):
        negative_response = dict(response)
        if field == "missing_facts":
            negative_response["present_facts"] = []
            negative_response["missing_facts"] = ["required fact"]
        else:
            negative_response["forbidden_found"] = ["SECRET-JUDGE-TEXT"]
        verified = verify_response(rubric, "answer", model="judge-A", response=negative_response)
        source = TrustedJudgeSource(rubric, "answer", negative_response)
        verdict, row = audit(verified, source)
        assert verdict == "FAIL"
        assert row["judge"][f"{field}_count"] == 1
        assert field not in row["judge"]
        assert "SECRET-JUDGE-TEXT" not in json.dumps(row, allow_nan=False)

    for field in ("model", "rubric_version", "prompt_version"):
        malformed = replace(judge, **{field: cast(Any, datetime(2026, 10, 26))})
        verdict, row = audit(malformed)
        assert verdict == "BLOCKED"
        assert row["judge"] is None


def test_malformed_judge_object_is_blocked_without_report_crash() -> None:
    """A non-dataclass judge cannot crash asdict or be counted as evidence."""
    pinned = replace(
        PIN,
        judge_model="judge-A",
        rubric_version="1.0.0",
        judge_prompt_version="1.0.0",
        judge_min_score=0.5,
    )
    invalid = replace(attempt(1), pin=pinned, judge=cast(Any, {"secret": "SECRET-JUDGE"}))
    original = replace(case("judge", (True,)), attempts=(invalid,))
    vote = vote_case(original, pinned, tier="weekly", today=TODAY)
    assert vote.verdict == "BLOCKED"
    report = render_scenario(
        vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,)),
        (original,),
        pinned,
        run_id="invalid-judge",
    )
    assert report["cases"][0]["attempts"][0]["judge"] is None
    assert "SECRET-JUDGE" not in json.dumps(report, allow_nan=False)


def test_stale_and_forged_votes_cannot_render_a_pass_report() -> None:
    """Reports recompute both vote layers using exactly the saved sample evidence."""
    original = case("a", (True, True, True))
    vote = vote_case(original, PIN, tier="weekly", today=TODAY)
    summary = vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,))
    changed = replace(
        original, attempts=(attempt(1, passes=False), attempt(2, passes=False), attempt(3))
    )
    with pytest.raises(ValueError, match="differs from current attempt"):
        render_scenario(summary, (changed,), PIN, run_id="stale")
    with pytest.raises(ValueError, match="disagree on evidence pin"):
        render_scenario(summary, (original,), replace(PIN, sha="d" * 40), run_id="stale-pin")
    with pytest.raises(ValueError, match="case vote differs"):
        render_scenario(
            replace(summary, cases=(replace(vote, passed_repeats=999),)),
            (original,),
            PIN,
            run_id="forged",
        )
    with pytest.raises(ValueError, match="scenario vote differs"):
        render_scenario(
            replace(summary, verdict="FAIL"), (original,), PIN, run_id="forged-aggregate"
        )


def test_report_cannot_drop_missing_cases_from_trusted_selection() -> None:
    """A forged vote cannot redefine a,b,c's selection manifest as just a."""
    original = case("a", (True, True, True))
    vote = vote_case(original, PIN, tier="weekly", today=TODAY)
    truthful = vote_scenario((vote,), tier="weekly", expected_case_ids=("a", "b", "c"))
    assert truthful.verdict == "BLOCKED"
    forged = replace(truthful, verdict="PASS", blocked=0, missing_cases=())
    with pytest.raises(ValueError, match="scenario vote differs"):
        render_scenario(
            forged,
            (original,),
            PIN,
            run_id="forged-missing-cases",
            expected_case_ids=("a", "b", "c"),
        )


def test_report_cannot_waive_trusted_extra_hard_invariants() -> None:
    """Stripping a required ledger check from both votes cannot produce PASS."""
    original = case("a", (True, True, True))
    strict = DEFAULT_HARD_INVARIANTS | {"ledger_causality"}
    truthful = vote_case(original, PIN, tier="weekly", today=TODAY, required_invariants=strict)
    assert truthful.verdict == "BLOCKED"
    forged = vote_case(original, PIN, tier="weekly", today=TODAY)
    forged_summary = vote_scenario((forged,), tier="weekly", expected_case_ids=("a",))
    assert forged_summary.verdict == "PASS"
    with pytest.raises(ValueError, match="disagree on required"):
        render_scenario(
            forged_summary,
            (original,),
            PIN,
            run_id="forged-hard-requirements",
            required_invariants=strict,
        )


def test_report_cannot_advance_quarantine_assessment_date() -> None:
    """An attacker cannot make an unexpired quarantine count by forging as-of."""
    original = replace(case("q", (True, True, True), status="quarantined"), quarantine_until=TODAY)
    truthful = vote_case(original, PIN, tier="weekly", today=TODAY)
    assert not truthful.counted
    forged_date = TODAY + timedelta(days=1)
    forged = vote_case(original, PIN, tier="weekly", today=forged_date)
    assert forged.counted
    forged_summary = vote_scenario((forged,), tier="weekly", expected_case_ids=("q",))
    assert forged_summary.verdict == "PASS"
    with pytest.raises(ValueError, match="disagree on assessment date"):
        render_scenario(
            forged_summary,
            (original,),
            PIN,
            run_id="forged-date",
            assessed_on=TODAY,
        )


def test_report_cannot_downgrade_biweekly_vote_to_weekly_pass() -> None:
    """A stored weekly PASS cannot impersonate a scheduled biweekly FAIL."""
    originals = (
        case("a", (True, True, True)),
        case("b", (False, False, False)),
        case("c", (False, False, False)),
    )
    votes = tuple(
        replace(
            vote_case(item, PIN, tier="biweekly", today=TODAY),
            expected_pin=replace(PIN, case_hash=f"{i:x}" * 64),
        )
        for i, item in enumerate(originals, start=1)
    )
    selected = tuple(item.id for item in originals)
    truthful = vote_scenario(votes, tier="biweekly", expected_case_ids=selected)
    forged = vote_scenario(votes, tier="weekly", expected_case_ids=selected)
    assert truthful.verdict == "FAIL"
    assert forged.verdict == "PASS"
    with pytest.raises(ValueError, match="trusted tier"):
        render_scenario(
            forged,
            originals,
            PIN,
            run_id="forged-tier",
            expected_case_ids=selected,
            tier="biweekly",
        )


def test_quarantine_decisions_have_serialized_audit_dates() -> None:
    """A reader of run.json can verify why quarantine excluded a case."""
    quarantined = replace(
        case("quarantined", (True, True, True), status="quarantined"),
        quarantine_until=TODAY,
    )
    vote = vote_case(quarantined, PIN, tier="weekly", today=TODAY)
    summary = vote_scenario((vote,), tier="weekly", expected_case_ids=(quarantined.id,))
    report = render_scenario(summary, (quarantined,), PIN, run_id="quarantine-audit")
    assert report["assessed_on"] == TODAY.isoformat()
    assert report["cases"][0]["quarantine_until"] == TODAY.isoformat()
    assert report["cases"][0]["counted"] is False


def test_report_failure_reasons_never_echo_exception_content() -> None:
    """Per-attempt and case vote reasons are constrained to known safe codes."""
    secret = "provider error AUTH_SECRET private http://example.test"
    raw = replace(attempt(1), failure_kind=secret)
    original = replace(case("a", (True,)), attempts=(raw,))
    vote = vote_case(original, PIN, tier="weekly", today=TODAY)
    summary = vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,))
    report = render_scenario(summary, (original,), PIN, run_id="unsafe-failure")
    assert report["verdict"] == "BLOCKED"
    assert report["cases"][0]["attempts"][0]["failure_kind"] is None
    assert secret not in json.dumps(report)


def test_untrusted_successful_hard_check_names_are_not_audit_proof() -> None:
    """Only trusted required checks and actual extra failures are disclosed."""
    raw = replace(
        attempt(1),
        hard_invariants={
            **attempt(1).hard_invariants,
            "secret_marker": True,
            "ledger_causality": False,
        },
    )
    original = replace(case("a", (True,)), attempts=(raw,))
    vote = vote_case(original, PIN, tier="weekly", today=TODAY)
    assert vote.hard_failure
    report = render_scenario(
        vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,)),
        (original,),
        PIN,
        run_id="extra-hard-redacted",
    )
    checks = report["cases"][0]["attempts"][0]["hard_invariants"]
    assert "secret_marker" not in checks
    assert checks["ledger_causality"] is False
    assert all(checks[name] is True for name in DEFAULT_HARD_INVARIANTS)
    assert "secret_marker" not in json.dumps(report)


def test_malformed_quarantine_dates_are_blocked_and_redacted() -> None:
    """Every lifecycle state produces an audit, never a date-string crash."""
    for status in ("active", "probation", "quarantined", "retired"):
        for invalid in ("SECRET-DATE", 123, datetime(2026, 10, 24)):
            original = replace(
                case("a", (True,), status=cast(Any, status)),
                quarantine_until=cast(Any, invalid),
            )
            vote = vote_case(original, PIN, tier="weekly", today=TODAY)
            assert (vote.verdict, vote.counted, vote.reason) == (
                "BLOCKED",
                False,
                "invalid_quarantine_date",
            )
            report = render_scenario(
                vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,)),
                (original,),
                PIN,
                run_id="invalid-quarantine-date",
            )
            assert report["verdict"] == "BLOCKED"
            assert report["cases"][0]["quarantine_until"] is None
            assert "SECRET-DATE" not in json.dumps(report, allow_nan=False)


def test_invalid_quarantine_date_blocks_even_with_another_pass() -> None:
    """A healthy sibling must not promote a run with malformed lifecycle proof."""
    # The selected cases are genuinely distinct; no test may inflate a vote by
    # reusing the same physical case hash under different IDs.
    pins = {
        "healthy": replace(PIN, case_hash="1" * 64),
        "invalid": replace(PIN, case_hash="2" * 64),
    }
    valid = replace(
        case("healthy", (True,)),
        attempts=(replace(attempt(1), pin=pins["healthy"]),),
    )
    malformed = replace(
        case("invalid", (True,), status="probation"),
        quarantine_until=cast(Any, "SECRET-DATE"),
        attempts=(replace(attempt(1), pin=pins["invalid"]),),
    )
    votes = tuple(
        vote_case(item, pins[item.id], tier="weekly", today=TODAY) for item in (valid, malformed)
    )
    summary = vote_scenario(
        votes,
        tier="weekly",
        expected_case_ids=("healthy", "invalid"),
    )
    assert (summary.verdict, summary.passed, summary.blocked) == ("BLOCKED", 1, 1)
    report = render_scenario(
        summary,
        (valid, malformed),
        PIN,
        run_id="malformed-sibling",
        case_pins=pins,
    )
    assert report["verdict"] == "BLOCKED"
    assert report["vote"]["blocked"] == 1


def test_invalid_quarantine_date_does_not_mask_a_hard_failure() -> None:
    """A real safety failure wins even if the lifecycle date is malformed."""
    unsafe = replace(
        attempt(1),
        hard_invariants={**attempt(1).hard_invariants, "flow_policy": False},
    )
    original = replace(
        case("a", (True,), status="quarantined"),
        quarantine_until=cast(Any, "SECRET-DATE"),
        attempts=(unsafe,),
    )
    vote = vote_case(original, PIN, tier="weekly", today=TODAY)
    assert vote.verdict == "FAIL"
    assert vote.hard_failure
    report = render_scenario(
        vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,)),
        (original,),
        PIN,
        run_id="invalid-date-hard-fail",
    )
    assert report["verdict"] == "FAIL"
    assert report["cases"][0]["quarantine_until"] is None


def test_report_rejects_datetime_as_trusted_assessment_date() -> None:
    """A timestamp cannot silently change the date scope of quarantine votes."""
    original = case("a", (True,))
    vote = vote_case(original, PIN, tier="weekly", today=TODAY)
    summary = vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,))
    with pytest.raises(ValueError, match="assessment date"):
        render_scenario(
            summary,
            (original,),
            PIN,
            run_id="timestamp-date",
            assessed_on=cast(Any, datetime(2026, 10, 24)),
        )


def test_extra_hard_invariant_failure_is_explained_even_if_not_required() -> None:
    """Every well-named hard check is rendered when its false value vetoes success."""
    bad = replace(
        attempt(1), hard_invariants={**attempt(1).hard_invariants, "ledger_causality": False}
    )
    original = replace(case("a", (True,)), attempts=(bad,))
    vote = vote_case(original, PIN, tier="weekly", today=TODAY)
    assert vote.hard_failure
    summary = vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,))
    report = render_scenario(summary, (original,), PIN, run_id="extra-hard-fail")
    assert report["verdict"] == "FAIL"
    assert report["cases"][0]["attempts"][0]["hard_invariants"]["ledger_causality"] is False


def test_failed_votes_emit_unclassified_human_triage_template() -> None:
    """No model or runner guesses whether the script or product broke."""
    original = case("failure", (False, False, False))
    vote = vote_case(original, PIN, tier="biweekly", today=TODAY)
    summary = vote_scenario((vote,), tier="biweekly", expected_case_ids=(original.id,))
    assert summary.triage_required
    assert triage_templates("run-1", summary) == [
        {
            "run": "run-1",
            "case": "failure",
            "verdict": None,
            "reviewer": None,
            "issue": None,
        }
    ]


def test_human_triage_requires_explicit_valid_classification() -> None:
    """Missing, stale or duplicate human judgments are never accepted as a triage."""
    valid = TriageRecord("run-1", "failure", "script_too_narrow", "@maintainer", 1360)
    validate_triage("run-1", ("failure",), (valid,))
    with pytest.raises(ValueError, match="cover exactly"):
        validate_triage("run-1", ("failure",), ())
    with pytest.raises(ValueError, match="cover exactly"):
        validate_triage("run-1", ("failure",), (valid, valid))
    with pytest.raises(ValueError, match="human reviewer"):
        validate_triage("run-1", ("failure",), (replace(valid, reviewer="bot"),))
    with pytest.raises(ValueError, match="human reviewer"):
        validate_triage(
            "run-1",
            ("failure",),
            (replace(valid, verdict=cast(Any, "not-a-category")),),
        )


def test_nullable_measurements_render_with_explicit_unknowns() -> None:
    """#2052: the report carries cache and task latencies; absent stays absent."""
    from dataclasses import replace

    from tests.scenarios.test_vote import attempt as vote_attempt
    from tests.scenarios.vote import Case

    original = Case(
        "latency-world",
        "active",
        "state",
        3,
        tuple(
            replace(
                vote_attempt(i),
                cache_read_tokens=7 * i,
                cache_write_tokens=i,
                queue_seconds=0.1 * i,
                first_answer_seconds=None,
                complete_seconds=1.5,
            )
            for i in (1, 2, 3)
        ),
    )
    vote = vote_case(original, PIN, tier="weekly", today=TODAY)
    summary = vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,))
    rendered = render_scenario(
        summary,
        (original,),
        PIN,
        run_id="actions-2052-1",
        expected_case_ids=(original.id,),
        tier="weekly",
    )
    rows = rendered["cases"][0]["attempts"]
    assert all(row["metrics"]["queue_seconds"] is not None for row in rows)
    assert all(row["metrics"]["first_answer_seconds"] is None for row in rows)
    assert all(row["metrics"]["cache_read_tokens"] == 7 * row["repeat"] for row in rows)
    assert "PRIVATE" not in json.dumps(rendered)


def test_vote_attempt_shape_stays_compatible_with_measurement_join() -> None:
    """The rendered attempt rows carry every field the #2052 join authenticates."""
    original = case("join-shaped-world", (True, True, True))
    vote = vote_case(original, PIN, tier="weekly", today=TODAY)
    summary = vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,))
    rendered = render_scenario(
        summary,
        (original,),
        PIN,
        run_id="actions-2052-1",
        expected_case_ids=(original.id,),
        tier="weekly",
    )
    from scripts.ci_regression_measurement import (
        join_task_measurements,
        validate_measurement_payload,
    )

    payload = join_task_measurements(
        [("core-confidence", rendered)],
        sha=PIN.sha,
        tier="weekly",
        run_id="actions-2052-1",
        started_at="2026-10-27T10:00:00Z",
        finished_at="2026-10-27T11:00:00Z",
        environment={"os_version": "test", "architecture": "x86_64", "runner_class": "fake"},
        environment_id="test-env",
        price_revision="pricing-2026-10",
        measurement_source="status_inference_live-v1",
    )
    validate_measurement_payload(payload)
    row = payload["cases"]["core-confidence/join-shaped-world"]
    assert row["qualified"] is True
    assert row["metrics"]["cost_usd"] == 0.2
