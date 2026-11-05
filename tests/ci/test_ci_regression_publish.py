"""Offline publisher tests: only sanitized numeric evidence may leave the runner."""

import errno
import json
import os
import socket
import tempfile
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_regression_measurement import join_task_measurements
from scripts.ci_regression_metrics import MetricsError
from scripts.ci_regression_publish import main, stage_records

SHA = "a" * 40
HASH = "b" * 64


def example_run(*, repeats: int = 3) -> dict[str, Any]:
    """Synthetic run.json; a fake fixture must never count as real E2E proof."""
    return {
        "schema_version": 1,
        "run_id": "actions-42-2",
        "sha": SHA,
        "started_at": "2026-10-23T10:00:00Z",
        "finished_at": "2026-10-23T11:00:00Z",
        "platform": "linux",
        "backend": "fake",
        "agent": "fake",
        "model": "fixed-test-model",
        "judge": {"model": None, "rubric_version": None},
        "environment": {
            "id": "synthetic-linux-1",
            "os_version": "test-linux",
            "architecture": "x86_64",
            "runner_class": "fake-runner",
        },
        "cost_model": None,
        "verdict": "PASS",
        "private_prompt": "PRIVATE_PROMPT_MUST_NOT_LEAVE_RUNNER",
        "scenarios": [
            {
                "id": "core-confidence",
                "verdict": "PASS",
                "cases": [
                    {
                        "id": "respond-once",
                        "case_hash": HASH,
                        "status": "active",
                        "verdict": "PASS",
                        "attempts": [
                            {
                                "repeat": i + 1,
                                "verdict": "PASS",
                                "metrics": {
                                    "model_calls": 1,
                                    "input_tokens": 100,
                                    "output_tokens": 20,
                                    "wall_seconds": 1.2,
                                    "peak_rss_bytes": 1000000,
                                    "rss_growth_bytes": 1024,
                                    "cpu_active_seconds": 0.2,
                                    "cpu_idle_seconds": 0.3,
                                    "cost_usd": None,
                                },
                                "private_user_prompt": "SECRET_ATTEMPT_TRANSCRIPT",
                            }
                            for i in range(repeats)
                        ],
                    }
                ],
            }
        ],
    }


def _write(tmp: Path, report: dict[str, Any]) -> Path:
    path = tmp / "run.json"
    path.write_text(json.dumps(report))
    return path


def test_green_three_repeat_stage_is_exactly_redacted_records_only() -> None:
    with (
        tempfile.TemporaryDirectory() as root,
        patch.object(socket, "socket", side_effect=AssertionError("no network in PR CI")),
    ):
        tmp = Path(root)
        report = _write(tmp, example_run())
        output = tmp / "publish"
        ready = stage_records(report, output, expected_sha=SHA, actions_run_id=42, attempt=2)
        assert ready["state"] == "READY_FOR_UPLOAD"
        assert ready["artifact_name"] == "regression-metrics-42-2"
        assert ready["record_count"] == 1
        assert not list(tmp.glob(".regression-stage-*"))
        emitted = sorted(
            path.relative_to(output).as_posix() for path in output.rglob("*") if path.is_file()
        )
        assert len(emitted) == 1
        assert emitted[0].startswith("records/")
        payload = (output / emitted[0]).read_text()
        assert "PRIVATE_PROMPT" not in payload
        assert "SECRET_ATTEMPT" not in payload
        assert "input_tokens" in payload
        assert json.loads(payload)["record"]["repeat_count"] == 3


@pytest.mark.parametrize(("run_id", "attempt"), [(43, 2), (42, 1), (0, 2), (42, 0)])
def test_wrong_or_invalid_actions_identity_cannot_publish(run_id: int, attempt: int) -> None:
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        report = _write(tmp, example_run())
        out = tmp / "publish"
        with pytest.raises(MetricsError):
            stage_records(report, out, expected_sha=SHA, actions_run_id=run_id, attempt=attempt)
        assert not out.exists()


def test_wrong_sha_and_non_green_verdict_refuse_output() -> None:
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        report = example_run()
        run_file = _write(tmp, report)
        with pytest.raises(MetricsError, match="stale run SHA"):
            stage_records(
                run_file, tmp / "one", expected_sha="c" * 40, actions_run_id=42, attempt=2
            )
        report["verdict"] = "BLOCKED"
        _write(tmp, report)
        with pytest.raises(MetricsError, match="non-green"):
            stage_records(run_file, tmp / "two", expected_sha=SHA, actions_run_id=42, attempt=2)


