"""#2045: the connector-smoke entrypoint, proved on the fake row (no model call, invariant 12).

One checked-in case per connector family runs end to end offline: a fresh PPMA serves on
loopback with the fake engine, the real connector runs against its own checked-in stub
upstream, and the case's steps and predicates evaluate against what actually happened — the
sense that was deduplicated across two syncs, the effect that landed upstream once with its
executed outcome, and the revoked grant whose refusal left no effect and an honest receipt.
Every ``upstream.json`` is labelled synthetic, never external-provider E2E. Unsupported
shapes are refused before any build.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests.scenarios import case_checks
from tests.scenarios import connector_smoke_entrypoint as smoke
from tests.scenarios.connector_entrypoint import Unsupported
from tests.scenarios.invariants import REQUIRED_FILES
from tests.scenarios.schema import Case, Scenario, load_reservoir

ROOT = Path(__file__).resolve().parents[2]


def _case(case_id: str) -> tuple[Scenario, Case]:
    for scenario, cases in load_reservoir(ROOT / "tests" / "scenarios"):
        for case, _ in cases:
            if case.id == case_id:
                return scenario, case
    raise AssertionError(case_id)


def _checked_in(case_id: str) -> Case:
    return _case(case_id)[1]


def _fake_context(tmp_path: Path) -> dict[str, Any]:
    return {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}


def test_the_gcal_sense_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """Two syncs report exactly one upstream change; the receipt is labelled synthetic."""
    case = _checked_in("gcal-sense-dedup")
    receipt = smoke.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * len(case.steps)
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    evidence = {p.name for p in tmp_path.iterdir()}
    assert set(REQUIRED_FILES) <= evidence
    assert {"manifests.json", "upstream.json", "flow.json"} <= evidence
    assert case_checks.assess(tmp_path).verified()
    upstream = (tmp_path / "upstream.json").read_text(encoding="utf-8")
    assert '"synthetic": true' in upstream
    ledger = (tmp_path / "ledger.json").read_text(encoding="utf-8")
    assert ledger.count("gcal.event_changed") == 1, "the cursor dedupes the second sync"


def test_the_gmail_revoked_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """The refused grant leaves no event and no effect; the provider was asked and refused."""
    case = _checked_in("gmail-revoked-sync-refused")
    receipt = smoke.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * len(case.steps)
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    ledger = (tmp_path / "ledger.json").read_text(encoding="utf-8")
    assert "gmail.message_received" not in ledger
    log = (tmp_path / "log.txt").read_text(encoding="utf-8")
    assert "sync refused as expected" in log


def test_the_code_effect_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """The calibrated command auto-executes under the tool's threshold and writes upstream."""
    case = _checked_in("code-effect-draft-review")
    receipt = smoke.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * len(case.steps)
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    ledger = (tmp_path / "ledger.json").read_text(encoding="utf-8")
    assert '"status": "executed"' in ledger
    upstream = (tmp_path / "upstream.json").read_text(encoding="utf-8")
    assert "pulls/101/reviews" in upstream, "the write is identified upstream"


def _mutated(case: Case, **fields: Any) -> dict[str, Any]:
    body = case.model_dump(mode="json")
    body.update(fields)
    return body


def test_an_unknown_connector_is_refused_before_any_build(tmp_path: Path) -> None:
    case = _checked_in("gcal-sense-dedup")
    body = _mutated(case, setup={"connector": "carrier-pigeon"})
    receipt = smoke.run_case(body, _fake_context(tmp_path))
    assert receipt["blocked"].startswith("unsupported case: connector 'carrier-pigeon'")


def test_a_revoked_grant_is_refused_where_no_stub_row_exists(tmp_path: Path) -> None:
    case = _checked_in("gcal-sense-dedup")
    body = _mutated(case, setup={"connector": "gcal", "grant": "revoked"})
    receipt = smoke.run_case(body, _fake_context(tmp_path))
    assert receipt["blocked"].startswith("unsupported case:")


def test_an_effect_connector_without_a_request_is_refused(tmp_path: Path) -> None:
    case = _checked_in("code-effect-draft-review")
    body = _mutated(
        case,
        steps=[{"sync": True}, {"wait": "settled"}],
        predicates=[{"artifact": {"pattern": "x", "count": 0}}],
    )
    receipt = smoke.run_case(body, _fake_context(tmp_path))
    assert receipt["blocked"].startswith("unsupported case:")


def test_a_sense_connector_with_a_request_is_refused(tmp_path: Path) -> None:
    case = _checked_in("gcal-sense-dedup")
    body = _mutated(
        case,
        steps=[{"request": "do something"}, {"sync": True}, {"wait": "settled"}],
    )
    receipt = smoke.run_case(body, _fake_context(tmp_path))
    assert receipt["blocked"].startswith("unsupported case:")


def test_a_closed_predicate_kind_is_refused(tmp_path: Path) -> None:
    case = _checked_in("gcal-sense-dedup")
    body = _mutated(
        case,
        predicates=[{"surface": {"path": "about_me", "value": 1}}, *case.predicates[1:]],
    )
    receipt = smoke.run_case(body, _fake_context(tmp_path))
    assert receipt["blocked"].startswith("unsupported case:")


def test_a_live_backend_is_blocked_before_any_build(tmp_path: Path) -> None:
    case = _checked_in("gcal-sense-dedup").model_dump(mode="json")
    receipt = smoke.run_case(
        case,
        {
            "backend": "openai-compat",
            "agent": "openai",
            "max_calls": 4,
            "artifact_dir": str(tmp_path),
        },
    )
    assert receipt == {
        "blocked": "no connector-smoke entrypoint for backend 'openai-compat' "
        "(this slice runs the fake row)",
        "calls_used": 0,
    }


def test_a_misconfigured_fake_row_raises(tmp_path: Path) -> None:
    case = _checked_in("gcal-sense-dedup").model_dump(mode="json")
    with pytest.raises(ValueError, match="fake agent"):
        smoke.run_case(
            case,
            {"backend": "fake", "agent": "openai", "max_calls": 0, "artifact_dir": str(tmp_path)},
        )
    with pytest.raises(ValueError, match="fake agent"):
        smoke.run_case(
            case,
            {"backend": "fake", "agent": "fake", "max_calls": 1, "artifact_dir": str(tmp_path)},
        )


def test_an_unwritable_artifact_directory_is_blocked_before_any_build(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    case = _checked_in("gcal-sense-dedup")
    monkeypatch.setattr(smoke, "build", lambda *a, **k: pytest.fail("built a refused case"))
    not_a_directory = tmp_path / "file"
    not_a_directory.write_text("x", encoding="utf-8")
    receipt = smoke.run_case(
        case.model_dump(mode="json"),
        {**_fake_context(tmp_path), "artifact_dir": str(not_a_directory / "evidence")},
    )
    assert receipt == {
        "steps": [False] * len(case.steps),
        "predicates": [False] * len(case.predicates),
        "hard_invariants": False,
    }


def test_admission_rejects_extra_setup_keys() -> None:
    case = _checked_in("gcal-sense-dedup")
    body = _mutated(case, setup={"connector": "gcal", "mode": "loud"})
    with pytest.raises(Unsupported, match="setup keys"):
        smoke._admit(Case.model_validate(body))
