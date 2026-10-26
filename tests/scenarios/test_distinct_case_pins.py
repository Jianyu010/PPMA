"""Authentic distinct-case hashes aggregate without allowing mixed run evidence (#1286)."""

import json
import socket
import urllib.request
from dataclasses import replace
from typing import Any, NoReturn, cast

import pytest

from tests.scenarios.report import render_scenario
from tests.scenarios.test_vote import PIN, TODAY, case
from tests.scenarios.vote import (
    DEFAULT_HARD_INVARIANTS,
    Case,
    CaseVote,
    EvidencePin,
    Tier,
    vote_case,
    vote_scenario,
)


def _cases() -> tuple[tuple[Case, EvidencePin], ...]:
    """Three semantically distinct case identities, not three repeats of one hash."""
    samples = (
        ("wording-change", (True, True, True)),
        ("held-out-state", (False, False, False)),
        ("alternate-route", (True, True, True)),
    )
    out: list[tuple[Case, EvidencePin]] = []
    for n, (case_id, attempts) in enumerate(samples, start=1):
        pin = replace(PIN, case_hash=f"{n:x}" * 64)
        sample = case(case_id, attempts)
        out.append(
            (replace(sample, attempts=tuple(replace(a, pin=pin) for a in sample.attempts)), pin)
        )
    return tuple(out)


def _votes(
    cases: tuple[tuple[Case, EvidencePin], ...], *, tier: Tier = "weekly"
) -> tuple[CaseVote, ...]:
    """Make case votes without changing their independently pinned hashes."""
    return tuple(vote_case(sample, pin, tier=tier, today=TODAY) for sample, pin in cases)


def test_three_distinct_case_hashes_are_voted_and_audited() -> None:
    """Weekly and biweekly aggregation take case votes, never repeat counts."""
    samples = _cases()
    votes = _votes(samples)
    selected = tuple(sample.id for sample, _ in samples)
    weekly = vote_scenario(votes, tier="weekly", expected_case_ids=selected)
    biweekly_votes = _votes(samples, tier="biweekly")
    biweekly = vote_scenario(biweekly_votes, tier="biweekly", expected_case_ids=selected)
    assert (weekly.verdict, weekly.passed, weekly.counted) == ("PASS", 2, 3)
    assert (biweekly.verdict, biweekly.passed, biweekly.counted) == ("PASS", 2, 3)
    report = render_scenario(
        weekly,
        tuple(sample for sample, _ in samples),
        samples[0][1],
        run_id="three-independent-cases",
        expected_case_ids=selected,
        required_invariants=DEFAULT_HARD_INVARIANTS,
        assessed_on=TODAY,
        tier="weekly",
        case_pins={sample.id: pin for sample, pin in samples},
    )
    assert report["verdict"] == "PASS"
    assert report["vote"]["passed"] == 2
    assert report["vote"]["counted"] == 3
    assert report["evidence_pin"]["case_hash"] is None
    assert len(report["case_evidence_pins"]) == 3
    for sample, pin in samples:
        row = next(row for row in report["cases"] if row["id"] == sample.id)
        assert row["evidence_pin"]["case_hash"] == pin.case_hash
        assert len(row["attempts"]) == 3
        assert all(attempt["pin"]["case_hash"] == pin.case_hash for attempt in row["attempts"])
    assert "PRIVATE-ANSWER" not in json.dumps(report, allow_nan=False)


def test_mixed_model_sha_or_judge_pins_never_aggregate() -> None:
    """Different case_hash is permitted, a mixed tested environment is not."""
    samples = _cases()
    votes = _votes(samples)
    first = votes[0].expected_pin
    other = votes[1].expected_pin
    wrong_pins = (
        replace(other, sha="d" * 40),
        replace(other, model="different-model"),
        replace(other, backend="new-backend"),
        replace(other, platform="windows"),
        replace(other, prompt_version="2.0.0"),
    )
    for wrong_pin in wrong_pins:
        wrong = replace(votes[1], expected_pin=wrong_pin)
        with pytest.raises(ValueError, match="inconsistent run/model/judge"):
            vote_scenario(
                (votes[0], wrong, votes[2]),
                tier="weekly",
                expected_case_ids=tuple(sample.id for sample, _ in samples),
            )
    assert first.case_hash != votes[1].expected_pin.case_hash


def test_report_requires_one_trusted_manifest_pin_per_selected_case() -> None:
    """Reject stale, missing, duplicate or relabeled manifest keys before JSON."""
    samples = _cases()
    votes = _votes(samples)
    selected = tuple(sample.id for sample, _ in samples)
    summary = vote_scenario(votes, tier="weekly", expected_case_ids=selected)
    manifest = {sample.id: pin for sample, pin in samples}

    def render(pins: dict[str, EvidencePin]) -> dict[str, Any]:
        return render_scenario(
            summary,
            tuple(sample for sample, _ in samples),
            samples[0][1],
            run_id="manifest-identity",
            expected_case_ids=selected,
            required_invariants=DEFAULT_HARD_INVARIANTS,
            assessed_on=TODAY,
            tier="weekly",
            case_pins=pins,
        )

    changes = (
        {**manifest, "held-out-state": samples[0][1]},  # duplicate physical case hash
        {key: pin for key, pin in manifest.items() if key != "alternate-route"},
        {**manifest, "wrong-case": samples[0][1]},
        {**manifest, "held-out-state": replace(manifest["held-out-state"], sha="d" * 40)},
        {
            **manifest,
            "held-out-state": replace(manifest["held-out-state"], case_hash="f" * 64),
        },  # forged independent hash with old attempt evidence
    )
    for pins in changes[:4]:
        with pytest.raises(ValueError, match="trusted manifest"):
            render(pins)
    with pytest.raises(ValueError, match="report and vote disagree"):
        render(changes[4])