@pytest.mark.parametrize("child", ["scenario", "active_case"])
def test_top_level_pass_cannot_publish_a_non_green_child(child: str) -> None:
    """A PASS wrapper cannot hide a failing scenario or active case."""
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        report = example_run()
        if child == "scenario":
            report["scenarios"].append({"id": "failed-sibling", "verdict": "FAIL", "cases": []})
        else:
            report["scenarios"][0]["cases"].append(
                {"id": "failed-active", "status": "active", "verdict": "FAIL"}
            )
        output = tmp / "publish"
        with pytest.raises(MetricsError, match="non-green"):
            stage_records(
                _write(tmp, report),
                output,
                expected_sha=SHA,
                actions_run_id=42,
                attempt=2,
            )
        assert not output.exists()


def test_two_repeats_and_nonfinite_metrics_never_publish() -> None:
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        with pytest.raises(MetricsError, match="exactly three"):
            stage_records(
                _write(tmp, example_run(repeats=2)),
                tmp / "two",
                expected_sha=SHA,
                actions_run_id=42,
                attempt=2,
            )
        report = example_run()
        report["scenarios"][0]["cases"][0]["attempts"][0]["metrics"]["input_tokens"] = float("inf")
        with pytest.raises(MetricsError):
            stage_records(
                _write(tmp, report),
                tmp / "nonfinite",
                expected_sha=SHA,
                actions_run_id=42,
                attempt=2,
            )
        assert not (tmp / "nonfinite").exists()


def test_existing_destination_is_not_overwritten() -> None:
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        run_file = _write(tmp, example_run())
        output = tmp / "publish"
        output.mkdir()
        secret = output / "do-not-overwrite.txt"
        secret.write_text("keep")
        with pytest.raises(MetricsError, match="new directory"):
            stage_records(run_file, output, expected_sha=SHA, actions_run_id=42, attempt=2)
        assert secret.read_text() == "keep"


@pytest.mark.skipif(os.name == "nt", reason="symlink creation requires elevated Windows rights")
def test_symlinked_destination_is_rejected() -> None:
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        _write(tmp, example_run())
        other = tmp / "other"
        other.mkdir()
        output = tmp / "publish"
        output.symlink_to(other, target_is_directory=True)
        with pytest.raises(MetricsError, match="new directory"):
            stage_records(tmp / "run.json", output, expected_sha=SHA, actions_run_id=42, attempt=2)
        assert not list(other.iterdir())


def test_write_failure_quarantines_stage_and_does_not_claim_ready() -> None:
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        run_file = _write(tmp, example_run())
        out = tmp / "publish"
        with (
            patch(
                "scripts.ci_regression_publish._write_once",
                side_effect=PermissionError("fake write failed"),
            ),
            pytest.raises(MetricsError, match="staging failed"),
        ):
            stage_records(run_file, out, expected_sha=SHA, actions_run_id=42, attempt=2)
        assert not out.exists()
        assert not list(tmp.glob(".regression-stage-*"))


def test_cli_reports_blocked_for_missing_real_run(tmp_path: Path, capsys: Any) -> None:
    result = main(
        [
            "--run",
            str(tmp_path / "missing-run.json"),
            "--out",
            str(tmp_path / "publish"),
            "--expected-sha",
            SHA,
            "--actions-run-id",
            "42",
            "--attempt",
            "2",
        ]
    )
    assert result == 2
    assert capsys.readouterr().err.startswith("BLOCKED:")
    assert not (tmp_path / "publish").exists()


def test_failed_or_noncontiguous_repeat_is_not_eligible() -> None:
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        bad = example_run()
        attempts = bad["scenarios"][0]["cases"][0]["attempts"]
        attempts[1]["verdict"] = "FAIL"
        with pytest.raises(MetricsError, match="non-passing"):
            stage_records(
                _write(tmp, bad), tmp / "failed", expected_sha=SHA, actions_run_id=42, attempt=2
            )
        bad = example_run()
        bad["scenarios"][0]["cases"][0]["attempts"][2]["repeat"] = 4
        with pytest.raises(MetricsError, match="contiguous"):
            stage_records(
                _write(tmp, bad), tmp / "skipped", expected_sha=SHA, actions_run_id=42, attempt=2
            )
        assert not (tmp / "failed").exists()
        assert not (tmp / "skipped").exists()


