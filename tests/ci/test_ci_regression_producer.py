"""Offline producer tests: a run.json exists only when the evidence is complete."""

import json
import os
import stat
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, cast

import pytest

from scripts.ci_regression_measurement import (
    eligible_cohorts,
    join_task_measurements,
    validate_measurement_payload,
)
from scripts.ci_regression_metrics import MetricsError
from scripts.ci_regression_producer import build_run, main, write_run
from scripts.ci_regression_publish import MAX_PUBLISH_RECORDS, stage_records
from tests.scenarios.report import render_scenario as render_trusted_scenario
from tests.scenarios.test_vote import PIN as TRUSTED_PIN
from tests.scenarios.test_vote import TODAY as TRUSTED_TODAY
from tests.scenarios.test_vote import case as trusted_case
from tests.scenarios.vote import DEFAULT_HARD_INVARIANTS, vote_case, vote_scenario

SHA = "a" * 40
HASH = "b" * 64
OTHER_SHA = "c" * 40
RUN_ID = "actions-42-2"

PIN = {
    "sha": SHA,
    "case_hash": HASH,
    "platform": "linux",
    "backend": "openai-compat",
    "agent": "ppma",
    "model": "deepseek-v4.1-flash-1017",
    "prompt_version": "v3",
    "judge_model": "judge-model",
    "rubric_version": "rubric-4",
    "judge_prompt_version": "judge-prompt-2",
    "judge_min_score": 0.8,
}
ENVIRONMENT = {
    "id": "cn-runner-1",
    "os_version": "Ubuntu 24.04",
    "architecture": "x86_64",
    "runner_class": "self-hosted",
}


def attempt(
    repeat: int,
    *,
    retry: int = 0,
    verdict: str = "PASS",
    metrics: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "repeat": repeat,
        "retry": retry,
        "verdict": verdict,
        "metrics": {
            "model_calls": 2,
            "input_tokens": 1000 + repeat,
            "output_tokens": 200 + repeat,
            "wall_seconds": 4.0 + repeat,
            "cost_usd": None,
        }
        if metrics is None
        else metrics,
    }


def case(
    case_id: str = "weekly-trace",
    *,
    status: str = "active",
    verdict: str = "PASS",
    attempts: list[dict[str, Any]] | None = None,
    pin: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "id": case_id,
        "evidence_pin": dict(PIN if pin is None else pin),
        "status": status,
        "differs_by": "state",
        "verdict": verdict,
        "attempts": [attempt(repeat) for repeat in (1, 2, 3)] if attempts is None else attempts,
    }


def report(
    *,
    cases: list[dict[str, Any]] | None = None,
    verdict: str = "PASS",
    sha: str = SHA,
    tier: str = "weekly",
    run_id: str = RUN_ID,
    pin: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "run_id": run_id,
        "sha": sha,
        "tier": tier,
        "assessed_on": "2026-10-27",
        "evidence_pin": dict(PIN if pin is None else pin),
        "verdict": verdict,
        "cases": [case(pin=pin)] if cases is None else cases,
    }


def build(
    reports: list[tuple[str, dict[str, Any]]] | None = None, **overrides: Any
) -> tuple[dict[str, Any], int]:
    arguments: dict[str, Any] = {
        "sha": SHA,
        "tier": "weekly",
        "actions_run_id": 42,
        "attempt": 2,
        "started_at": "2026-10-27T10:00:00Z",
        "finished_at": "2026-10-27T11:00:00Z",
        "environment": ENVIRONMENT,
    }
    arguments.update(overrides)
    return build_run([("core-confidence", report())] if reports is None else reports, **arguments)


def test_a_complete_three_repeat_report_stages_one_redacted_record() -> None:
    run, records = build()
    assert records == 1
    assert run["run_id"] == RUN_ID
    assert run["sha"] == SHA
    assert run["verdict"] == "PASS"
    assert run["judge"] == {"model": "judge-model", "rubric_version": "rubric-4"}
    with tempfile.TemporaryDirectory() as root:
        source = Path(root) / "run.json"
        source.write_text(json.dumps(run))
        staged = stage_records(
            source, Path(root) / "observe", expected_sha=SHA, actions_run_id=42, attempt=2
        )
        assert staged["state"] == "READY_FOR_UPLOAD"
        assert staged["record_count"] == 1
        stored = json.loads(next((Path(root) / "observe" / "records").iterdir()).read_text())
        assert stored["record"]["medians"]["input_tokens"] == 1002
        assert stored["record"]["repeat_count"] == 3


