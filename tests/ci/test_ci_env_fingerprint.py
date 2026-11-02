"""Tests for cadence environment fingerprinting and drift detection (#2098)."""

from __future__ import annotations

import copy
import json
import os
import subprocess
from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from scripts.ci_cadence import Decision, weekly
from scripts.ci_env_fingerprint import (
    SCHEMA,
    UNVERIFIED,
    compare_environment,
    environment_digest,
    main,
    sanitize_value,
    validate_fingerprint,
)
from tests.scenarios.report import render_scenario
from tests.scenarios.schema import Case as YamlCase
from tests.scenarios.schema import Scenario as YamlScenario
from tests.scenarios.schema import _semantic_hash
from tests.scenarios.test_vote import PIN, TODAY, attempt
from tests.scenarios.vote import (
    DEFAULT_HARD_INVARIANTS,
    Case,
    vote_case,
    vote_scenario,
)

FIXTURE_PINNED: dict[str, Any] = {
    "schema": SCHEMA,
    "os": {
        "name": "linux",
        "release": "6.8.0-45-generic",
        "version": "#45-Ubuntu SMP PREEMPT_DYNAMIC",
        "machine": "x86_64",
    },
    "kernel": "6.8.0-45-generic",
    "python": {
        "implementation": "CPython",
        "version": "3.12.3",
    },
    "uv": {
        "version": "uv 0.5.21 (3.12.3)",
    },
    "lockfile_sha256": "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855",
    "browser": {
        "chromium_version": "Chromium 131.0.6778.85",
    },
    "connectors": {
        "eventkit": "0.1.0",
    },
    "runner": {
        "labels": ["linux", "ppma-gate", "self-hosted", "x64"],
    },
    "capacity": {
        "cpu_count": 8,
        "free_disk_gb": 120.5,
    },
}


def test_fingerprint_schema_validation() -> None:
    """A valid environment matches SCHEMA and contains all required fields."""
    valid, err = validate_fingerprint(FIXTURE_PINNED)
    assert valid is True
    assert err == ""

    # Missing required field
    corrupt = copy.deepcopy(FIXTURE_PINNED)
    del corrupt["browser"]
    valid, err = validate_fingerprint(corrupt)
    assert valid is False
    assert "browser" in err

    # Wrong schema
    bad_schema = copy.deepcopy(FIXTURE_PINNED)
    bad_schema["schema"] = "invalid-v2"
    valid, err = validate_fingerprint(bad_schema)
    assert valid is False
    assert "invalid schema" in err


def test_sanitize_secrets_and_user_paths() -> None:
    """Sanitize removes secret-like keys and redacts absolute user directories."""
    raw = {
        "github_token": "dummy_token_123",
        "api_key": "dummy_key_456",
        "nested": {
            "auth_password": "dummy_password",
            "working_dir": "/Users/someone/workspace/repo",
            "linux_dir": "/home/runner/work/repo",
        },
        "safe_property": "safe_value",
    }
    cleaned = sanitize_value(raw)
    assert "github_token" not in cleaned
    assert "api_key" not in cleaned
    assert "auth_password" not in cleaned["nested"]
    assert cleaned["nested"]["working_dir"] == "<user-home>/workspace/repo"
    assert cleaned["nested"]["linux_dir"] == "<user-home>/work/repo"
    assert cleaned["safe_property"] == "safe_value"


def test_environment_digest_and_drift_matching() -> None:
    """Identical environments produce MATCH, zero diff, and identical digests."""
    actual = copy.deepcopy(FIXTURE_PINNED)
    # Differing capacity observations do not cause drift or change digest
    actual["capacity"]["free_disk_gb"] = 99.9
    actual["capacity"]["cpu_count"] = 16

    digest_pinned = environment_digest(FIXTURE_PINNED)
    digest_actual = environment_digest(actual)

    assert digest_pinned != UNVERIFIED
    assert digest_pinned == digest_actual

    comp = compare_environment(actual, FIXTURE_PINNED)
    assert comp["drift"] is False
    assert comp["status"] == "MATCH"
    assert comp["diff"] == {}
    assert comp["actual_digest"] == digest_pinned