def test_non_hex_identity_is_rejected_before_path_creation() -> None:
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        report = _write(tmp, example_run())
        with (
            patch("scripts.ci_regression_publish._identity", return_value="../escaped"),
            pytest.raises(MetricsError, match="unsafe metric record identity"),
        ):
            stage_records(report, tmp / "publish", expected_sha=SHA, actions_run_id=42, attempt=2)
        assert not (tmp / "publish").exists()
        assert not (tmp / "escaped.json").exists()


def test_cli_scalar_json_returns_bounded_blocked(tmp_path: Path, capsys: Any) -> None:
    path = tmp_path / "scalar.json"
    path.write_text("null")
    args = [
        "--run",
        str(path),
        "--out",
        str(tmp_path / "publish"),
        "--expected-sha",
        SHA,
        "--actions-run-id",
        "42",
        "--attempt",
        "2",
    ]
    assert main(args) == 2
    assert capsys.readouterr().err.startswith("BLOCKED:")


def test_empty_sibling_scenario_cannot_disappear_from_published_metrics() -> None:
    """A green wrapper with an unfinished scenario is never upload-ready."""
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        report = example_run()
        report["scenarios"].append({"id": "unfinished-sibling", "verdict": "PASS", "cases": []})
        with pytest.raises(MetricsError, match="empty scenario case"):
            stage_records(
                _write(tmp, report),
                tmp / "publish",
                expected_sha=SHA,
                actions_run_id=42,
                attempt=2,
            )
        assert not (tmp / "publish").exists()


def test_cli_surfaces_cleanup_error_without_ready_claim(tmp_path: Path, capsys: Any) -> None:
    """Both an original write failure and a failed cleanup stay visible."""
    source = _write(tmp_path, example_run())
    output = tmp_path / "publish"
    with (
        patch(
            "scripts.ci_regression_publish._write_once",
            side_effect=PermissionError("fake denied write"),
        ),
        patch(
            "scripts.ci_regression_publish.shutil.rmtree",
            side_effect=PermissionError("fake denied cleanup"),
        ),
    ):
        status = main(
            [
                "--run",
                str(source),
                "--out",
                str(output),
                "--expected-sha",
                SHA,
                "--actions-run-id",
                "42",
                "--attempt",
                "2",
            ]
        )
    assert status == 2
    stderr = capsys.readouterr().err
    assert "BLOCKED: metric publication staging failed" in stderr
    assert "BLOCKED cleanup: metric staging cleanup failed at" in stderr
    assert "PermissionError" in stderr
    assert "READY_FOR_UPLOAD" not in stderr
    assert not output.exists()


def test_passing_sibling_without_active_case_cannot_disappear() -> None:
    """A probation-only sibling must not silently vanish from published history."""
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        report = example_run()
        report["scenarios"].append(
            {
                "id": "not-yet-measured",
                "verdict": "PASS",
                "cases": [
                    {
                        "id": "probation",
                        "status": "probation",
                        "verdict": "PASS",
                        "attempts": [],
                    }
                ],
            }
        )
        with pytest.raises(MetricsError, match="no active case metrics"):
            stage_records(
                _write(tmp, report),
                tmp / "publish",
                expected_sha=SHA,
                actions_run_id=42,
                attempt=2,
            )
        assert not (tmp / "publish").exists()


@pytest.mark.parametrize("status", ["probation", "quarantined", "retired"])
def test_non_active_physical_attempt_is_not_silently_excluded(status: str) -> None:
    """A green active case cannot hide a paid attempt in a non-active sibling."""
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        report = example_run()
        report["scenarios"][0]["cases"].append(
            {
                "id": "not-eligible",
                "status": status,
                "verdict": "FAIL",
                "attempts": [
                    {
                        "repeat": 1,
                        "verdict": "FAIL",
                        "metrics": {
                            "model_calls": 2,
                            "input_tokens": 150,
                            "output_tokens": 40,
                            "cost_usd": 0.01,
                        },
                    }
                ],
            }
        )
        output = tmp / "publish"
        with pytest.raises(MetricsError, match="non-active physical attempts"):
            stage_records(
                _write(tmp, report),
                output,
                expected_sha=SHA,
                actions_run_id=42,
                attempt=2,
            )
        assert not output.exists()