def test_only_allowlisted_report_fields_reach_the_envelope() -> None:
    leaky = report(cases=[case()])
    leaky["private_prompt"] = "PRIVATE_PROMPT"
    leaky["cases"][0]["transcript"] = "RAW_ANSWER"
    leaky["cases"][0]["attempts"][0]["response"] = "RAW_ANSWER"
    run, _ = build([("core-confidence", leaky)])
    text = json.dumps(run)
    assert "PRIVATE_PROMPT" not in text
    assert "RAW_ANSWER" not in text


def test_nightly_plans_one_repeat_and_is_refused() -> None:
    with pytest.raises(MetricsError, match="nightly run plans one"):
        build([("core-confidence", report(tier="nightly"))], tier="nightly")


def test_a_report_from_another_commit_is_stale() -> None:
    with pytest.raises(MetricsError, match="stale scenario report SHA"):
        build([("core-confidence", report(sha=OTHER_SHA))])


def test_a_report_from_another_run_is_refused() -> None:
    with pytest.raises(MetricsError, match="not from the trusted Actions run"):
        build([("core-confidence", report(run_id="actions-42-1"))])


def test_a_non_green_scenario_is_never_publishable() -> None:
    with pytest.raises(MetricsError, match="non-green scenario report"):
        build([("core-confidence", report(verdict="FAIL"))])


def test_a_green_active_case_needs_three_contiguous_repeats() -> None:
    two = [attempt(1), attempt(2)]
    with pytest.raises(MetricsError, match="exactly three contiguous"):
        build([("core-confidence", report(cases=[case(attempts=two)]))])
    gap = [attempt(1), attempt(2), attempt(4)]
    with pytest.raises(MetricsError, match="exactly three contiguous"):
        build([("core-confidence", report(cases=[case(attempts=gap)]))])


@pytest.mark.parametrize("retry_verdict", ["PASS", "FAIL"])
def test_physical_retry_cannot_be_silently_dropped_from_green_baseline(
    retry_verdict: str,
) -> None:
    # A fourth physical attempt spends usage even when its repeat is not a
    # fourth statistical sample. The current envelope has no authenticated
    # retry-inclusive ledger, so publishing the three planned rows is unsafe.
    attempts = [
        attempt(1),
        attempt(2),
        attempt(3),
        attempt(3, retry=1, verdict=retry_verdict),
    ]
    with pytest.raises(MetricsError, match="physical retry stays out of the green envelope"):
        build([("core-confidence", report(cases=[case(attempts=attempts)]))])


@pytest.mark.parametrize("marker", [None, False, True, 0.0, 1.0, "0"])
def test_retry_marker_requires_exact_integer_type(marker: Any) -> None:
    attempts = [attempt(1), attempt(2), attempt(3)]
    attempts[0]["retry"] = marker
    with pytest.raises(MetricsError, match="invalid retry marker"):
        build([("core-confidence", report(cases=[case(attempts=attempts)]))])


@pytest.mark.parametrize("status", ["probation", "quarantined", "retired"])
@pytest.mark.parametrize("retry_verdict", ["PASS", "FAIL"])
def test_non_active_case_retry_blocks_the_entire_run(status: str, retry_verdict: str) -> None:
    # Non-active cases are omitted from the baseline, but their physical
    # attempts still consume resources and cannot be silently discarded.
    excluded = case(
        "shadow-case",
        status=status,
        attempts=[attempt(1, verdict="FAIL"), attempt(1, retry=1, verdict=retry_verdict)],
    )
    with pytest.raises(MetricsError, match="physical retry stays out of the green envelope"):
        build([("core-confidence", report(cases=[case(), excluded]))])


@pytest.mark.parametrize("status", ["probation", "quarantined", "retired"])
@pytest.mark.parametrize("marker", [None, False, True, 0.0, 1.0, "0"])
def test_non_active_case_malformed_retry_marker_blocks_run(status: str, marker: Any) -> None:
    attempts = [attempt(1, verdict="FAIL")]
    attempts[0]["retry"] = marker
    excluded = case("shadow-case", status=status, attempts=attempts)
    with pytest.raises(MetricsError, match="invalid retry marker"):
        build([("core-confidence", report(cases=[case(), excluded]))])


