"""Offline contract checks for the non-promoting SHA-pinned Weekly lane (#1284)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest
import yaml  # type: ignore[import-untyped]

WORKFLOW = Path(__file__).resolve().parents[2] / ".github/workflows/cadence-evidence.yml"


def _jobs() -> dict[str, Any]:
    """Parse the actual Actions workflow, never invoking GitHub or a model."""
    workflow = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))
    assert isinstance(workflow, dict)
    return cast(dict[str, Any], workflow["jobs"])


def test_a_release_week_switches_the_tuesday_lane_to_the_biweekly_tier() -> None:
    """One Tuesday lane: weekly on interval weeks, biweekly on release weeks (#1283 D11)."""
    jobs = _jobs()
    tier = jobs["tier"]
    assert tier["if"] == "${{ github.ref == 'refs/heads/main' }}"
    # The classifier only reads: it may not write a ref, tag or gate status.
    assert "permissions" not in tier
    assert tier["outputs"] == {
        "tier": "${{ steps.week.outputs.tier }}",
        "week": "${{ steps.week.outputs.week }}",
    }
    fetch = next(step for step in tier["steps"] if step.get("name", "").startswith("Fetch"))
    assert "ci_cadence_week.py" in fetch["run"]
    assert "--config -" in fetch["run"]  # token stays out of curl argv
    decide = next(step for step in tier["steps"] if step.get("id") == "week")
    # The tier is the run's own created_at, so a delayed start is still its Tuesday,
    # and only a schedule may be a release week (#1284 F1).
    assert "actions/runs/$GITHUB_RUN_ID" in decide["run"]
    assert '["event"]' in decide["run"]
    assert '--event "$event"' in decide["run"]
    assert "scripts.ci_cadence_week" in decide["run"]
    assert "--github-output" in decide["run"]
    for name in ("weekly", "weekly_fake"):
        job = jobs[name]
        assert job["needs"] == ["audit", "tier"]
        assert "needs.tier.result == 'success'" in job["if"]
        assert job["env"]["CADENCE_TIER"] == "${{ needs.tier.outputs.tier }}"
        assert job["permissions"] == {"actions": "read", "contents": "read"}
    # Fail closed: an unknown tier must stop either lane instead of defaulting to one.
    for name in ("weekly", "weekly_fake"):
        steps = {step.get("id"): step for step in jobs[name]["steps"] if step.get("id")}
        assert "unknown cadence tier" in steps["scenarios"]["run"]


def test_weekly_is_pinned_to_authenticated_nightly_not_moving_main() -> None:
    jobs = _jobs()
    audit = jobs["audit"]
    weekly = jobs["weekly"]
    assert audit["outputs"]["sha"] == "${{ steps.select.outputs.sha }}"
    assert "latest_proven_nightly" in next(
        step["run"] for step in audit["steps"] if step.get("id") == "select"
    )
    assert weekly["needs"] == ["audit", "tier"]
    assert "needs.audit.result == 'success'" in weekly["if"]
    assert weekly["env"]["CANDIDATE_SHA"] == "${{ needs.audit.outputs.sha }}"
    fetch = next(step["run"] for step in weekly["steps"] if step.get("id") == "tree")
    assert "tarball/$CANDIDATE_SHA" in fetch
    assert "tarball/main" not in fetch
    assert "--config -" in fetch  # token stays out of curl argv


def test_weekly_executes_full_gate_and_fails_closed_without_scenario_runner() -> None:
    weekly = _jobs()["weekly"]
    steps = {step.get("id"): step for step in weekly["steps"] if step.get("id")}
    # No git in the tarball: the breaking-change gate reads its tags from the API (as ci.yml does).
    assert (
        steps["check"]["run"] == 'make check BREAKING_ARGS="--tags-dir $RUNNER_TEMP/contract-tags"'
    )
    assert "contract-tags" in steps["tags"]["run"]
    assert "set -euo pipefail" in steps["tags"]["run"]
    assert "python3 -I scripts/ci_api.py" in steps["tags"]["run"]
    assert "env -u PYTHONPATH" in steps["tags"]["run"]
    order = [step.get("id") for step in weekly["steps"]]
    assert order.index("tags") < order.index("check")
    tags_dir = "$RUNNER_TEMP/contract-tags"
    assert tags_dir in steps["tags"]["run"]
    assert tags_dir in steps["check"]["run"]
    assert 'python -m tests.scenarios run --tier "$CADENCE_TIER"' in steps["scenarios"]["run"]
    # The lane is named too: the same tier also runs on the Nightly's GUI rehearsal (#2215).
    assert "--lane cadence-evidence.yml/weekly" in steps["scenarios"]["run"]
    # Only when the proven tree knows the flag: this job runs a fetched candidate, not this tree.
    assert "run --help" in steps["scenarios"]["run"]
    assert '${lane_args[@]+"${lane_args[@]}"}' in steps["scenarios"]["run"]
    assert "make soak" in steps["soak"]["run"]
    assert "make live" in steps["live"]["run"]
    assert "steps.scenarios.outcome == 'success'" in steps["soak"]["if"]
    assert "steps.scenarios.outcome == 'success'" in steps["live"]["if"]
    assert "!cancelled()" in steps["live"]["if"]
    assert "steps.soak.outcome == 'success'" in steps["live"]["if"]
    for name in ("check", "scenarios", "soak", "live"):
        assert steps[name].get("continue-on-error") is not True


def test_report_cannot_write_tags_or_authorize_release() -> None:
    weekly = _jobs()["weekly"]
    assert weekly["permissions"] == {"actions": "read", "contents": "read"}
    assert "contents: write" not in WORKFLOW.read_text(encoding="utf-8")
    report = next(
        step
        for step in weekly["steps"]
        if step.get("name") == "Write redacted SHA-bound execution receipt"
    )
    assert "always()" in report["if"]
    assert '"state": "BLOCKED"' in report["run"]
    assert '"weekly_checkpoint": "NOT_AUTHORIZED"' in report["run"]
    assert '"stable_release": "NOT_AUTHORIZED"' in report["run"]
    assert "steps.scenarios.outcome" not in report["run"]
    assert "git/refs" not in WORKFLOW.read_text(encoding="utf-8")
    upload = weekly["steps"][-1]
    assert upload["uses"] == "actions/upload-artifact@v4"
    assert "${{ runner.temp }}/weekly-execution.json" in upload["with"]["path"]
    assert "${{ runner.temp }}/weekly-scenarios/scenario-execution.json" in upload["with"]["path"]
    # Only the receipt is uploaded; a cases/** glob would mix every prior run's
    # attempt artifacts into the evidence bundle (#1286 F4).
    assert "cases/" not in upload["with"]["path"]


def test_the_receipt_names_why_the_lane_did_not_pass() -> None:
    """#1922: "declared step failed" is not a cause; the receipt carries the case and check."""
    weekly = _jobs()["weekly"]
    receipt = next(
        step
        for step in weekly["steps"]
        if step.get("name") == "Write redacted SHA-bound execution receipt"
    )
    # The pre-fetch and contract-tag steps were missing from the step map entirely, so a
    # failed Electron/stable fetch left no trace in the receipt.
    assert receipt["env"]["STABLE"] == "${{ steps.stable.outcome }}"
    assert receipt["env"]["TAGS"] == "${{ steps.tags.outcome }}"
    assert '"STABLE"' in receipt["run"]
    assert '"TAGS"' in receipt["run"]
    # Scenario rows and soak checks are read, not re-derived, and bounded before upload.
    assert '"causes"' in receipt["run"]
    assert "scenario-execution.json" in receipt["run"]
    assert "weekly-soak" in receipt["run"]
    assert "hard_invariant_failed" in receipt["run"]
    assert "Why it did not pass" in receipt["run"]
    upload = weekly["steps"][-1]
    assert "${{ runner.temp }}/weekly-soak-redacted/*.json" in upload["with"]["path"]


def test_the_upload_carries_a_bounded_copy_of_the_soak_report() -> None:
    """#2029 F5: the step promised no raw transcripts while uploading the raw reports."""
    weekly = _jobs()["weekly"]
    upload = weekly["steps"][-1]
    paths = upload["with"]["path"]
    assert "${{ runner.temp }}/weekly-soak/*.json" not in paths
    assert "${{ runner.temp }}/weekly-soak-redacted/*.json" in paths
    assert "no raw model transcripts" in upload["name"]
    # The copy is written by its own step, before the upload, and bounds every string.
    redact = next(
        step
        for step in weekly["steps"]
        if step.get("name") == "Bound the soak checks before publishing them"
    )
    assert weekly["steps"].index(redact) == weekly["steps"].index(upload) - 1
    assert "weekly-soak-redacted" in redact["run"]
    assert "always()" in redact["if"]
    assert "def scrub(" in redact["run"]
    assert "math.isfinite" in redact["run"]


def test_the_install_fetches_probe_curl_before_asking_for_retry_all_errors() -> None:
    """#2029 F4: `--retry-all-errors` is only curl >= 7.71, and older builds parse-fail."""
    text = WORKFLOW.read_text(encoding="utf-8")
    # Whatever the version, the flag reaches curl only through the probed variable.
    assert "--retry-all-errors \\" not in text
    assert "--retry-all-errors --version >/dev/null 2>&1" in text
    assert "RETRY_ALL=--retry-all-errors" in text
    fetch = next(step for step in _jobs()["weekly"]["steps"] if step.get("id") == "stable")
    run = fetch["run"]
    # Three fetches feed the install case: the tree, the checksums and the mirror zip.
    assert run.count("$RETRY_ALL") == 3
    assert run.count("curl --retry-all-errors --version") == 1
    missions = _jobs()["missions-weekly"]
    fetch = next(step for step in missions["steps"] if step.get("name", "").startswith("Fetch"))
    assert "$RETRY_ALL" in fetch["run"]
    assert "curl --retry-all-errors --version" in fetch["run"]


def test_python_receipts_never_import_from_reused_workspace() -> None:
    """Prevent self-hosted workspace files from shadowing stdlib modules."""
    jobs = _jobs()
    audit_select = next(step for step in jobs["audit"]["steps"] if step.get("id") == "select")
    weekly_receipt = next(
        step
        for step in jobs["weekly"]["steps"]
        if step.get("name") == "Write redacted SHA-bound execution receipt"
    )
    for step in (audit_select, weekly_receipt):
        script = step["run"]
        assert 'cd "$RUNNER_TEMP"' in script
        assert "env -u PYTHONPATH python3 -I - <<'PY'" in script
        assert script.index('cd "$RUNNER_TEMP"') < script.index("python3 -I - <<'PY'")


def test_weekly_scenario_step_isolation_model_pin_and_backend() -> None:
    """An old runner environment must not replace the reviewed candidate or model."""
    source = WORKFLOW.read_text(encoding="utf-8")
    scenario = next(
        step["run"] for step in _jobs()["weekly"]["steps"] if step.get("id") == "scenarios"
    )
    assert "env -u PYTHONPATH uv run" in scenario
    assert "SOAK_MODEL=$(env -u PYTHONPATH uv run" in scenario
    assert "python -I -c \\" in scenario
    assert "SOAK_MODEL=$(uv run" not in scenario
    assert 'export PPMA_LLM_MODEL="$SOAK_MODEL" PPMA_AGENT_MODEL="$SOAK_MODEL"' in scenario
    assert scenario.index("export PPMA_LLM_MODEL=") < scenario.index("python -m tests.scenarios")
    assert "openai) BACKEND=openai-compat" in scenario
    assert "claude-code) BACKEND=claude-code" in scenario
    assert "jiuwenswarm) BACKEND=jiuwenswarm" in scenario
    assert '--backend "$BACKEND"' in scenario
    assert "--backend openai-compat" not in scenario
    assert 'cron: "0 15 * * 2"' in source


def test_weekly_budget_pre_admission_reserves_all_lanes() -> None:
    """Owner D8: 3 repeats plus soak/live share the bounded Weekly ceiling."""
    weekly = _jobs()["weekly"]
    assert weekly["env"]["WEEKLY_MAX_CALLS"] == "${{ vars.WEEKLY_MAX_CALLS || '1500' }}"
    scenario = next(step["run"] for step in weekly["steps"] if step.get("id") == "scenarios")
    assert (
        "SCENARIO_MAX_CALLS=$((WEEKLY_MAX_CALLS - SOAK_MAX_CALLS - PPMA_LIVE_MAX_CALLS))"
        in scenario
    )
    assert '--max-calls "$SCENARIO_MAX_CALLS"' in scenario
    assert "SCENARIO_MAX_CALLS <= 0" in scenario
    assert '[[ "$value" =~ ^[1-9][0-9]{0,5}$ ]]' in scenario


@pytest.mark.parametrize(
    ("weekly_cap", "soak_cap", "live_cap", "allowed"),
    [
        ("1500", "300", "60", True),
        ("1501", "300", "60", False),
        ("15000", "300", "60", False),
        ("999999", "300", "60", False),
        ("1500", "1501", "60", False),
        ("1500", "300", "1501", False),
        ("1500", "1490", "60", False),
        ("0", "300", "60", False),
    ],
)
def test_weekly_d8_hard_cap_rejects_overrides_before_paid_work(
    weekly_cap: str, soak_cap: str, live_cap: str, allowed: bool
) -> None:
    """Execute the real pre-admission shell offline; reject oversized repo variables."""
    if shutil.which("bash") is None:
        pytest.skip("Production Weekly runner uses bash on Linux")
    scenario = next(
        step["run"] for step in _jobs()["weekly"]["steps"] if step.get("id") == "scenarios"
    )
    start = scenario.index('for value in "$WEEKLY_MAX_CALLS"')
    end = scenario.index("# The checked-out candidate", start)
    admission = scenario[start:end] + '\n          printf "%s" "$SCENARIO_MAX_CALLS"\n'
    env = os.environ.copy()
    env.update(
        WEEKLY_MAX_CALLS=weekly_cap,
        SOAK_MAX_CALLS=soak_cap,
        PPMA_LIVE_MAX_CALLS=live_cap,
    )
    result = subprocess.run(
        ["bash", "-e", "-u", "-o", "pipefail", "-c", admission],
        env=env,
        capture_output=True,
        text=True,
        timeout=5,
        check=False,
    )
    assert (result.returncode == 0) is allowed
    if allowed:
        assert result.stdout == "1140"
    else:
        assert "BLOCKED:" in result.stdout or "BLOCKED:" in result.stderr


def test_uv_comes_from_the_runner_not_a_download() -> None:
    """The runner sandboxes carry uv; setup-uv's version fetch hangs there (as in nightly.yml)."""
    for name in ("weekly", "weekly_fake"):
        job = _jobs()[name]
        assert "self-hosted" in job["runs-on"]
        setup = next(
            step for step in job["steps"] if step.get("uses", "").startswith("astral-sh/setup-uv@")
        )
        assert setup["if"] == "${{ runner.environment == 'github-hosted' }}"


@pytest.mark.parametrize("valid", [True, False])
def test_sha_selector_rejects_workspace_stdlib_shadowing_and_bad_proof(
    tmp_path: Path, valid: bool
) -> None:
    """Execute the real selection shell offline from a poisoned reused workspace."""
    if shutil.which("bash") is None:
        pytest.skip("The production Actions lane uses bash on Linux")
    audit = _jobs()["audit"]
    select = next(step for step in audit["steps"] if step.get("id") == "select")
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    # If cwd is importable, this raises before any real proof verification.
    (workspace / "json.py").write_text('raise RuntimeError("workspace poisoned")\n')
    runner_temp = tmp_path / "runner"
    (runner_temp / "cadence-audit").mkdir(parents=True)
    source = {
        "state": "PASS",
        "sha": "a" * 40,
        "run_id": 123,
        "attempt": 1,
        "artifact_sha256": {"soak": "b" * 64, "live": "c" * 64},
    }
    if not valid:
        source["artifact_sha256"] = {"soak": "b" * 64}
    (runner_temp / "cadence-audit" / "audit.json").write_text(
        json.dumps({"latest_proven_nightly": source}), encoding="utf-8"
    )
    output = tmp_path / "github-output"
    output.touch()
    env = os.environ.copy()
    env.update(
        {
            "RUNNER_TEMP": str(runner_temp),
            "GITHUB_OUTPUT": str(output),
            "PYTHONPATH": str(workspace),
        }
    )
    result = subprocess.run(
        ["bash", "-e", "-c", select["run"]],
        cwd=workspace,
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert (result.returncode == 0) is valid
    if valid:
        assert "sha=" + "a" * 40 in output.read_text(encoding="utf-8")
    else:
        assert output.read_text(encoding="utf-8") == ""
    assert "workspace poisoned" not in result.stderr


def test_weekly_model_lookup_strips_poisoned_runner_pythonpath(tmp_path: Path) -> None:
    """Offline negative: the model lookup cannot inherit the runner's PYTHONPATH."""
    if shutil.which("bash") is None:
        pytest.skip("The production Actions lane uses bash on Linux")
    scenario = next(
        step["run"] for step in _jobs()["weekly"]["steps"] if step.get("id") == "scenarios"
    )
    start = scenario.index("SOAK_MODEL=$(")
    end = scenario.index("\nfi", start)
    lookup = scenario[start:end]
    fake_uv = tmp_path / "uv"
    fake_uv.write_text(
        '#!/bin/sh\n[ -z "${PYTHONPATH+x}" ] || exit 93\nprintf "trusted-model\\n"\n',
        encoding="utf-8",
    )
    fake_uv.chmod(0o755)
    env = os.environ.copy()
    env["PATH"] = f"{tmp_path}:{env.get('PATH', '')}"
    env["PYTHONPATH"] = str(tmp_path / "untrusted")
    result = subprocess.run(
        ["bash", "-e", "-c", lookup + '\n[ "$SOAK_MODEL" = trusted-model ]'],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr


def test_weekly_fake_lane_is_exact_sha_model_free_and_read_only() -> None:
    """Owner D7: a separate fake row cannot spend calls or authorize release."""
    jobs = _jobs()
    fake = jobs["weekly_fake"]
    live = jobs["weekly"]
    assert fake["needs"] == ["audit", "tier"]
    assert "needs.audit.result == 'success'" in fake["if"]
    assert fake["env"]["CANDIDATE_SHA"] == "${{ needs.audit.outputs.sha }}"
    assert fake["permissions"] == {"actions": "read", "contents": "read"}
    assert fake["timeout-minutes"] == 45
    assert "weekly_fake" not in str(live.get("needs", ""))
    fetch = next(step["run"] for step in fake["steps"] if "Fetch exact" in step.get("name", ""))
    assert "tarball/$CANDIDATE_SHA" in fetch
    assert "tarball/main" not in fetch
    assert "--config -" in fetch
    command = next(
        step["run"] for step in fake["steps"] if "Execute zero-model-call" in step.get("name", "")
    )
    assert '--tier "$CADENCE_TIER"' in command
    # The fake row names its own lane, but only when the candidate tree knows the flag (#2215).
    assert "--lane cadence-evidence.yml/weekly_fake" in command
    assert "run --help" in command
    assert "--agent fake --agent-model fake" in command
    assert "--backend fake --platform linux --max-calls 0" in command
    install = next(
        step["run"] for step in fake["steps"] if "Install pinned fake" in step.get("name", "")
    )
    for secret in (
        "PYTHONPATH",
        "PPMA_LLM_API_KEY",
        "OPENAI_API_KEY",
        "PPMA_LLM_BASE_URL",
        "OPENAI_BASE_URL",
        "ANTHROPIC_API_KEY",
        "GEMINI_API_KEY",
        "AZURE_OPENAI_API_KEY",
        "HF_TOKEN",
        "AWS_ACCESS_KEY_ID",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
        "GOOGLE_API_KEY",
    ):
        assert f"-u {secret}" in command
        assert f"-u {secret}" in install
    # Unset even a poisoned inherited safe-path flag: -m must import tests
    # from the authenticated candidate checkout, not from a global package.
    assert "-u PYTHONSAFEPATH" in command
    assert "-u PYTHONSAFEPATH" in install
    assert "PYTHONSAFEPATH=1" not in command
    assert "PYTHONSAFEPATH=1" not in install
    assert "make live" not in command
    assert "make soak" not in command
    assert "git push" not in command


def test_weekly_fake_candidate_import_with_poisoned_runner_safe_path(tmp_path: Path) -> None:
    """A runner-level -P must not hide either authenticated Weekly scenario module."""
    for job in ("weekly", "weekly_fake"):
        scenario = next(
            step["run"] for step in _jobs()[job]["steps"] if step.get("id") == "scenarios"
        )
        assert "env -u PYTHONPATH -u PYTHONSAFEPATH" in scenario
        assert "python -m tests.scenarios run" in scenario
    if shutil.which("bash") is None:
        pytest.skip("The production Actions lane uses bash on Linux")
    package = tmp_path / "tests" / "scenarios"
    package.mkdir(parents=True)
    (package.parent / "__init__.py").write_text("", encoding="utf-8")
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "__main__.py").write_text('print("PINNED_CANDIDATE_OK")\n', encoding="utf-8")
    env = os.environ.copy()
    env.update(
        PYTHONPATH=str(tmp_path / "poisoned-runner-site"),
        PYTHONSAFEPATH="1",
        PYTHON_BIN=sys.executable,
    )
    # Negative control: stripping PYTHONPATH alone does not undo inherited -P.
    blocked = subprocess.run(
        ["bash", "-c", 'env -u PYTHONPATH "$PYTHON_BIN" -m tests.scenarios'],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert blocked.stdout.strip() != "PINNED_CANDIDATE_OK"

    recovered = subprocess.run(
        [
            "bash",
            "-c",
            'env -u PYTHONPATH -u PYTHONSAFEPATH "$PYTHON_BIN" -m tests.scenarios',
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert recovered.returncode == 0, recovered.stderr
    assert recovered.stdout.strip() == "PINNED_CANDIDATE_OK"


def test_weekly_fake_uploads_observation_not_release_proof() -> None:
    """Failure or missing fake coverage remains inspectable, never promoted."""
    fake = _jobs()["weekly_fake"]
    upload = fake["steps"][-1]
    assert upload["if"] == "${{ always() }}"
    assert upload["uses"] == "actions/upload-artifact@v4"
    assert upload["with"]["if-no-files-found"] == "error"
    assert "weekly-fake/scenario-execution.json" in upload["with"]["path"]
    assert "weekly-fake-execution.json" in upload["with"]["path"]
    assert "cases/" not in upload["with"]["path"]
    assert fake["env"]["SOURCE_RUN_ID"] == "${{ needs.audit.outputs.nightly_run_id }}"
    assert fake["env"]["SOURCE_ATTEMPT"] == "${{ needs.audit.outputs.nightly_attempt }}"
    receipt = next(
        step for step in fake["steps"] if "Write redacted SHA-bound fake" in step.get("name", "")
    )
    assert receipt["if"] == "${{ always() }}"
    # A failed receipt write must fail the step, never silently report green.
    assert receipt["run"].lstrip().startswith("set -euo pipefail")
    assert "python3 -I" in receipt["run"]
    assert "nightly_run_id" in receipt["run"]
    assert "nightly_attempt" in receipt["run"]
    assert '"state": "BLOCKED"' in receipt["run"]
    assert "successful fake runner produced no evidence" in receipt["run"]
    assert all("contents: write" not in str(step) for step in fake["steps"])
    assert '"weekly_checkpoint": "NOT_AUTHORIZED"' in receipt["run"]
    assert '"stable_release": "NOT_AUTHORIZED"' in receipt["run"]


def test_missions_weekly_uses_the_authenticated_candidate_and_explicit_live_row() -> None:
    job = _jobs()["missions-weekly"]
    assert job["needs"] == "audit"
    assert "github.ref == 'refs/heads/main'" in job["if"]
    assert job["env"]["CANDIDATE_SHA"] == "${{ needs.audit.outputs.sha }}"
    assert job["env"]["PPMA_MISSIONS"] == "on"
    assert job["env"]["TIER"] == "weekly"
    assert job["env"]["BACKEND"] == "openai-compat"
    commands = "\n".join(step.get("run", "") for step in job["steps"])
    assert "tarball/$CANDIDATE_SHA" in commands
    assert "tarball/$GITHUB_SHA" not in commands
    assert "tests.scenarios.missions_run" in commands
    assert job["permissions"] == {"contents": "read"}


def test_stable_release_is_prefetched_for_the_install_case_without_a_token_in_the_child() -> None:
    """#1785: the job token fetches the stable tag; the scenario step only names the directory."""
    weekly = _jobs()["weekly"]
    steps = {step.get("id"): step for step in weekly["steps"] if step.get("id")}
    order = [step.get("id") for step in weekly["steps"]]
    stable, scenarios = steps["stable"], steps["scenarios"]
    assert order.index("tree") < order.index("stable") < order.index("scenarios")
    # A failed pre-fetch leaves the install case BLOCKED; it does not skip the other cases.
    assert stable.get("continue-on-error") is True
    assert stable["env"]["GH_TOKEN"] == "${{ github.token }}"
    script = stable["run"]
    assert "set -euo pipefail" in script
    assert "sh scripts/install.sh --print-ref" in script  # the installer's own channel rule
    assert "^ppma-v[0-9]+\\.[0-9]+\\.0$" in script
    assert "--config -" in script
    assert "tarball/$sha" in script
    assert "git clone" not in script
    assert "git ls-remote" not in script
    # Electron is trusted only when it matches Electron's own checksums on github.com.
    assert "releases/download/v$version/SHASUMS256.txt" in script
    assert script.count("sha256sum") >= 2
    # release.json is the completion marker: written after everything else.
    assert script.rindex("release.json") > script.rindex('cp "$cache/$zip"')
    assert scenarios["env"]["PPMA_SCENARIO_STABLE_RELEASE"] == "${{ runner.temp }}/stable-release"
    assert "GH_TOKEN" not in scenarios.get("env", {})
    assert "GITHUB_TOKEN" not in scenarios.get("env", {})


def test_stable_prefetch_names_the_hop_that_failed(tmp_path: Path) -> None:
    """#1287: a failing pre-fetch names its stage and target class, never a URL or token."""
    if shutil.which("bash") is None:
        pytest.skip("Production Weekly runner uses bash on Linux")
    script = next(step for step in _jobs()["weekly"]["steps"] if step.get("id") == "stable")["run"]
    markers = [line.strip() for line in script.splitlines() if line.strip().startswith("at ")]
    assert markers == [
        "at resolve-ref github-api-tags",
        "at parse-ref local-validation",
        "at resolve-sha github-api-commits",
        "at validate-sha local-validation",
        "at tree-tarball github-api-tarball",
        "at unpack-tree local-archive",
        "at validate-version local-validation",
        "at electron-checksums github-electron-releases",
        "at electron-checksums-api github-api-electron-release",
        "at verify-checksums local-checksum",
        "at electron-zip electron-mirror",
        "at verify-electron local-checksum",
        "at cache-electron local-assembly",
        "at local-assembly none",
    ]
    # A marker is a literal class name: interpolating a URL or token would leak it into the log.
    assert all("$" not in marker and "://" not in marker for marker in markers)
    assert "trap on_exit EXIT" in script
    sha = "a" * 40
    fake_gh = tmp_path / "gh"
    fake_gh.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  auth) exit 0 ;;\n"
        "  api)\n"
        '    case "$2" in\n'
        f"      */commits/*) printf '%s\\n' {sha} ;;\n"
        "      *) printf 'refs/tags/ppma-v0.1.0\\nrefs/tags/ppma-v0.1.13\\n' ;;\n"
        "    esac ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    fake_curl = tmp_path / "curl"
    fake_curl.write_text("#!/bin/sh\nexit 28\n", encoding="utf-8")
    for fake in (fake_gh, fake_curl):
        fake.chmod(0o755)
    env = os.environ.copy()
    env.update(
        PATH=f"{tmp_path}{os.pathsep}{env.get('PATH', '')}",
        RUNNER_TEMP=str(tmp_path),
        GITHUB_REPOSITORY="Jianyu010/PPMA",
        GITHUB_API_URL="https://api.invalid",
        GH_TOKEN="token-that-must-not-be-logged",
        ELECTRON_MIRROR="https://mirror.invalid/electron/",
    )
    for name in (
        "PPMA_REF",
        "PPMA_SOURCE",
        "PPMA_HANDED_OVER",
        "PPMA_HANDOVER_SRC",
        "PPMA_HANDOVER_CHANNEL",
        "PPMA_HANDOVER_REF",
    ):
        env.pop(name, None)
    result = subprocess.run(
        ["bash", "-c", script],
        cwd=WORKFLOW.parents[2],
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    log = result.stdout + result.stderr
    # The tarball hop is the one that dies first; a 28 names it instead of the whole step.
    assert result.returncode == 28, log
    assert "stable-prefetch stage=tree-tarball target=github-api-tarball" in log
    assert (
        "::error::stable-prefetch failed at stage=tree-tarball target=github-api-tarball exit=28"
        in log
    )
    assert "stage=electron-checksums" not in log
    assert "token-that-must-not-be-logged" not in log
    assert "api.invalid" not in log
    assert "mirror.invalid" not in log


def test_stable_prefetch_keeps_installer_exit_code(tmp_path: Path) -> None:
    """#2087 F2: a failed tag resolver must not be masked by read's exit status."""
    if shutil.which("bash") is None:
        pytest.skip("Production Weekly runner uses bash on Linux")
    script = next(step for step in _jobs()["weekly"]["steps"] if step.get("id") == "stable")["run"]
    fake_sh = tmp_path / "sh"
    fake_sh.write_text("#!/bin/sh\nexit 28\n", encoding="utf-8")
    fake_sh.chmod(0o755)
    env = os.environ.copy()
    env.update(
        PATH=f"{tmp_path}{os.pathsep}{env.get('PATH', '')}",
        RUNNER_TEMP=str(tmp_path),
        GITHUB_REPOSITORY="Jianyu010/PPMA",
        GH_TOKEN="token-that-must-not-be-logged",
    )
    result = subprocess.run(
        ["bash", "-c", script],
        cwd=WORKFLOW.parents[2],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    log = result.stdout + result.stderr
    assert result.returncode == 28, log
    assert (
        "::error::stable-prefetch failed at stage=resolve-ref target=github-api-tags exit=28" in log
    )
    assert "stage=parse-ref" not in log
    assert "token-that-must-not-be-logged" not in log
    assert not (tmp_path / "stable-release" / "release.json").exists()


def test_stable_prefetch_attributes_corrupt_archive_to_local_unpack(tmp_path: Path) -> None:
    """#2087 F1: successful curl followed by bad tar bytes is a local failure."""
    if shutil.which("bash") is None:
        pytest.skip("Production Weekly runner uses bash on Linux")
    script = next(step for step in _jobs()["weekly"]["steps"] if step.get("id") == "stable")["run"]
    fake_gh = tmp_path / "gh"
    fake_gh.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  auth) exit 0 ;;\n"
        "  api)\n"
        '    case "$2" in\n'
        "      */commits/*) printf '%s\\n' aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa ;;\n"
        "      *) printf 'refs/tags/ppma-v0.1.0\\nrefs/tags/ppma-v0.1.13\\n' ;;\n"
        "    esac ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    fake_curl = tmp_path / "curl"
    fake_curl.write_text(
        "#!/bin/sh\n"
        'while [ "$#" -gt 0 ]; do\n'
        '  if [ "$1" = "-o" ]; then shift; printf "bad tar" > "$1"; exit 0; fi\n'
        "  shift\n"
        "done\n"
        "exit 9\n",
        encoding="utf-8",
    )
    for fake in (fake_gh, fake_curl):
        fake.chmod(0o755)
    env = os.environ.copy()
    env.update(
        PATH=f"{tmp_path}{os.pathsep}{env.get('PATH', '')}",
        RUNNER_TEMP=str(tmp_path),
        GITHUB_REPOSITORY="Jianyu010/PPMA",
        GITHUB_API_URL="https://api.invalid",
        GH_TOKEN="token-that-must-not-be-logged",
    )
    for name in (
        "PPMA_REF",
        "PPMA_SOURCE",
        "PPMA_HANDED_OVER",
        "PPMA_HANDOVER_SRC",
        "PPMA_HANDOVER_CHANNEL",
        "PPMA_HANDOVER_REF",
    ):
        env.pop(name, None)
    result = subprocess.run(
        ["bash", "-c", script],
        cwd=WORKFLOW.parents[2],
        env=env,
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    log = result.stdout + result.stderr
    assert result.returncode != 0, log
    assert "stable-prefetch stage=tree-tarball target=github-api-tarball" in log
    assert "stable-prefetch stage=unpack-tree target=local-archive" in log
    assert (
        "::error::stable-prefetch failed at stage=unpack-tree target=local-archive "
        f"exit={result.returncode}"
    ) in log
    assert "token-that-must-not-be-logged" not in log
    assert "api.invalid" not in log
    assert not (tmp_path / "stable-release" / "release.json").exists()


def test_weekly_stable_prefetch_ignores_inherited_nightly_channel(tmp_path: Path) -> None:
    """Run the workflow selector offline with a newer nightly than stable tag."""
    if shutil.which("bash") is None:
        pytest.skip("Production Weekly runner uses bash on Linux")
    stable = next(step for step in _jobs()["weekly"]["steps"] if step.get("id") == "stable")
    selector = [
        line.strip()
        for line in stable["run"].splitlines()
        if "scripts/install.sh --print-ref" in line
        or 'read -r channel ref < "$RUNNER_TEMP/stable-ref"' in line
    ]
    assert len(selector) == 2
    assert "PPMA_CHANNEL=stable" in selector[0]
    fake_gh = tmp_path / "gh"
    fake_gh.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        "  auth) exit 0 ;;\n"
        "  api) printf 'refs/tags/ppma-v0.1.0\\nrefs/tags/ppma-v0.1.13\\n' ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    fake_gh.chmod(0o755)
    env = os.environ.copy()
    env.update(
        PATH=f"{tmp_path}:{env.get('PATH', '')}",
        PPMA_CHANNEL="nightly",
        GITHUB_REPOSITORY="Jianyu010/PPMA",
        RUNNER_TEMP=str(tmp_path),
    )
    for name in (
        "PPMA_REF",
        "PPMA_SOURCE",
        "PPMA_HANDED_OVER",
        "PPMA_HANDOVER_SRC",
        "PPMA_HANDOVER_CHANNEL",
        "PPMA_HANDOVER_REF",
    ):
        env.pop(name, None)
    command = "\n".join(selector) + '\nprintf "%s %s\\n" "$channel" "$ref"\n'
    result = subprocess.run(
        ["bash", "-e", "-u", "-o", "pipefail", "-c", command],
        cwd=WORKFLOW.parents[2],
        env=env,
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == "stable ppma-v0.1.0"


def test_the_install_prefetch_retries_a_dropped_tls_stream() -> None:
    """#1922: a plain --retry gave up on "OpenSSL SSL_read: unexpected eof" after three tries.

    The install case gets no release.json when this fetch fails, so the lane spends the install
    window and reports nothing. Every fetch that feeds it must retry transport errors too.
    """
    weekly = _jobs()["weekly"]
    stable = next(step for step in weekly["steps"] if step.get("id") == "stable")
    for need in (
        '"$GITHUB_API_URL/repos/$GITHUB_REPOSITORY/tarball/$sha"',
        "SHASUMS256.txt",
        '"${ELECTRON_MIRROR%/}/v$version/$zip"',
    ):
        assert need in stable["run"]
    # One per fetch that feeds the install case: the stable tree, Electron's SHASUMS256.txt
    # (the one that failed) and the Electron zip from the mirror.
    assert stable["run"].count("--retry-all-errors") == 3


def test_a_green_weekly_opens_one_promotion_pr_not_a_release_claim() -> None:
    """§11.1: one green Weekly opens one PR promoting every case it proved.

    The green is the two lanes' own success — the runner's receipt is report-only and never says
    `state: PASS` — so this job must never run off a lane that failed, and it must never touch a
    release, checkpoint or candidate output: it only moves `status: probation` to `active`.
    """
    jobs = _jobs()
    promote = jobs["promote"]
    assert promote["needs"] == ["audit", "tier", "weekly", "weekly_fake"]
    assert "needs.weekly.result == 'success'" in promote["if"]
    assert "needs.weekly_fake.result == 'success'" in promote["if"]
    assert "refs/heads/main" in promote["if"]
    # Nothing else may depend on the promotion: it is evidence of a green Weekly, not a gate.
    assert not [name for name, job in jobs.items() if "promote" in (job.get("needs") or [])]
    steps = {step.get("name"): step for step in promote["steps"]}
    plan = steps["Plan the promotion"]
    assert "scripts.ci_scenario_promote plan" in plan["run"]
    assert plan["run"].count("--report ") == 2  # the live lane and the deterministic one
    assert "newest weekly-execution" in plan["run"]
    assert "scenario-execution.json" in plan["run"]
    open_pr = steps["Open or update the promotion PR"]
    assert "scripts.ci_scenario_promote pr" in open_pr["run"]
    assert "--dry-run" not in open_pr["run"]
    # The PR the merger may then merge carries the owner's token (#2159); without it, nothing
    # is opened and the plan is left on the artifact for a human.
    assert open_pr["env"]["GH_TOKEN"] == "${{ secrets.PPMA_MERGE_TOKEN }}"
    assert "PPMA_MERGE_TOKEN is not set" in open_pr["run"]
    # Actions does not export GITHUB_TOKEN, and a PR the gate can merge needs this token
    # explicitly: passing the env alone left the script without a credential (F1). It reaches
    # the script through that env only — never argv, where `ps` on the shared runner would show
    # it (F6), the rule the curls in this file follow with `--config -`.
    assert "--token" not in open_pr["run"]
    # The plan is proven on the candidate tree, the PR rewrites main's head: the same command
    # re-verifies every case against the base before it flips one (F3).
    assert '--head-root "$RUNNER_TEMP/main-tree/tests/scenarios"' in open_pr["run"]
    assert "/tarball/main" in open_pr["run"]
    assert promote["permissions"] == {"contents": "read", "actions": "read"}