@pytest.mark.parametrize("retry", [1, -1, True, "0"])
def test_direct_publisher_refuses_unaccounted_retry_marker(retry: Any) -> None:
    """Direct run.json callers cannot bypass the producer's retry refusal."""
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        report = example_run()
        report["scenarios"][0]["cases"][0]["attempts"][0]["retry"] = retry
        output = tmp / "publish"
        with pytest.raises(MetricsError, match="physical retry"):
            stage_records(
                _write(tmp, report),
                output,
                expected_sha=SHA,
                actions_run_id=42,
                attempt=2,
            )
        assert not output.exists()


@pytest.mark.parametrize(
    ("has_attempts", "attempts"),
    [(False, None), (True, None), (True, {}), (True, "unknown")],
)
def test_excluded_case_without_explicit_zero_attempts_is_not_publishable(
    has_attempts: bool, attempts: Any
) -> None:
    """Missing or malformed attempt evidence cannot prove zero physical cost."""
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        report = example_run()
        case: dict[str, Any] = {
            "id": "not-verified",
            "status": "probation",
            "verdict": "BLOCKED",
        }
        if has_attempts:
            case["attempts"] = attempts
        report["scenarios"][0]["cases"].append(case)
        output = tmp / "publish"
        with pytest.raises(MetricsError, match="non-active physical attempts"):
            stage_records(
                _write(tmp, report),
                output,
                expected_sha=SHA,
                actions_run_id=42,
                attempt=2,
            )
        assert not output.exists()


def test_non_active_case_without_physical_attempts_stays_excluded() -> None:
    """A documented, unexecuted probation case has no hidden spend."""
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        report = example_run()
        report["scenarios"][0]["cases"].append(
            {"id": "not-yet-run", "status": "probation", "verdict": "BLOCKED", "attempts": []}
        )
        ready = stage_records(
            _write(tmp, report),
            tmp / "publish",
            expected_sha=SHA,
            actions_run_id=42,
            attempt=2,
        )
        assert ready["record_count"] == 1


def test_unknown_case_status_never_silently_disappears() -> None:
    with tempfile.TemporaryDirectory() as root:
        tmp = Path(root)
        report = example_run()
        report["scenarios"][0]["cases"].append(
            {"id": "unclassified", "status": "unknown", "verdict": "PASS"}
        )
        with pytest.raises(MetricsError, match="unknown case status"):
            stage_records(
                _write(tmp, report),
                tmp / "publish",
                expected_sha=SHA,
                actions_run_id=42,
                attempt=2,
            )


def test_io_failure_reports_errno_without_private_path(tmp_path: Path, capsys: Any) -> None:
    """Expose ENOSPC while never leaking private paths into Nightly logs."""
    source = _write(tmp_path, example_run())
    with patch(
        "scripts.ci_regression_publish._write_once",
        side_effect=OSError(errno.ENOSPC, "No space left on device", "/private/secret.txt"),
    ):
        result = main(
            [
                "--run",
                str(source),
                "--out",
                str(tmp_path / "publish"),
                "--expected-sha",
                SHA,
                "--actions-run-id",
                "42",
                "--attempt",
                "2",
            ]
        )
    assert result == 2
    stderr = capsys.readouterr().err
    assert "BLOCKED: metric publication staging failed" in stderr
    assert f"errno={errno.ENOSPC}" in stderr
    assert "No space left on device" in stderr
    assert "/private/secret.txt" not in stderr
    assert not (tmp_path / "publish").exists()