@pytest.mark.parametrize("status", ["probation", "quarantined", "retired"])
def test_non_active_case_with_no_attempts_is_still_excluded(status: str) -> None:
    excluded = case("shadow-case", status=status, attempts=[])
    run, records = build([("core-confidence", report(cases=[case(), excluded]))])
    assert records == 1
    assert [item["id"] for item in run["scenarios"][0]["cases"]] == ["weekly-trace"]


@pytest.mark.parametrize("status", ["probation", "quarantined", "retired"])
def test_non_active_case_missing_attempts_cannot_claim_zero_physical_spend(status: str) -> None:
    # Missing evidence is not the same as an explicit empty list. The case
    # would otherwise disappear from the baseline without accounting for spend.
    excluded = case("shadow-case", status=status, attempts=[])
    del excluded["attempts"]
    with pytest.raises(MetricsError, match="missing attempt evidence"):
        build([("core-confidence", report(cases=[case(), excluded]))])


def test_an_unobserved_token_count_is_refused_not_zeroed() -> None:
    metrics = {
        "model_calls": 2,
        "input_tokens": None,
        "output_tokens": 200,
        "wall_seconds": 4.0,
        "cost_usd": None,
    }
    attempts = [attempt(repeat, metrics=dict(metrics)) for repeat in (1, 2, 3)]
    with pytest.raises(MetricsError, match="missing from the real observation: input_tokens"):
        build([("core-confidence", report(cases=[case(attempts=attempts)]))])


def test_cost_needs_an_identified_cost_model_revision() -> None:
    metrics = {
        "model_calls": 2,
        "input_tokens": 10,
        "output_tokens": 2,
        "wall_seconds": 1.0,
        "cost_usd": 0.01,
    }
    attempts = [attempt(repeat, metrics=dict(metrics)) for repeat in (1, 2, 3)]
    with pytest.raises(MetricsError, match="cost_model revision"):
        build([("core-confidence", report(cases=[case(attempts=attempts)]))])
    run, _ = build(
        [("core-confidence", report(cases=[case(attempts=attempts)]))],
        cost_model_revision="pricing-2026-10",
    )
    assert run["cost_model"] == {"revision": "pricing-2026-10"}


def test_a_case_pin_that_disagrees_with_its_report_is_refused() -> None:
    other = {**PIN, "model": "different-model"}
    with pytest.raises(MetricsError, match="disagrees with its scenario report"):
        build([("core-confidence", report(cases=[case(pin=other)]))])


def test_scenarios_in_one_run_must_share_the_run_identity() -> None:
    other = {**PIN, "agent": "another-agent"}
    with pytest.raises(MetricsError, match="disagree on the run identity pin"):
        build(
            [
                ("core-confidence", report()),
                ("linking-native-app", report(pin=other)),
            ]
        )


def test_duplicate_scenario_identities_are_refused() -> None:
    with pytest.raises(MetricsError, match="duplicate scenario identity"):
        build([("core-confidence", report()), ("core-confidence", report())])


def test_a_green_scenario_without_an_active_case_is_refused() -> None:
    probation = case(status="probation", attempts=[])
    with pytest.raises(MetricsError, match="no active case metrics"):
        build([("core-confidence", report(cases=[probation]))])


@pytest.mark.parametrize("status", ["probation", "quarantined", "retired"])
@pytest.mark.parametrize("verdict", ["PASS", "FAIL", "BLOCKED"])
def test_non_active_first_physical_attempt_blocks_unaccounted_usage(
    status: str, verdict: str
) -> None:
    # Even a first attempt (retry=0) consumes usage. The producer omits
    # non-active cases, so a green envelope cannot silently drop that cost.
    excluded = case(
        "shadow-case",
        status=status,
        verdict=verdict,
        attempts=[attempt(1, verdict=verdict)],
    )
    with pytest.raises(MetricsError, match="non-active physical attempts are ledger-accounted"):
        build([("core-confidence", report(cases=[case(), excluded]))])


