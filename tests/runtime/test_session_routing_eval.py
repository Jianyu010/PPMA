"""Offline regressions for the synthetic session-routing comparison (#785)."""

import json
from pathlib import Path

import pytest

from scripts.evaluate_session_routing import (
    FIXTURE,
    FRESH,
    METHODS,
    Case,
    Session,
    cosine,
    evaluate,
    fake_embedding,
    load_fixture,
    markdown,
    route,
    score,
    skeleton_route,
)


def test_fixture_has_unique_cases_and_every_class_in_both_phases() -> None:
    sessions, cases = load_fixture()
    expected = {session.id for session in sessions} | {FRESH}
    assert len(cases) >= 24
    assert {case.phase for case in cases} == {"baseline", "drift"}
    for phase in ("baseline", "drift"):
        assert {case.expected for case in cases if case.phase == phase} == expected
    assert len({case.id for case in cases}) == len(cases)


def test_four_routers_are_deterministic_and_do_not_use_expected_label() -> None:
    sessions, cases = load_fixture()
    for method in METHODS:
        for case in cases:
            prediction = route(method, case, sessions)
            # The label is withheld from the routing algorithm, including the hybrid.
            mislabeled = Case(case.id, case.phase, case.text, case.touched, FRESH)
            assert route(method, mislabeled, sessions) == prediction
            assert prediction in {session.id for session in sessions} | {FRESH}


def test_skeleton_abstains_on_missing_and_ambiguous_anchors() -> None:
    sessions, _ = load_fixture()
    assert skeleton_route((), sessions) == FRESH
    assert skeleton_route(("entry:pr", "entry:flight"), sessions) == FRESH
    assert skeleton_route(("entry:pr", "entry:pr"), sessions) == "code"


def test_hybrid_rejects_conflicting_skeleton_evidence_without_text_fallback() -> None:
    sessions, _ = load_fixture()
    # Semantic evidence strongly favors code, but the skeleton links to travel too.
    text = "github pull request tests continuous integration repository refactor"
    assert route("summary", Case("semantic", "baseline", text, (), FRESH), sessions) == "code"
    for touched in (
        ("entry:pr", "entry:flight"),
        ("entry:pr", "entry:ci", "entry:flight"),
    ):
        case = Case("conflict", "baseline", text, touched, FRESH)
        assert skeleton_route(touched, sessions) == FRESH
        assert route("hybrid", case, sessions) == FRESH


def test_hybrid_falls_back_to_summary_only_when_no_skeleton_link_matches() -> None:
    sessions, _ = load_fixture()
    case = Case(
        "unlinked",
        "baseline",
        "github pull request tests continuous integration repository refactor",
        ("entry:unrelated",),
        "code",
    )
    assert route("skeleton", case, sessions) == FRESH
    assert route("hybrid", case, sessions) == route("summary", case, sessions) == "code"


def test_fake_embedding_is_normalized_and_zero_safe() -> None:
    assert fake_embedding("The GITHUB github!") == {"github": 2}
    assert cosine(fake_embedding(""), fake_embedding("test")) == 0.0
    assert cosine(fake_embedding("same"), fake_embedding("same")) == 1.0


def test_metrics_include_fresh_and_detect_drift() -> None:
    sessions, cases = load_fixture()
    report = evaluate(sessions, cases)
    assert set(report["results"]) == set(METHODS)
    for result in report["results"].values():
        for phase in ("baseline", "drift"):
            metrics = result[phase]
            assert metrics["cases"] == len([case for case in cases if case.phase == phase])
            assert FRESH in metrics["classes"]
            assert 0 <= metrics["macro_precision"] <= 1
            assert 0 <= metrics["macro_recall"] <= 1
    assert report["results"]["summary"]["drift_accuracy_delta"] < 0
    assert (
        report["results"]["hybrid"]["drift"]["accuracy"]
        >= report["results"]["summary"]["drift"]["accuracy"]
    )
    assert "Fresh recall" in markdown(report)


def test_precision_recall_are_not_interchanged() -> None:
    cases = (
        Case("one", "baseline", "", (), "code"),
        Case("two", "baseline", "", (), "code"),
        Case("three", "baseline", "", (), FRESH),
    )
    metrics = score(cases, ("code", FRESH, FRESH), ("code", FRESH))
    assert metrics["classes"]["code"] == {"support": 2, "precision": 1.0, "recall": 0.5}
    assert metrics["classes"][FRESH] == {"support": 1, "precision": 0.5, "recall": 1.0}


def test_bad_fixture_rejected(tmp_path: Path) -> None:
    sessions, cases = load_fixture()
    path = tmp_path / "invalid.json"
    raw = {
        "sessions": [
            {
                "id": s.id,
                "anchors": sorted(s.anchors),
                "summary": s.summary,
                "latest": s.latest,
                "drift_summary": s.drift_summary,
                "drift_latest": s.drift_latest,
            }
            for s in sessions
        ],
        "cases": [
            {
                "id": c.id,
                "phase": c.phase,
                "text": c.text,
                "touched": c.touched,
                "expected": c.expected,
            }
            for c in cases
        ],
    }
    raw["cases"][0]["expected"] = "missing-session"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="unknown phase or expected session"):
        load_fixture(path)


@pytest.mark.parametrize("field", ["summary", "latest", "drift_summary", "drift_latest"])
@pytest.mark.parametrize("invalid", [None, "", "   ", 42])
def test_invalid_session_text_fields_rejected(tmp_path: Path, field: str, invalid: object) -> None:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    if invalid is None:
        del raw["sessions"][0][field]
    else:
        raw["sessions"][0][field] = invalid
    path = tmp_path / "bad-drift.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="summary/latest/drift fields"):
        load_fixture(path)


@pytest.mark.parametrize("field", ["id", "anchors"])
def test_missing_session_identity_fields_rejected(tmp_path: Path, field: str) -> None:
    raw = json.loads(FIXTURE.read_text(encoding="utf-8"))
    del raw["sessions"][0][field]
    path = tmp_path / "invalid-session.json"
    path.write_text(json.dumps(raw), encoding="utf-8")
    with pytest.raises(ValueError, match="nonempty id and anchors"):
        load_fixture(path)


def test_macro_metrics_ignore_undefined_classes() -> None:
    cases = (
        Case("one", "baseline", "", (), "code"),
        Case("two", "baseline", "", (), "code"),
    )
    metrics = score(cases, ("code", "code"), ("code", "travel", FRESH))
    assert metrics["macro_precision"] == 1.0
    assert metrics["macro_recall"] == 1.0
    assert metrics["classes"]["travel"]["support"] == 0


def test_macro_precision_and_recall_use_separate_defined_denominators() -> None:
    cases = (Case("one", "baseline", "", (), "code"),)
    metrics = score(cases, (FRESH,), ("code", "travel", FRESH))
    assert metrics["macro_precision"] == 0.0
    assert metrics["macro_recall"] == 0.0


def test_score_rejects_unrepresented_expected_labels() -> None:
    cases = (Case("one", "baseline", "", (), "code"),)
    with pytest.raises(ValueError, match="expected label outside label set"):
        score(cases, (FRESH,), (FRESH,))


def test_no_provider_dependencies_or_real_user_content() -> None:
    sessions, cases = load_fixture()
    assert all(isinstance(session, Session) for session in sessions)
    assert all(case.id.startswith(("baseline-", "drift-")) for case in cases)