def test_racing_empty_output_directory_is_never_replaced(tmp_path: Path) -> None:
    """POSIX rename may replace empty directories; mkdir reservation must not."""
    run_file = _write(tmp_path, example_run())
    output = tmp_path / "publish"
    original_mkdir = Path.mkdir

    def racing_mkdir(path: Path, *args: Any, **kwargs: Any) -> None:
        if path == output:
            original_mkdir(path)
            raise FileExistsError(errno.EEXIST, "racing job reserved output")
        original_mkdir(path, *args, **kwargs)

    with (
        patch.object(Path, "mkdir", new=racing_mkdir),
        pytest.raises(MetricsError, match="staging failed"),
    ):
        stage_records(run_file, output, expected_sha=SHA, actions_run_id=42, attempt=2)
    assert output.is_dir()
    assert not list(output.iterdir())
    assert not list(tmp_path.glob(".regression-stage-*"))


def test_failed_final_move_removes_reserved_output(tmp_path: Path) -> None:
    """A failed records/ move never leaves a publishable partial directory."""
    run_file = _write(tmp_path, example_run())
    output = tmp_path / "publish"

    def fail_move(source: Any, destination: Any) -> None:
        assert Path(source).name == "records"
        assert Path(destination) == output / "records"
        assert (output / ".publish-incomplete").is_file()
        raise OSError(errno.ENOSPC, "No space left on device")

    with (
        patch("scripts.ci_regression_publish.os.rename", side_effect=fail_move),
        pytest.raises(MetricsError, match="staging failed"),
    ):
        stage_records(run_file, output, expected_sha=SHA, actions_run_id=42, attempt=2)
    assert not output.exists()
    assert not list(tmp_path.glob(".regression-stage-*"))


def _measurement_payload(run_id: str = "actions-42-2", sha: str = SHA) -> dict[str, Any]:
    """A joined #2052 ledger matching example_run's identity."""
    pin = {
        "sha": sha,
        "case_hash": HASH,
        "platform": "linux",
        "backend": "fake",
        "agent": "fake",
        "model": "fixed-test-model",
        "prompt_version": "v1",
        "judge_model": None,
        "rubric_version": None,
        "judge_prompt_version": None,
        "judge_min_score": None,
    }
    report = {
        "run_id": run_id,
        "sha": sha,
        "tier": "weekly",
        "evidence_pin": pin,
        "verdict": "PASS",
        "cases": [
            {
                "id": "respond-once",
                "evidence_pin": dict(pin),
                "status": "active",
                "verdict": "PASS",
                "attempts": [
                    {
                        "repeat": repeat,
                        "retry": 0,
                        "verdict": "PASS",
                        "hard_failure": False,
                        "metrics": {
                            "model_calls": 1,
                            "input_tokens": 100,
                            "output_tokens": 20,
                            "wall_seconds": 1.2,
                        },
                    }
                    for repeat in (1, 2, 3)
                ],
            }
        ],
    }
    return join_task_measurements(
        [("core-confidence", report)],
        sha=sha,
        tier="weekly",
        run_id=run_id,
        started_at="2026-10-23T10:00:00Z",
        finished_at="2026-10-23T11:00:00Z",
        environment={
            "os_version": "test-linux",
            "architecture": "x86_64",
            "runner_class": "fake-runner",
        },
        environment_id="synthetic-linux-1",
        price_revision=None,
        measurement_source="status_inference_live-v1",
    )


def test_stage_records_carries_the_measurement_ledger(tmp_path: Path) -> None:
    run = _write(tmp_path, example_run())
    measurement = tmp_path / "measurement.json"
    measurement.write_text(json.dumps(_measurement_payload()))
    out = tmp_path / "staged"
    result = stage_records(
        run,
        out,
        expected_sha=SHA,
        actions_run_id=42,
        attempt=2,
        measurement_file=measurement,
    )
    assert result["measurement_staged"] is True
    staged = json.loads((out / "measurement.json").read_text(encoding="utf-8"))
    assert staged["cases"]["core-confidence/respond-once"]["qualified"] is True
    # The staged artifact keeps sanitized evidence only.
    assert "PRIVATE" not in json.dumps(staged)


def test_stage_records_refuses_a_mismatched_measurement_ledger(tmp_path: Path) -> None:
    run = _write(tmp_path, example_run())
    measurement = tmp_path / "measurement.json"
    measurement.write_text(json.dumps(_measurement_payload(run_id="actions-99-1")))
    with pytest.raises(MetricsError, match="does not match this Actions run"):
        stage_records(
            run,
            tmp_path / "staged",
            expected_sha=SHA,
            actions_run_id=42,
            attempt=2,
            measurement_file=measurement,
        )