def test_the_publisher_record_cap_is_enforced() -> None:
    rows = [case(f"case-{index}") for index in range(MAX_PUBLISH_RECORDS + 1)]
    with pytest.raises(MetricsError, match=f"{MAX_PUBLISH_RECORDS}-record cap"):
        build([("core-confidence", report(cases=rows))])


def test_a_failed_active_case_is_refused_even_when_the_scenario_says_pass() -> None:
    failed = case(verdict="FAIL")
    with pytest.raises(MetricsError, match="non-green active case"):
        build([("core-confidence", report(cases=[failed]))])


def test_the_environment_fingerprint_refuses_unknown_keys() -> None:
    with pytest.raises(MetricsError, match="environment fingerprint needs exactly"):
        build(environment={**ENVIRONMENT, "extra": "typo"})


def test_a_secret_in_a_case_identity_is_refused() -> None:
    with pytest.raises(MetricsError, match="unsafe case identity"):
        build([("core-confidence", report(cases=[case("sk-" + "a" * 40)]))])


def test_a_stale_or_malformed_identity_never_reaches_only_part_of_the_run() -> None:
    malformed = cast("dict[str, Any]", "not a report")
    with pytest.raises(MetricsError):
        build([("core-confidence", report()), ("broken", malformed)])


def test_the_cli_writes_a_new_file_and_refuses_to_overwrite_it() -> None:
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        source = directory / "core-confidence.json"
        source.write_text(json.dumps(report()))
        out = directory / "run.json"
        argv = [
            "--out",
            str(out),
            "--expected-sha",
            SHA,
            "--tier",
            "weekly",
            "--actions-run-id",
            "42",
            "--attempt",
            "2",
            "--started-at",
            "2026-10-27T10:00:00Z",
            "--finished-at",
            "2026-10-27T11:00:00Z",
            "--environment-id",
            "cn-runner-1",
            "--os-version",
            "Ubuntu 24.04",
            "--architecture",
            "x86_64",
            "--runner-class",
            "self-hosted",
            "--scenario",
            "core-confidence",
            str(source),
        ]
        assert main(argv) == 0
        assert json.loads(out.read_text())["verdict"] == "PASS"
        assert main(argv) == 2


def test_the_cli_blocks_on_a_partial_report_without_writing_output() -> None:
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        source = directory / "core-confidence.json"
        source.write_text(json.dumps(report(cases=[case(attempts=[attempt(1)])])))
        out = directory / "run.json"
        assert (
            main(
                [
                    "--out",
                    str(out),
                    "--expected-sha",
                    SHA,
                    "--tier",
                    "weekly",
                    "--actions-run-id",
                    "42",
                    "--attempt",
                    "2",
                    "--started-at",
                    "2026-10-27T10:00:00Z",
                    "--finished-at",
                    "2026-10-27T11:00:00Z",
                    "--environment-id",
                    "cn-runner-1",
                    "--os-version",
                    "Ubuntu 24.04",
                    "--architecture",
                    "x86_64",
                    "--runner-class",
                    "self-hosted",
                    "--scenario",
                    "core-confidence",
                    str(source),
                ]
            )
            == 2
        )
        assert not out.exists()


def test_write_run_never_replaces_an_existing_file() -> None:
    with tempfile.TemporaryDirectory() as root:
        out = Path(root) / "run.json"
        out.write_text("{}")
        with pytest.raises(MetricsError, match="must be a new file"):
            write_run({}, out)
        assert out.read_text() == "{}"


def test_a_failed_write_leaves_no_truncated_envelope() -> None:
    with tempfile.TemporaryDirectory() as root:
        out = Path(root) / "run.json"
        with pytest.raises(MetricsError, match="could not be written"):
            write_run({"bad": object()}, out)
        assert not out.exists()


def test_successful_atomic_publish_leaves_only_a_complete_final_file() -> None:
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        out = directory / "run.json"
        write_run({"complete": True}, out)
        assert json.loads(out.read_text()) == {"complete": True}
        assert not list(directory.glob(".run.json.*.tmp"))


