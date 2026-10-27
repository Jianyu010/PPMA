"""Strict offline, no-network #1284 Tuesday SHA/environment snapshot tests."""

from __future__ import annotations

import json
import socket
import subprocess
import sys
import tempfile
import textwrap
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

from scripts.ci_cadence_candidate import _atomic_json, _parse_run_created_at, snapshot

SHA = "a" * 40
TUESDAY = datetime(2026, 11, 3, 15, 20, tzinfo=UTC)
WEEKLY_ONLY = datetime(2026, 10, 27, 15, 20, tzinfo=UTC)
SUCCESS = {
    "audit": "success",
    "weekly": "success",
    "weekly_fake": "success",
    "missions-weekly": "success",
}


class CandidateSnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory(prefix="ppma-candidate-offline-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        for name in (
            "tests/scenarios/example/case.yaml",
            "tests/scenarios/runner.py",
            "uv.lock",
            "pyproject.toml",
            "docs/specs/regression-scenarios.md",
        ):
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("test revision\n", encoding="utf-8")

    def report(self, **overrides: object) -> dict[str, object]:
        values: dict[str, object] = {
            "root": self.root,
            "sha": SHA,
            "nightly_run_id": 123,
            "nightly_attempt": 2,
            "now": TUESDAY,
            "upstream": dict(SUCCESS),
            "agent": "openai",
            "backend_revision": "gateway-sha-123",
            "model_id": "test-model",
            "model_revision": "immutable-model-rev",
            "judge_revision": "immutable-judge-rev",
        }
        values.update(overrides)
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network touched")):
            return snapshot(**values)  # type: ignore[arg-type]  # deliberate malformed negatives

    def test_redacted_exact_sha_seven_input_pins_are_reproducible(self) -> None:
        one = self.report()
        two = self.report()
        assert one == two
        assert one["state"] == "OBSERVED_INPUTS"
        assert one["candidate_sha"] == SHA
        pins = one["pins"]
        assert isinstance(pins, dict)
        assert set(pins) == {
            "fixtures",
            "scenarios",
            "dependencies",
            "backend",
            "model",
            "judge",
            "test_spec_revision",
        }
        assert len(str(one["manifest_sha256"])) == 64
        encoded = json.dumps(one)
        assert "test-model" not in encoded
        assert "immutable-model-rev" not in encoded
        assert "gateway-sha-123" not in encoded
        assert one["selection"] == "NOT_FROZEN"
        assert one["stable_release"] == "NOT_AUTHORIZED"

    def test_only_second_tuesday_after_nightly_is_candidate_intent(self) -> None:
        assert self.report(now=WEEKLY_ONLY)["state"] == "NOT_DUE"
        assert self.report(now=datetime(2026, 11, 3, 13, 59, tzinfo=UTC))["state"] == "NOT_DUE"
        assert self.report(now=datetime(2026, 11, 6, 15, 30, tzinfo=UTC))["state"] == "NOT_DUE"

    def test_post_midnight_weekly_completion_uses_run_creation_time(self) -> None:
        # The scheduled Tuesday 23:00 Beijing run may finish Wednesday 00:30.
        # Candidate intent must use authenticated Actions created_at, not wall time.
        created = _parse_run_created_at("2026-11-03T15:00:00Z")
        assert self.report(now=created)["state"] == "OBSERVED_INPUTS"
        finished = datetime(2026, 11, 3, 16, 30, tzinfo=UTC)
        assert self.report(now=finished)["state"] == "NOT_DUE"
        assert self.report(now=_parse_run_created_at("invalid"))["state"] == "BLOCKED"

    def test_failed_skipped_cancelled_lane_never_freezes_candidate(self) -> None:
        for state in ("failure", "skipped", "cancelled"):
            for job in SUCCESS:
                upstream = dict(SUCCESS)
                upstream[job] = state
                with self.subTest(job=job, state=state):
                    assert self.report(upstream=upstream)["state"] == "BLOCKED"

    def test_missing_or_changed_pins_fail_closed_or_change_digest(self) -> None:
        for name in ("backend_revision", "model_id", "model_revision", "judge_revision"):
            with self.subTest(name=name):
                assert self.report(**{name: ""})["state"] == "BLOCKED"
        baseline = self.report()
        assert baseline["state"] == "OBSERVED_INPUTS"
        assert (
            self.report(model_revision="new-model-revision")["manifest_sha256"]
            != baseline["manifest_sha256"]
        )
        (self.root / "uv.lock").write_text("changed lock", encoding="utf-8")
        assert self.report()["manifest_sha256"] != baseline["manifest_sha256"]
        (self.root / "tests/scenarios/example/case.yaml").write_text(
            "changed fixture", encoding="utf-8"
        )
        assert self.report()["manifest_sha256"] != baseline["manifest_sha256"]

    def test_invalid_identity_or_missing_files_never_observed(self) -> None:
        for fields in (
            {"sha": "short"},
            {"nightly_run_id": True},
            {"nightly_attempt": 0},
            {"upstream": {"audit": "success"}},
        ):
            assert self.report(**fields)["state"] == "BLOCKED"
        (self.root / "pyproject.toml").unlink()
        assert self.report()["state"] == "BLOCKED"

    def test_workflow_preserves_blocked_audit_and_actual_weekly_model(self) -> None:
        # Static integration guard: no network, runner or paid calls.
        workflow = Path(__file__).resolve().parents[2] / ".github/workflows/cadence-evidence.yml"
        source = workflow.read_text(encoding="utf-8")
        candidate = source.split("\n  candidate-inputs:\n", 1)[1]
        assert "resolved_model: ${{ steps.scenarios.outputs.resolved_model }}" in source
        assert "SOAK_MODEL: ${{ needs.weekly.outputs.resolved_model }}" in candidate
        assert "if: ${{ always() && github.ref == 'refs/heads/main' }}" in candidate
        assert 'rm -f "$RUNNER_TEMP/candidate-pins-receipt.json"' in candidate
        assert "--run-created-at" in candidate
        assert "os.replace(temporary, target)" in candidate

    def test_workflow_blocked_fallback_is_parseable_and_loss_is_visible(self) -> None:
        # Exercise the exact embedded workflow Python, not a reimplementation.
        workflow = Path(__file__).resolve().parents[2] / ".github/workflows/cadence-evidence.yml"
        source = workflow.read_text(encoding="utf-8")
        candidate = source.split("\n  candidate-inputs:\n", 1)[1]
        preserve = candidate.split(
            "      - name: Preserve a redacted BLOCKED receipt if earlier steps fail", 1
        )[1].split("      - name: Publish candidate input observation", 1)[0]
        embedded = preserve.split("python3 -I - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
        env = {
            "RUNNER_TEMP": str(self.root),
            "CANDIDATE_SHA": SHA,
            "NIGHTLY_RUN_ID": "123",
            "NIGHTLY_ATTEMPT": "2",
            "PIN_STEP": "failure",
        }
        result = subprocess.run(
            [sys.executable, "-I", "-"],
            input=textwrap.dedent(embedded),
            env=env,
            text=True,
            capture_output=True,
            timeout=15,
            check=False,
        )
        assert result.returncode == 0, result.stderr
        receipt = json.loads(
            (self.root / "candidate-pins-receipt.json").read_text(encoding="utf-8")
        )
        assert receipt["state"] == "BLOCKED"
        assert receipt["candidate_sha"] == SHA
        assert receipt["stable_release"] == "NOT_AUTHORIZED"
        assert "id: upload" in candidate
        assert "steps.upload.outcome" in candidate
        assert (
            "if: ${{ always() }}"
            in candidate.split("      - name: Surface missing or invalid candidate evidence", 1)[1]
        )
        assert "::error::candidate-inputs evidence missing" in candidate

    def test_atomic_json_receipt_is_readable_and_never_exposes_model(self) -> None:
        dest = self.root / "out" / "receipt.json"
        report = self.report()
        _atomic_json(dest, report)
        assert json.loads(dest.read_text(encoding="utf-8")) == report
        assert not list(dest.parent.glob(".candidate-*"))


if __name__ == "__main__":
    unittest.main()