def test_environment_drift_detection_single_field() -> None:
    """A changed python, browser, or OS field produces DRIFT and diff."""
    # Test browser drift
    browser_drift = copy.deepcopy(FIXTURE_PINNED)
    browser_drift["browser"]["chromium_version"] = "Chromium 132.0.0.0"

    comp = compare_environment(browser_drift, FIXTURE_PINNED)
    assert comp["drift"] is True
    assert comp["status"] == "DRIFT"
    assert "browser" in comp["diff"]
    assert comp["diff"]["browser"]["actual"] == {"chromium_version": "Chromium 132.0.0.0"}

    # Test python drift
    py_drift = copy.deepcopy(FIXTURE_PINNED)
    py_drift["python"]["version"] = "3.13.0"
    comp_py = compare_environment(py_drift, FIXTURE_PINNED)
    assert comp_py["drift"] is True
    assert "python" in comp_py["diff"]


def test_unverified_field_marks_digest_unverified() -> None:
    """Missing or unverified fields mark digest unverified and trigger drift."""
    unverified_env = copy.deepcopy(FIXTURE_PINNED)
    unverified_env["browser"]["chromium_version"] = UNVERIFIED

    digest = environment_digest(unverified_env)
    assert digest == UNVERIFIED

    comp = compare_environment(unverified_env, FIXTURE_PINNED)
    assert comp["drift"] is True
    assert comp["actual_digest"] == UNVERIFIED


def test_env_sensitive_case_behavior_on_drift() -> None:
    """On environment drift, env_sensitive cases become NOT_COMPARABLE."""
    pin_env = replace(PIN, case_hash="1" * 64)
    pin_norm = replace(PIN, case_hash="2" * 64)

    env_case = Case(
        "gui-drag-drop",
        "active",
        "state",
        1,
        (replace(attempt(1), pin=pin_env),),
        env_sensitive=True,
    )
    normal_case = Case(
        "pure-logic-case",
        "active",
        "state",
        1,
        (replace(attempt(1), pin=pin_norm),),
        env_sensitive=False,
    )

    # Without drift: both PASS
    vote_env_nodrift = vote_case(env_case, pin_env, today=TODAY, tier="nightly", env_drift=False)
    assert vote_env_nodrift.verdict == "PASS"
    assert vote_env_nodrift.counted is True

    vote_norm_nodrift = vote_case(
        normal_case, pin_norm, today=TODAY, tier="nightly", env_drift=False
    )
    assert vote_norm_nodrift.verdict == "PASS"

    # With drift: env_case is NOT_COMPARABLE; normal_case stays PASS
    vote_env_drift = vote_case(env_case, pin_env, today=TODAY, tier="nightly", env_drift=True)
    assert vote_env_drift.verdict == "NOT_COMPARABLE"
    assert vote_env_drift.counted is False
    assert vote_env_drift.reason == "environment_drift"

    vote_norm_drift = vote_case(normal_case, pin_norm, today=TODAY, tier="nightly", env_drift=True)
    assert vote_norm_drift.verdict == "PASS"
    assert vote_norm_drift.counted is True

    # Scenario vote with drift: normal_case counted passes scenario, env_case does not block
    scenario = vote_scenario(
        (vote_env_drift, vote_norm_drift),
        tier="nightly",
        expected_case_ids=("gui-drag-drop", "pure-logic-case"),
    )
    assert scenario.verdict == "PASS"
    assert scenario.counted == 1
    assert scenario.not_counted == 1


def test_scenario_report_baseline_key_incorporates_environment_digest() -> None:
    """When env_sensitive is True, report includes baseline_key with environment_digest."""
    env_case = Case(
        "gui-editor-case",
        "active",
        "state",
        1,
        (attempt(1),),
        env_sensitive=True,
    )
    env_digest = environment_digest(FIXTURE_PINNED)
    vote = vote_case(env_case, PIN, today=TODAY, tier="weekly", env_drift=False)
    scenario_vote = vote_scenario((vote,), tier="weekly", expected_case_ids=("gui-editor-case",))

    report = render_scenario(
        scenario_vote,
        (env_case,),
        PIN,
        run_id="run-weekly-123",
        expected_case_ids=("gui-editor-case",),
        required_invariants=DEFAULT_HARD_INVARIANTS,
        assessed_on=TODAY,
        tier="weekly",
        environment_digest=env_digest,
        environment_drift=False,
    )

    case_entry = report["cases"][0]
    assert case_entry["env_sensitive"] is True
    assert case_entry["baseline_key"] == {
        "case_hash": PIN.case_hash,
        "environment_digest": env_digest,
    }
    assert report["environment_digest"] == env_digest