@pytest.mark.parametrize("stderr_error", [BrokenPipeError, ValueError])
@pytest.mark.parametrize("link_fails", [False, True])
def test_cleanup_warning_on_unwritable_stderr_preserves_write_result(
    monkeypatch: pytest.MonkeyPatch,
    stderr_error: type[Exception],
    link_fails: bool,
) -> None:
    """A broken warning stream cannot turn READY into BLOCKED or mask a link error."""
    with tempfile.TemporaryDirectory() as root:
        out = Path(root) / "run.json"
        real_unlink = Path.unlink

        def fail_staging_unlink(path: Path, *args: Any, **kwargs: Any) -> None:
            if path.name.startswith(".run.json.") and path.name.endswith(".tmp"):
                raise PermissionError("injected cleanup failure")
            real_unlink(path, *args, **kwargs)

        def fail_link(_source: Path, _destination: Path) -> None:
            raise OSError("injected link failure")

        class UnwritableStderr:
            def write(self, _text: str) -> int:
                raise stderr_error("injected warning stream failure")

        # Restore sys.stderr before pytest or TemporaryDirectory cleanup uses it.
        with monkeypatch.context() as patch:
            patch.setattr(Path, "unlink", fail_staging_unlink)
            patch.setattr(sys, "stderr", UnwritableStderr())
            if link_fails:
                patch.setattr(os, "link", fail_link)
                with pytest.raises(MetricsError, match="could not be written"):
                    write_run({"complete": True}, out)
            else:
                write_run({"complete": True}, out)

        if link_fails:
            assert not out.exists()
        else:
            assert json.loads(out.read_text()) == {"complete": True}


