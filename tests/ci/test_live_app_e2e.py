"""#1708: synthetic live tests never authorize the real-app Nightly lane."""

from __future__ import annotations

import json
import sys
from copy import deepcopy
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_live_app_e2e import evaluate, main, render_summary

SHA = "a" * 40
RUN = "40441091075"
ATTEMPT = "1"
RUNNER = "trusted-app-runner"


def _case() -> dict[str, Any]:
    return {
        "scenario_id": "app-calendar-move",
        "origin": "external-app",
        "synthetic": False,
        "replay": False,
        "mock_core": False,
        "connector_id": "calendar-connector",
        "app_id": "calendar-service",
        "app_version": "1.0",
        "external_event_id": "evt-1",
        "ppma_command_id": "cmd-1",
        "app_ack_id": "ack-1",
        "app_readback_id": "read-2",
        "app_effect": "observed",
        "result": "PASS",
    }


def _receipt() -> dict[str, Any]:
    return {
        "tested_sha": SHA,
        "run_id": RUN,
        "attempt": ATTEMPT,
        "runner": RUNNER,
        "producer": "trusted-main-nightly-real-app-executor",
        "cases": [_case()],
    }


def _check(receipt: Any = None, *, enabled: bool = True, trusted: bool = False) -> Any:
    return evaluate(
        enabled=enabled,
        sha=SHA,
        run_id=RUN,
        attempt=ATTEMPT,
        runner=RUNNER,
        receipt=receipt,
        trusted_producer=trusted,
    )


def test_disabled_app_lane_never_converts_synthetic_live_green_to_pass() -> None:
    result = _check(_receipt(), enabled=False, trusted=True)
    assert result["status"] == "NOT_RUN"
    assert result["pass_rate_pct"] is None
    assert result["passed"] == result["executed"] == 0
    assert "N/A" in render_summary(result)
    assert "synthetic live-model" in render_summary(result)


def test_enabled_but_no_app_execution_is_blocked_not_passed() -> None:
    result = _check()
    assert result["status"] == "BLOCKED"
    assert result["scenario_ids"] == []
    assert result["receipt_sha256"] is None
    assert result["pass_rate_pct"] is None


def test_claimed_json_without_trusted_executor_cannot_forge_pass() -> None:
    assert _check(_receipt())["status"] == "BLOCKED"
    assert _check({"status": "PASS", "passed": 999}, trusted=True)["status"] == "STALE"
    assert _check(["PASS"], trusted=True)["status"] == "BLOCKED"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("origin", "synthetic"),
        ("synthetic", True),
        ("replay", True),
        ("mock_core", True),
        ("external_event_id", None),
        ("ppma_command_id", None),
        ("app_ack_id", None),
        ("app_readback_id", None),
        ("app_effect", "claimed"),
        ("result", "SKIP"),
    ],
)
def test_fake_replay_missing_ack_and_unexecuted_cases_are_blocked(field: str, value: Any) -> None:
    receipt = _receipt()
    receipt["cases"][0][field] = value
    assert _check(receipt, trusted=True)["status"] == "BLOCKED"


def test_matching_echo_cannot_substitute_for_real_app_readback() -> None:
    receipt = _receipt()
    receipt["cases"][0]["app_readback_id"] = receipt["cases"][0]["app_ack_id"]
    assert _check(receipt, trusted=True)["status"] == "BLOCKED"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("tested_sha", "b" * 40),
        ("run_id", "42"),
        ("attempt", "2"),
        ("runner", "someone-else"),
    ],
)
def test_stale_sha_attempt_and_runner_cannot_authorize_current_night(
    field: str, value: str
) -> None:
    receipt = _receipt()
    receipt[field] = value
    result = _check(receipt, trusted=True)
    assert result["status"] == "STALE"
    assert result["pass_rate_pct"] is None


def test_empty_duplicate_and_oversized_evidence_never_produce_a_rate() -> None:
    for cases in ([], [_case(), _case()], [_case()] * 65):
        receipt = _receipt()
        receipt["cases"] = cases
        result = _check(receipt, trusted=True)
        assert result["status"] == "BLOCKED"
        assert result["pass_rate_pct"] is None


def test_only_trusted_nightly_app_receipt_can_produce_nonempty_denominator() -> None:
    receipt = _receipt()
    passed = _check(receipt, trusted=True)
    assert passed["status"] == "PASS"
    assert passed["passed"] == passed["executed"] == 1
    assert passed["pass_rate_pct"] == 100.0
    assert len(passed["receipt_sha256"]) == 64
    receipt = deepcopy(receipt)
    failed = _case()
    failed.update(scenario_id="another-app-case", result="FAIL")
    receipt["cases"].append(failed)
    mixed = _check(receipt, trusted=True)
    assert mixed["status"] == "FAIL"
    assert (mixed["passed"], mixed["failed"], mixed["executed"]) == (1, 1, 2)
    assert mixed["pass_rate_pct"] == 50.0


def test_report_cli_only_exposes_disabled_or_blocked_status(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result_file, summary_file = tmp_path / "report.json", tmp_path / "summary.md"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ci_live_app_e2e",
            "--enabled",
            "true",
            "--sha",
            SHA,
            "--run-id",
            RUN,
            "--attempt",
            ATTEMPT,
            "--runner",
            RUNNER,
            "--out",
            str(result_file),
            "--summary",
            str(summary_file),
        ],
    )
    assert main() == 0
    report = json.loads(result_file.read_text(encoding="utf-8"))
    assert report["status"] == "BLOCKED"
    assert report["pass_rate_pct"] is None
    assert "0 verified real-app scenarios" in summary_file.read_text(encoding="utf-8")


def test_real_app_lane_not_in_release_needs_and_not_on_pr_ci() -> None:
    workflow = (
        Path(__file__).resolve().parents[2] / ".github" / "workflows" / "nightly.yml"
    ).read_text(encoding="utf-8")
    assert "live-app-e2e:" in workflow
    assert "Live model (synthetic inputs" in workflow
    assert "github.ref == 'refs/heads/main'" in workflow
    assert "(github.event_name == 'schedule' || inputs.night)" in workflow
    # #2039 F27: scenarios-live is a need so its receipt is uploaded before tagging.
    assert "needs: [check, soak, live, missions-fake, preflight, scenarios-live]" in workflow
    assert ", live-app-e2e]" not in workflow


def test_the_classifier_is_installed_only_after_a_complete_download() -> None:
    """A transfer cut off mid-body must reach the BLOCKED fallback (#1708 review F1)."""
    workflow = (
        Path(__file__).resolve().parents[2] / ".github" / "workflows" / "nightly.yml"
    ).read_text(encoding="utf-8")
    assert 'partial="$target.part"' in workflow
    assert '-o "$partial"' in workflow
    assert 'python3 -m py_compile "$partial"' in workflow
    assert 'mv "$partial" "$target"' in workflow
    assert '-o "$RUNNER_TEMP/live-app-e2e/ci_live_app_e2e.py"' not in workflow