def test_weekly_checkpoint_blocked_on_environment_drift() -> None:
    """A drifted environment blocks the Weekly checkpoint with BLOCKED (environment)."""
    night_pass = Decision("PASS", "nightly pass", PIN.sha)
    good_receipt = {
        "sha": PIN.sha,
        "verified": True,
        "run_id": 100,
        "attempt": 1,
        "completed_at": "2026-10-27T02:00:00+00:00",
        "nightly_run_id": 99,
        "verified_nightly_run_id": 99,
        "artifact_sha256": "a" * 64,
        "manifest_sha256": "b" * 64,
        "steps": {"scenarios": "success", "soak": "success", "live": "success"},
        "environment_digest": "c" * 64,
        "environment_drift": False,
    }

    # Matches expected digest: PASS
    pass_dec = weekly(
        good_receipt,
        sha=PIN.sha,
        night=night_pass,
        checkpoint_date="2026-10-27",
        expected_environment_digest="c" * 64,
    )
    assert pass_dec.state == "PASS"

    # Environment drift flag is True: BLOCKED (environment)
    drift_receipt = copy.deepcopy(good_receipt)
    drift_receipt["environment_drift"] = True
    drift_dec = weekly(
        drift_receipt,
        sha=PIN.sha,
        night=night_pass,
        checkpoint_date="2026-10-27",
    )
    assert drift_dec.state == "BLOCKED"
    assert drift_dec.reason == "BLOCKED (environment)"

    # Environment digest unverified: BLOCKED (environment)
    unver_receipt = copy.deepcopy(good_receipt)
    unver_receipt["environment_digest"] = UNVERIFIED
    unver_dec = weekly(
        unver_receipt,
        sha=PIN.sha,
        night=night_pass,
        checkpoint_date="2026-10-27",
    )
    assert unver_dec.state == "BLOCKED"
    assert unver_dec.reason == "BLOCKED (environment)"

    # Digest differs from expected: BLOCKED (environment)
    mismatch_dec = weekly(
        good_receipt,
        sha=PIN.sha,
        night=night_pass,
        checkpoint_date="2026-10-27",
        expected_environment_digest="d" * 64,
    )
    assert mismatch_dec.state == "BLOCKED"
    assert mismatch_dec.reason == "BLOCKED (environment)"


def test_yaml_case_declares_env_sensitive(tmp_path: Path) -> None:
    """env_sensitive can be declared in case.yaml, validates offline, and preserves case_hash."""
    scen = YamlScenario.model_validate(
        {
            "id": "case-family",
            "title": "Test family",
            "goal": "A concrete goal that can be verified",
            "family": "core",
            "owner": "@owner",
            "status": "active",
            "floor": "nightly",
            "hard_invariants": "default",
        }
    )
    raw = {
        "id": "gui-click-test",
        "title": "One concrete path",
        "tier": "nightly",
        "status": "probation",
        "differs_by": "state",
        "platforms": ["linux"],
        "backends": ["any"],
        "budget": {"calls": 2, "minutes": 2},
        "setup": {"profile": "fake"},
        "steps": [{"request": "Synthetic request"}],
        "predicates": [{"ledger": {"kind": "decision", "count": ">=1"}}],
        "fixtures": ["fixtures/data.json"],
        "env_sensitive": True,
    }
    c1 = YamlCase.model_validate(raw)
    assert c1.env_sensitive is True

    raw_no_env = dict(raw)
    raw_no_env["env_sensitive"] = False
    c2 = YamlCase.model_validate(raw_no_env)
    assert c2.env_sensitive is False

    # env_sensitive is ignored in case_hash so hash remains stable
    fixture_file = tmp_path / "fixtures" / "data.json"
    fixture_file.parent.mkdir(parents=True)
    fixture_file.write_text("{}", encoding="utf-8")
    hash1 = _semantic_hash(scen, c1, [fixture_file], tmp_path, without_identity=False)
    hash2 = _semantic_hash(scen, c2, [fixture_file], tmp_path, without_identity=False)
    assert hash1 == hash2
    h1_no_id = _semantic_hash(scen, c1, [fixture_file], tmp_path, without_identity=True)
    h2_no_id = _semantic_hash(scen, c2, [fixture_file], tmp_path, without_identity=True)
    assert h1_no_id == h2_no_id


