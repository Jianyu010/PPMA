"""#2044: the durable-backup entrypoint, proved on the fake row (no model call, invariant 12).

Each checked-in backup case runs end to end offline: a fresh PPMA on the configured engine
seam over real SQLite, the real online backup into the case's backup roots, restores into
empty directories the next generation serves from, the documented refusal paths (corrupt
copy, newer-schema manifest, non-empty target, empty root) and the real monetary budget
ledger inside the data directory's database — with every successful restore checked
against the obligations the backup held. Unsupported shapes are refused before any build,
never half run.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.scenarios import backup_entrypoint as backup
from tests.scenarios import runtime_entrypoint as runtime
from tests.scenarios.invariants import REQUIRED_FILES
from tests.scenarios.schema import Case, load_reservoir

ROOT = Path(__file__).resolve().parents[2]
ENTRYPOINT = "tests/scenarios/backup_entrypoint.py::run_case"


def _checked_in(case_id: str) -> Case:
    for _, cases in load_reservoir(ROOT / "tests" / "scenarios"):
        for case, _ in cases:
            if case.id == case_id:
                return case
    raise AssertionError(case_id)


def _fake_context(tmp_path: Path) -> dict[str, Any]:
    return {"backend": "fake", "agent": "fake", "max_calls": 0, "artifact_dir": str(tmp_path)}


def _mutated(case: Case, **fields: Any) -> dict[str, Any]:
    body = case.model_dump(mode="json")
    body.update(fields)
    return body


def test_the_restore_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """Backup, restore into an empty directory, and the restored service answers new work."""
    case = _checked_in("backup-restore-continues-service")
    receipt = backup.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * len(case.steps)
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    assert set(REQUIRED_FILES) <= {p.name for p in tmp_path.iterdir()}
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["restored"]["balances_match"] is True
    assert status["restored"]["domain_match"] is True


def test_the_refusal_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """Corrupt, newer and occupied refusals leave the last good copy restoring fine."""
    case = _checked_in("refused-restore-keeps-last-good-copy")
    receipt = backup.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * len(case.steps)
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    log = (tmp_path / "log.txt").read_text(encoding="utf-8")
    assert "refused restore wrote" not in log
    assert "damaged the occupied target" not in log


def test_the_money_case_runs_on_the_fake_row(tmp_path: Path) -> None:
    """Obligations survive the restart and the restore; exhaustion refuses before egress."""
    case = _checked_in("money-obligations-survive-restart-restore")
    receipt = backup.run_case(case.model_dump(mode="json"), _fake_context(tmp_path))
    assert receipt["steps"] == [True] * len(case.steps)
    assert receipt["predicates"] == [True] * len(case.predicates)
    assert receipt["hard_invariants"] is True
    assert receipt["calls_used"] == 0
    status = json.loads((tmp_path / "status.json").read_text(encoding="utf-8"))
    assert status["restored"]["balances_match"] is True
    assert status["restored"]["domain_match"] is True
    assert status["money"]["attempts"]["sent_unknown"] == "unknown"
    assert status["money"]["attempts"]["after_restore"] == "pending"


def test_a_live_backend_is_blocked_before_any_build(tmp_path: Path) -> None:
    case = _checked_in("backup-restore-continues-service").model_dump(mode="json")
    receipt = backup.run_case(
        case,
        {
            "backend": "openai-compat",
            "agent": "openai",
            "max_calls": 1,
            "artifact_dir": str(tmp_path),
        },
    )
    assert receipt == {"blocked": "the backup entrypoint runs the fake row alone", "calls_used": 0}


def test_a_nonzero_call_ceiling_is_blocked_before_any_build(tmp_path: Path) -> None:
    case = _checked_in("backup-restore-continues-service").model_dump(mode="json")
    receipt = backup.run_case(
        case, {"backend": "fake", "agent": "fake", "max_calls": 1, "artifact_dir": str(tmp_path)}
    )
    assert receipt == {"blocked": "the offline row spends no calls", "calls_used": 0}


@pytest.mark.parametrize(
    ("case_id", "change", "reason"),
    [
        (
            "backup-restore-continues-service",
            {"setup": {"profile": "fresh", "ceilings": {"daily": "lots"}}},
            "ceilings values",
        ),
        (
            "backup-restore-continues-service",
            {"setup": {"profile": "fresh", "ceilings": {"weekly": 1}}},
            "ceilings keys",
        ),
        (
            "money-obligations-survive-restart-restore",
            {"setup": {"profile": "fresh", "engine": "openai"}},
            "setup engine",
        ),
        (
            "backup-restore-continues-service",
            {"steps": [{"engine": {"set": "fake"}}, {"restart": {"signal": "kill"}}]},
            "graceful restarts only",
        ),
        (
            "refused-restore-keeps-last-good-copy",
            {
                "predicates": [
                    {"status": {"path": "state", "value": "idle"}},
                    {"upstream": {"calls": {}}},
                ]
            },
            "predicate upstream",
        ),
    ],
)
def test_an_unsupported_case_is_blocked_before_any_build(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case_id: str,
    change: dict[str, Any],
    reason: str,
) -> None:
    monkeypatch.setattr(runtime, "build", lambda *a, **k: pytest.fail("built a refused case"))
    body = _mutated(_checked_in(case_id), **change)
    receipt = backup.run_case(body, _fake_context(tmp_path))
    assert set(receipt) == {"blocked", "calls_used"}
    assert receipt["calls_used"] == 0
    assert reason in receipt["blocked"]


@pytest.mark.parametrize(
    ("case_id", "change"),
    [
        (
            "refused-restore-keeps-last-good-copy",
            {"steps": [{"engine": {"set": "fake"}}, {"backup": {}}]},
        ),
        (
            "backup-restore-continues-service",
            {
                "steps": [
                    {"engine": {"set": "fake"}},
                    {"restore": {"into": "x", "expect": "maybe"}},
                ]
            },
        ),
        (
            "backup-restore-continues-service",
            {
                "steps": [
                    {"engine": {"set": "fake"}},
                    {"money": {"op": "reserve", "attempt": "a"}},
                ]
            },
        ),
        (
            "backup-restore-continues-service",
            {
                "steps": [
                    {"engine": {"set": "fake"}},
                    {"money": {"op": "mint", "attempt": "a"}},
                ]
            },
        ),
        (
            "backup-restore-continues-service",
            {"steps": [{"engine": {"set": "fake"}}, {"restore": {"into": 5}}]},
        ),
        (
            "backup-restore-continues-service",
            {"steps": [{"engine": {"set": "fake"}}, {"backup": {"root": 2024}}]},
        ),
    ],
)
def test_a_malformed_step_fails_closed_at_schema_validation(
    case_id: str, change: dict[str, Any]
) -> None:
    body = _mutated(_checked_in(case_id), **change)
    with pytest.raises(ValueError, match="validation error for Case"):
        Case.model_validate(body)


def test_every_backup_case_is_automated_and_admitted() -> None:
    automated = {
        case.id
        for _, cases in load_reservoir(ROOT / "tests" / "scenarios")
        for case, _ in cases
        if case.entrypoint == ENTRYPOINT
    }
    assert automated == {
        "backup-restore-continues-service",
        "money-obligations-survive-restart-restore",
        "refused-restore-keeps-last-good-copy",
    }
    for case_id in automated:
        case = _checked_in(case_id)
        assert case.implementation == "automated"
        assert case.status == "probation"
        assert case.tier == "nightly"
        assert case.backends == ["fake"]
        backup._admit(case)


def test_a_declared_refusal_that_succeeds_fails_the_case(tmp_path: Path) -> None:
    """A counterexample: a restore the case declared refused must not silently succeed."""
    body = _mutated(
        _checked_in("backup-restore-continues-service"),
        steps=[
            {"engine": {"set": "fake"}},
            {"backup": True},
            {"restore": {"into": "restored", "expect": "refuse"}},
        ],
    )
    receipt = backup.run_case(body, _fake_context(tmp_path))
    assert receipt["steps"] == [True, True, False]
    assert "declared a refusal" in (tmp_path / "log.txt").read_text(encoding="utf-8")


def test_a_sabotage_before_any_backup_fails_the_step(tmp_path: Path) -> None:
    """A sabotage step needs an existing copy: with none, the step fails honestly."""
    body = _mutated(
        _checked_in("backup-restore-continues-service"),
        steps=[
            {"engine": {"set": "fake"}},
            {
                "event": {
                    "app": "notes",
                    "type": "fake.note",
                    "payload": {"text": "x"},
                    "id": "01J9Z7Y4W3V0A1B2C3D4E5F6H3",
                }
            },
            {"wait": "settled"},
            {"backup": {"sabotage": "database"}},
        ],
    )
    receipt = backup.run_case(body, _fake_context(tmp_path))
    assert receipt["steps"] == [True, True, True, False]
    assert receipt["failure_code"] == "step_failed"