def test_cleanup_failure_after_publish_keeps_ready(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """A complete final run is not misreported as BLOCKED by unlink failure."""
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        out = directory / "run.json"
        real_unlink = Path.unlink

        def fail_staging_unlink(path: Path, *args: Any, **kwargs: Any) -> None:
            if path.name.startswith(".run.json.") and path.name.endswith(".tmp"):
                raise PermissionError("injected cleanup failure")
            real_unlink(path, *args, **kwargs)

        monkeypatch.setattr(Path, "unlink", fail_staging_unlink)
        write_run({"complete": True}, out)
        assert json.loads(out.read_text()) == {"complete": True}
        assert "WARNING: run.json temporary cleanup failed (PermissionError)" in (
            capsys.readouterr().err
        )
        with pytest.raises(MetricsError, match="must be a new file"):
            write_run({"complete": False}, out)
        assert json.loads(out.read_text()) == {"complete": True}


def test_cleanup_failure_never_masks_a_link_failure(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        out = directory / "run.json"
        real_unlink = Path.unlink

        def fail_staging_unlink(path: Path, *args: Any, **kwargs: Any) -> None:
            if path.name.startswith(".run.json.") and path.name.endswith(".tmp"):
                raise PermissionError("injected cleanup failure")
            real_unlink(path, *args, **kwargs)

        def fail_link(_source: Path, _destination: Path) -> None:
            raise OSError("injected link failure")

        monkeypatch.setattr(Path, "unlink", fail_staging_unlink)
        monkeypatch.setattr(os, "link", fail_link)
        with pytest.raises(MetricsError, match="could not be written"):
            write_run({"complete": True}, out)
        assert not out.exists()
        assert "WARNING: run.json temporary cleanup failed (PermissionError)" in (
            capsys.readouterr().err
        )


def test_published_envelope_has_explicit_readable_mode() -> None:
    if os.name == "nt":
        pytest.skip("POSIX mode bits are not portable to Windows")
    with tempfile.TemporaryDirectory() as root:
        out = Path(root) / "run.json"
        write_run({"complete": True}, out)
        assert stat.S_IMODE(out.stat().st_mode) == 0o644


def test_permission_setup_failure_refuses_to_publish(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        out = directory / "run.json"

        def fail_chmod(_path: Path, _mode: int) -> None:
            raise PermissionError("injected chmod failure")

        monkeypatch.setattr(os, "chmod", fail_chmod)
        with pytest.raises(MetricsError, match="could not be written"):
            write_run({"complete": True}, out)
        assert not out.exists()
        assert not list(directory.glob(".run.json.*.tmp"))


def test_a_racing_writer_cannot_be_overwritten(monkeypatch: pytest.MonkeyPatch) -> None:
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        out = directory / "run.json"
        real_link = os.link

        def racing_link(source: Path, destination: Path) -> None:
            destination.write_text("the other producer won")
            real_link(source, destination)

        monkeypatch.setattr(os, "link", racing_link)
        with pytest.raises(MetricsError, match="could not be written"):
            write_run({"complete": True}, out)
        assert out.read_text() == "the other producer won"
        assert not list(directory.glob(".run.json.*.tmp"))


def test_an_interrupted_serialization_never_creates_the_final_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        out = directory / "run.json"

        def interrupt(_value: Any, stream: Any, **_kwargs: Any) -> None:
            stream.write('{"truncated":')
            raise KeyboardInterrupt

        monkeypatch.setattr(json, "dump", interrupt)
        with pytest.raises(KeyboardInterrupt):
            write_run({"complete": True}, out)
        assert not out.exists()
        assert not list(directory.glob(".run.json.*.tmp"))


def test_killed_writer_leaves_no_final_file_and_retry_succeeds() -> None:
    """An actual terminated child may leave a temp, never a partial run.json."""
    child = (
        "import sys, time\n"
        "from pathlib import Path\n"
        "import scripts.ci_regression_producer as producer\n"
        "def stall(_value, stream, **_kwargs):\n"
        "    stream.write('{\\\"truncated\\\":')\n"
        "    stream.flush()\n"
        "    Path(sys.argv[2]).write_text('ready')\n"
        "    time.sleep(60)\n"
        "producer.json.dump = stall\n"
        "producer.write_run({'complete': True}, Path(sys.argv[1]))\n"
    )
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        out = directory / "run.json"
        ready = directory / "ready"
        proc = subprocess.Popen(
            [sys.executable, "-c", child, str(out), str(ready)],
            cwd=Path(__file__).resolve().parents[2],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
        )
        try:
            deadline = time.monotonic() + 15
            while not ready.exists() and time.monotonic() < deadline:
                if proc.poll() is not None:
                    _, stderr = proc.communicate()
                    pytest.fail(f"writer exited before staging: {stderr.decode(errors='replace')}")
                time.sleep(0.05)
            assert ready.exists(), "writer never reached the interrupted temporary write"
            proc.kill()
            proc.wait(timeout=5)
            assert not out.exists()
            assert list(directory.glob(".run.json.*.tmp"))
            # A stale private temp from the killed writer must not wedge retries.
            write_run({"complete": True}, out)
            assert json.loads(out.read_text()) == {"complete": True}
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5)


def test_a_real_trusted_scenario_report_becomes_a_publishable_run() -> None:
    """The producer consumes the actual render_scenario output, not a fixture only."""
    original = trusted_case("held-out-world", (True, True, True))
    vote = vote_case(original, TRUSTED_PIN, tier="weekly", today=TRUSTED_TODAY)
    summary = vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,))
    rendered = render_trusted_scenario(
        summary,
        (original,),
        TRUSTED_PIN,
        run_id=RUN_ID,
        expected_case_ids=(original.id,),
        required_invariants=DEFAULT_HARD_INVARIANTS,
        assessed_on=TRUSTED_TODAY,
        tier="weekly",
    )
    run, records = build([("core-confidence", rendered)], cost_model_revision="pricing-2026-10")
    assert records == 1
    assert run["agent"] == TRUSTED_PIN.agent
    assert run["model"] == TRUSTED_PIN.model
    assert run["scenarios"][0]["cases"][0]["case_hash"] == TRUSTED_PIN.case_hash
    assert run["scenarios"][0]["cases"][0]["attempts"][0]["repeat"] == 1
    assert len(run["scenarios"][0]["cases"][0]["attempts"]) == 3


def _cli_argv(directory: Path, source: Path, out: Path, *extra: str) -> list[str]:
    return [
        "--out",
        str(out),
        "--expected-sha",
        SHA,
        "--tier",
        "weekly",
        "--actions-run-id",
        "42",
        "--attempt",
        "2",
        "--started-at",
        "2026-10-27T10:00:00Z",
        "--finished-at",
        "2026-10-27T11:00:00Z",
        "--environment-id",
        "cn-runner-1",
        "--os-version",
        "Ubuntu 24.04",
        "--architecture",
        "x86_64",
        "--runner-class",
        "self-hosted",
        *extra,
        "--scenario",
        "core-confidence",
        str(source),
    ]