def test_cli_capture_and_check(tmp_path: Path) -> None:
    """CLI capture writes valid env.json and check validates against pinned."""
    pinned_path = tmp_path / "cadence-environment.json"
    pinned_path.write_text(json.dumps(FIXTURE_PINNED), encoding="utf-8")

    out_path = tmp_path / "env.json"
    actual_path = tmp_path / "actual.json"
    actual_path.write_text(json.dumps(FIXTURE_PINNED), encoding="utf-8")

    gh_output = tmp_path / "github_output"

    code = main(
        [
            "check",
            "--pinned",
            str(pinned_path),
            "--actual",
            str(actual_path),
            "--out",
            str(out_path),
            "--github-output",
            str(gh_output),
        ]
    )
    assert code == 0
    assert out_path.is_file()
    output_content = gh_output.read_text(encoding="utf-8")
    assert "drift=false" in output_content
    assert "status=MATCH" in output_content


def test_env_sensitive_hard_invariant_precedence_on_drift() -> None:
    """Hard invariant failures take precedence over environment drift (#2098 F1)."""
    # Attempt with failed hard invariant
    failed_attempt = replace(
        attempt(1),
        hard_invariants={"flow_policy": False},
    )
    env_case = Case(
        "gui-hard-invariant-fail",
        "active",
        "state",
        1,
        (failed_attempt,),
        env_sensitive=True,
    )
    vote = vote_case(
        env_case,
        PIN,
        today=TODAY,
        tier="nightly",
        env_drift=True,
    )
    assert vote.verdict == "FAIL"
    assert vote.counted is True
    assert vote.reason == "hard_invariant"
    assert vote.hard_failure is True


def test_validate_fingerprint_rejects_secrets() -> None:
    """validate_fingerprint returns invalid if secret-like keys are present (#2098 F7)."""
    leaked = copy.deepcopy(FIXTURE_PINNED)
    leaked["api_key"] = "leaked_secret"
    valid, err = validate_fingerprint(leaked)
    assert valid is False
    assert "secret key 'api_key'" in err


def test_cli_check_missing_actual_file(tmp_path: Path) -> None:
    """CLI check returns 1 when --actual file does not exist (#2098 F8)."""
    pinned_path = tmp_path / "cadence-environment.json"
    pinned_path.write_text(json.dumps(FIXTURE_PINNED), encoding="utf-8")
    nonexistent = tmp_path / "nonexistent.json"

    code = main(["check", "--pinned", str(pinned_path), "--actual", str(nonexistent)])
    assert code == 1


def test_get_capacity_unverified_on_oserror() -> None:
    """get_capacity returns UNVERIFIED on disk errors (#2098 F10)."""
    from scripts.ci_env_fingerprint import get_capacity

    cap = get_capacity(Path("/nonexistent/directory/unlikely/to/exist"))
    assert cap["free_disk_gb"] == UNVERIFIED


def test_case_verdicts_accepts_not_comparable_rows() -> None:
    """_case_verdicts accepts NOT_COMPARABLE rows on drift (#2098 F14)."""
    from scripts.ci_weekly_proof import _case_verdicts

    rows = [
        {
            "scenario_id": "gui-controls",
            "case_id": "settings-controls",
            "counts": False,
            "repeat": 1,
            "retry": 0,
            "state": "NOT_COMPARABLE",
            "hard_invariant_failed": False,
        }
    ]
    verdicts = _case_verdicts(rows, repeats=1, planned=1)
    assert len(verdicts) == 1
    assert verdicts[0]["state"] == "NOT_COMPARABLE"
    assert verdicts[0]["counts"] is False