def test_distinct_ids_reusing_one_physical_case_hash_are_rejected() -> None:
    """One physical case relabeled as several IDs never becomes a majority."""
    samples = _cases()
    votes = _votes(samples)
    relabeled = replace(votes[1], expected_pin=votes[0].expected_pin)
    with pytest.raises(ValueError, match="reuse or corrupt one case hash"):
        vote_scenario(
            (votes[0], relabeled, votes[2]),
            tier="biweekly",
            expected_case_ids=tuple(sample.id for sample, _ in samples),
        )


def test_case_local_judge_threshold_and_optional_judge_do_not_split_one_run() -> None:
    """A common SHA/model can contain independently judged and unjudged cases."""
    samples = _cases()
    first, second, third = samples
    judge_fields = {
        "judge_model": "pinned-judge",
        "rubric_version": "rubric-1",
        "judge_prompt_version": "judge-prompt-1",
    }
    pin_a = replace(first[1], **judge_fields, judge_min_score=0.8)
    pin_b = replace(second[1], **judge_fields, judge_min_score=0.9)
    changed = (
        (
            replace(first[0], attempts=tuple(replace(a, pin=pin_a) for a in first[0].attempts)),
            pin_a,
        ),
        (
            replace(second[0], attempts=tuple(replace(a, pin=pin_b) for a in second[0].attempts)),
            pin_b,
        ),
        third,
    )
    votes = _votes(changed)
    assert all(pin.valid() for _, pin in changed)
    selected = tuple(sample.id for sample, _ in changed)
    result = vote_scenario(votes, tier="weekly", expected_case_ids=selected)
    assert result.verdict == "BLOCKED"  # Judge receipts missing, not a mixed-run error.
    audit = render_scenario(
        result,
        tuple(sample for sample, _ in changed),
        pin_a,
        run_id="per-case-judge",
        expected_case_ids=selected,
        required_invariants=DEFAULT_HARD_INVARIANTS,
        assessed_on=TODAY,
        tier="weekly",
        case_pins={sample.id: pin for sample, pin in changed},
    )
    assert audit["evidence_pin"]["judge_model"] is None
    assert audit["evidence_pin"]["judge_min_score"] is None
    assert audit["case_evidence_pins"][first[0].id]["judge_min_score"] == 0.8
    assert audit["case_evidence_pins"][second[0].id]["judge_min_score"] == 0.9
    assert audit["case_evidence_pins"][third[0].id]["judge_model"] is None


def test_trusted_selection_mismatch_and_malformed_pin_fail_closed() -> None:
    """Hostile manifest values return a controlled ValueError, never KeyError/TypeError."""
    samples = _cases()
    votes = _votes(samples)
    selected = tuple(sample.id for sample, _ in samples)
    result = vote_scenario(votes, tier="weekly", expected_case_ids=selected)
    manifest = {sample.id: pin for sample, pin in samples}

    def audit(selection: tuple[str, ...], pins: dict[str, EvidencePin]) -> None:
        render_scenario(
            result,
            tuple(sample for sample, _ in samples),
            samples[0][1],
            run_id="hostile-manifest",
            expected_case_ids=selection,
            required_invariants=DEFAULT_HARD_INVARIANTS,
            assessed_on=TODAY,
            tier="weekly",
            case_pins=pins,
        )

    with pytest.raises(ValueError, match="outside the trusted selection"):
        audit(selected[:2], {key: manifest[key] for key in selected[:2]})
    with pytest.raises(ValueError, match="outside the trusted selection"):
        audit((), {})
    for bad in (
        replace(manifest[selected[1]], sha=cast(str, None)),
        replace(manifest[selected[1]], case_hash=cast(str, None)),
        replace(manifest[selected[1]], case_hash=cast(str, 123)),
        cast(EvidencePin, {"case_hash": "not-a-pin"}),
    ):
        with pytest.raises(ValueError, match="trusted manifest"):
            audit(selected, {**manifest, selected[1]: bad})

def test_distinct_case_report_is_strictly_zero_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Authentic case mapping needs no GitHub/HTTP/model calls in PR CI."""

    def forbidden(*args: object, **kwargs: object) -> NoReturn:
        raise AssertionError("unapproved network connection")

    with monkeypatch.context() as patch:
        patch.setattr(socket, "socket", forbidden)
        patch.setattr(socket, "create_connection", forbidden)
        patch.setattr(urllib.request, "urlopen", forbidden)
        samples = _cases()
        votes = _votes(samples)
        summary = vote_scenario(
            votes, tier="weekly", expected_case_ids=tuple(sample.id for sample, _ in samples)
        )
        report = render_scenario(
            summary,
            tuple(sample for sample, _ in samples),
            samples[0][1],
            run_id="offline-distinct",
            expected_case_ids=tuple(sample.id for sample, _ in samples),
            required_invariants=DEFAULT_HARD_INVARIANTS,
            assessed_on=TODAY,
            tier="weekly",
            case_pins={sample.id: pin for sample, pin in samples},
        )
        assert report["verdict"] == "PASS"