def test_cli_measurement_out_writes_the_ledger_alongside_the_envelope() -> None:
    """#2052: the joined measurement payload travels with the green envelope."""
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        source = directory / "core-confidence.json"
        source.write_text(json.dumps(report()))
        out = directory / "run.json"
        measurement_out = directory / "measurement.json"
        argv = _cli_argv(
            directory,
            source,
            out,
            "--measurement-out",
            str(measurement_out),
            "--measurement-source",
            "status_inference_live-v1",
        )
        assert main(argv) == 0
        measurement = json.loads(measurement_out.read_text())
        case_row = measurement["cases"]["core-confidence/weekly-trace"]
        assert case_row["qualified"] is True
        assert case_row["totals"]["model_calls"] == 6
        assert case_row["pins"]["measurement_source"] == "status_inference_live-v1"
        # Costs are all unknown in this report, so no price pin is claimed.
        assert case_row["pins"]["price_revision"] == "none"


def test_cli_measurement_out_accounts_the_retry_the_envelope_refuses() -> None:
    """A retry blocks the green envelope but its cost stays visible in the ledger."""
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        source = directory / "core-confidence.json"
        attempts = [attempt(1), attempt(2), attempt(3), attempt(2, retry=1)]
        source.write_text(json.dumps(report(cases=[case(attempts=attempts)])))
        out = directory / "run.json"
        measurement_out = directory / "measurement.json"
        rc = main(
            _cli_argv(
                directory,
                source,
                out,
                "--measurement-out",
                str(measurement_out),
                "--measurement-source",
                "status_inference_live-v1",
            )
        )
        assert rc == 2
        assert not out.exists()
        measurement = json.loads(measurement_out.read_text())
        case_row = measurement["cases"]["core-confidence/weekly-trace"]
        assert len(case_row["physical_attempts"]) == 4
        assert case_row["totals"]["model_calls"] == 8
        assert case_row["qualified"] is True
        assert case_row["metrics"]["model_calls"] == 2


def test_cli_measurement_out_requires_a_pinned_measurement_source() -> None:
    with tempfile.TemporaryDirectory() as root:
        directory = Path(root)
        source = directory / "core-confidence.json"
        source.write_text(json.dumps(report()))
        out = directory / "run.json"
        measurement_out = directory / "measurement.json"
        rc = main(_cli_argv(directory, source, out, "--measurement-out", str(measurement_out)))
        assert rc == 2
        assert not out.exists()
        assert not measurement_out.exists()


def test_a_real_trusted_scenario_report_joins_into_a_qualified_measurement() -> None:
    """The join consumes the actual render_scenario output, not a fixture only."""
    original = trusted_case("held-out-world", (True, True, True))
    vote = vote_case(original, TRUSTED_PIN, tier="weekly", today=TRUSTED_TODAY)
    summary = vote_scenario((vote,), tier="weekly", expected_case_ids=(original.id,))
    rendered = render_trusted_scenario(
        summary,
        (original,),
        TRUSTED_PIN,
        run_id=RUN_ID,
        expected_case_ids=(original.id,),
        required_invariants=DEFAULT_HARD_INVARIANTS,
        assessed_on=TRUSTED_TODAY,
        tier="weekly",
    )
    payload = join_task_measurements(
        [("core-confidence", rendered)],
        sha=TRUSTED_PIN.sha,
        tier="weekly",
        run_id=RUN_ID,
        started_at="2026-10-27T10:00:00Z",
        finished_at="2026-10-27T11:00:00Z",
        environment={
            "os_version": "Ubuntu 24.04",
            "architecture": "x86_64",
            "runner_class": "self-hosted",
        },
        environment_id="cn-runner-1",
        price_revision="pricing-2026-10",
        measurement_source="status_inference_live-v1",
    )
    validate_measurement_payload(payload)
    case_row = payload["cases"]["core-confidence/held-out-world"]
    assert case_row["qualified"] is True
    # The trusted case pins no judge: the rubric pin is explicitly "none".
    assert case_row["pins"]["rubric_revision"] == "none"
    assert case_row["pins"]["case_hash"] == TRUSTED_PIN.case_hash
    assert (
        eligible_cohorts(payload)[0]["medians"]["input_tokens"]
        == case_row["metrics"]["input_tokens"]
    )