def test_checked_in_settings_controls_declares_env_sensitive() -> None:
    """Checked-in settings-controls case declares env_sensitive (#2098 F17)."""
    from tests.scenarios.schema import Case as YamlCase
    from tests.scenarios.schema import _read_yaml

    case_path = (
        Path(__file__).resolve().parents[2]
        / "tests"
        / "scenarios"
        / "gui-controls"
        / "cases"
        / "settings-controls"
        / "case.yaml"
    )
    loaded = _read_yaml(case_path)
    c = YamlCase.model_validate(loaded)
    assert c.env_sensitive is True


def test_get_browser_version_custom_playwright_browsers_path(
    tmp_path: Path, monkeypatch: Any
) -> None:
    """get_browser_version prioritizes PLAYWRIGHT_BROWSERS_PATH (#2098 F23)."""
    import stat

    from scripts.ci_env_fingerprint import get_browser_version

    custom_pw = tmp_path / "custom-pw"
    chrome_bin = custom_pw / "chromium-1234" / "chrome-linux" / "chrome"
    chrome_bin.parent.mkdir(parents=True)
    chrome_bin.write_text("#!/bin/sh\necho 'Chromium 131.0.6778.99 custom'\n", encoding="utf-8")
    chrome_bin.chmod(chrome_bin.stat().st_mode | stat.S_IEXEC)

    monkeypatch.setenv("PLAYWRIGHT_BROWSERS_PATH", str(custom_pw))
    monkeypatch.delenv("PPMA_GUI_CHROMIUM", raising=False)

    info = get_browser_version()
    assert info["chromium_version"] == "131.0.6778.99"


def test_case_verdicts_drift_with_hard_failure_coexisting() -> None:
    """A hard failure on a drifted env_sensitive case preserves hard failure verdict (#2098 F24)."""
    from scripts.ci_weekly_proof import _case_verdicts

    rows = [
        {
            "scenario_id": "gui-controls",
            "case_id": "settings-controls",
            "counts": True,
            "repeat": 1,
            "retry": 0,
            "state": "NOT_COMPARABLE",
            "hard_invariant_failed": False,
        },
        {
            "scenario_id": "gui-controls",
            "case_id": "settings-controls",
            "counts": True,
            "repeat": 2,
            "retry": 0,
            "state": "FAIL",
            "hard_invariant_failed": True,
        },
        {
            "scenario_id": "gui-controls",
            "case_id": "settings-controls",
            "counts": True,
            "repeat": 3,
            "retry": 0,
            "state": "NOT_COMPARABLE",
            "hard_invariant_failed": False,
        },
    ]
    verdicts = _case_verdicts(rows, repeats=3, planned=3)
    assert len(verdicts) == 1
    assert verdicts[0]["state"] == "FAIL"
    assert verdicts[0]["hard_failures"] == 1
    assert verdicts[0]["counts"] is True


def test_cli_check_returns_two_on_drift(tmp_path: Path) -> None:
    """CLI check returns 2 when environment drifts (#2098 F28)."""
    pinned_path = tmp_path / "pinned.json"
    pinned_path.write_text(json.dumps(FIXTURE_PINNED), encoding="utf-8")
    actual_path = tmp_path / "actual.json"
    drifted = copy.deepcopy(FIXTURE_PINNED)
    drifted["kernel"] = "different-kernel"
    actual_path.write_text(json.dumps(drifted), encoding="utf-8")

    code = main(["check", "--pinned", str(pinned_path), "--actual", str(actual_path)])
    assert code == 2


def test_cli_check_supports_expected_alias(tmp_path: Path) -> None:
    """CLI check supports --expected alias (#2098 F25)."""
    pinned_path = tmp_path / "pinned.json"
    pinned_path.write_text(json.dumps(FIXTURE_PINNED), encoding="utf-8")
    actual_path = tmp_path / "actual.json"
    actual_path.write_text(json.dumps(FIXTURE_PINNED), encoding="utf-8")

    code = main(["check", "--expected", str(pinned_path), "--actual", str(actual_path)])
    assert code == 0


def test_weekly_fake_old_nightly_tree_fingerprint_is_fail_closed(tmp_path: Path) -> None:
    """A pinned Nightly predating the env module must yield unverified, not crash or PASS."""
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/cadence-evidence.yml"
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
    steps = jobs["weekly_fake"]["steps"]
    script = next(step["run"] for step in steps if step.get("id") == "env")

    # Test both missing-file directions, without invoking uv or any network/model request.
    for name, module_exists, pin_exists in (
        ("old-tree", False, False),
        ("missing-module", False, True),
        ("missing-pin", True, False),
    ):
        candidate = tmp_path / name
        candidate.mkdir()
        if module_exists:
            (candidate / "scripts").mkdir()
            (candidate / "scripts/ci_env_fingerprint.py").write_text("", encoding="utf-8")
        if pin_exists:
            (candidate / "docs/ops").mkdir(parents=True)
            (candidate / "docs/ops/cadence-environment.json").write_text("{}", encoding="utf-8")
        output = candidate / "github-output"
        env = {
            **os.environ,
            "GITHUB_OUTPUT": str(output),
            "RUNNER_TEMP": str(candidate),
            "GITHUB_WORKSPACE": str(candidate),
        }
        result = subprocess.run(
            ["bash", "-c", script],
            cwd=candidate,
            env=env,
            capture_output=True,
            text=True,
            check=False,
            timeout=20,
        )
        assert result.returncode == 0, result.stderr
        lines = output.read_text(encoding="utf-8").splitlines()
        assert "drift=true" in lines
        assert "digest=unverified" in lines


def test_cli_check_non_object_pinned_manifest(tmp_path: Path) -> None:
    """CLI check returns 1 when pinned manifest is not a JSON object (#2098 F41)."""
    pinned_path = tmp_path / "pinned.json"
    pinned_path.write_text(json.dumps(["not", "an", "object"]), encoding="utf-8")
    actual_path = tmp_path / "actual.json"
    actual_path.write_text(json.dumps(FIXTURE_PINNED), encoding="utf-8")

    code = main(["check", "--pinned", str(pinned_path), "--actual", str(actual_path)])
    assert code == 1


def test_cli_check_non_object_actual_manifest(tmp_path: Path) -> None:
    """CLI check returns 1 when actual manifest is not a JSON object."""
    pinned_path = tmp_path / "pinned.json"
    pinned_path.write_text(json.dumps(FIXTURE_PINNED), encoding="utf-8")
    actual_path = tmp_path / "actual.json"
    actual_path.write_text(json.dumps("string-not-object"), encoding="utf-8")

    code = main(["check", "--pinned", str(pinned_path), "--actual", str(actual_path)])
    assert code == 1


def test_nightly_preflight_tarball_fetch_hides_token_from_argv() -> None:
    """The preflight fetch must never put a GitHub token in curl argv (#2098 F44)."""
    workflow = Path(__file__).resolve().parents[2] / ".github/workflows/nightly.yml"
    jobs = yaml.safe_load(workflow.read_text(encoding="utf-8"))["jobs"]
    steps = [
        step
        for job in jobs.values()
        for step in job.get("steps", [])
        if step.get("name") == "Fetch tree for preflight environment fingerprint"
    ]
    assert len(steps) == 1
    script = steps[0]["run"]
    assert "--config -" in script
    assert "printf 'header = " in script
    assert '-H "Authorization: Bearer $GH_TOKEN"' not in script


def test_get_browser_version_no_candidate_returns_none(monkeypatch: Any) -> None:
    """When no browser exists and none requested, return chromium_version None (#2098 F38)."""
    from scripts.ci_env_fingerprint import get_browser_version

    monkeypatch.delenv("PLAYWRIGHT_BROWSERS_PATH", raising=False)
    monkeypatch.delenv("PPMA_GUI_CHROMIUM", raising=False)
    monkeypatch.setenv("PATH", "/nonexistent")

    info = get_browser_version()
    assert info == {"chromium_version": None}


def test_get_browser_version_explicit_missing_returns_unverified(
    monkeypatch: Any,
) -> None:
    """When an explicit browser is requested but fails, return UNVERIFIED."""
    from scripts.ci_env_fingerprint import UNVERIFIED, get_browser_version

    info = get_browser_version(browser_path="/nonexistent/chrome")
    assert info == {"chromium_version": UNVERIFIED}
