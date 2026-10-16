"""Mutation acceptance for executable workflow structure, not keyword presence."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.ci_integrity_gate import load_workflow, validate

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture
def checkout(tmp_path: Path) -> Path:
    shutil.copytree(ROOT / ".github", tmp_path / ".github")
    shutil.copyfile(ROOT / "Makefile", tmp_path / "Makefile")
    (tmp_path / "ci").mkdir()
    return tmp_path


def workflow(root: Path, name: str = "ci.yml") -> tuple[Path, dict[str, Any]]:
    path = root / ".github/workflows" / name
    return path, load_workflow(path)


def save(path: Path, data: dict[str, Any]) -> None:
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")


def test_baseline_and_reformatted_yaml_pass(checkout: Path) -> None:
    assert validate(checkout) == []
    for name in ("ci.yml", "hygiene.yml", "integrity.yml", "gate.yml"):
        path, data = workflow(checkout, name)
        save(path, data)
    assert validate(checkout) == []


@pytest.mark.parametrize("mutation", ["event", "permissions", "ref", "head"])
def test_issue_dashboard_trust_boundary(checkout: Path, mutation: str) -> None:
    path, data = workflow(checkout, "quality-metrics.yml")
    if mutation == "event":
        data["on"] = {"pull_request_target": {}}
    elif mutation == "permissions":
        data["permissions"]["issues"] = "write"
    elif mutation == "ref":
        data["jobs"]["metrics"]["if"] = "${{ true }}"
    else:
        data["jobs"]["metrics"]["steps"][0]["with"]["ref"] = "${{ github.head_ref }}"
    save(path, data)
    assert any("quality-metrics.yml" in error for error in validate(checkout))


@pytest.mark.parametrize(
    "mutation",
    [
        "pr_event",
        "unprotected",
        "candidate_checkout",
        "skip_preflight",
        "skip_live",
        "soft_failure",
        "leak_artifacts",
        "extra_secret_step",
        "no_secret",
        "no_budget",
    ],
)
def test_live_acceptance_trust_boundary(checkout: Path, mutation: str) -> None:
    path, data = workflow(checkout, "live-e2e.yml")
    job = data["jobs"]["live-e2e"]
    steps = job["steps"]
    if mutation == "pr_event":
        data["on"] = {"pull_request": None}
    elif mutation == "unprotected":
        del job["environment"]
    elif mutation == "candidate_checkout":
        steps[1]["with"]["ref"] = "${{ github.event.pull_request.head.sha }}"
    elif mutation == "skip_preflight":
        steps[0]["if"] = "false"
    elif mutation == "skip_live":
        steps[4]["if"] = "false"
    elif mutation == "soft_failure":
        steps[4]["continue-on-error"] = True
    elif mutation == "leak_artifacts":
        steps[5]["with"]["path"] = "."
    elif mutation == "extra_secret_step":
        steps.append({"run": "echo secret", "env": steps[4]["env"]})
    elif mutation == "no_secret":
        del steps[4]["env"]["PPMA_LLM_API_KEY"]
    else:
        del job["timeout-minutes"]
    save(path, data)
    assert validate(checkout)


@pytest.mark.parametrize(
    "mutation", ["delete", "comment", "false", "soft_fail", "shell", "env", "cwd", "suffix"]
)
def test_security_step_cannot_be_removed_skipped_or_have_failure_swallowed(
    checkout: Path, mutation: str
) -> None:
    path, data = workflow(checkout)
    steps = data["jobs"]["check"]["steps"]
    step = next(s for s in steps if s.get("run") == "make security")
    if mutation == "delete":
        steps.remove(step)
    elif mutation == "comment":
        step["run"] = "# make security\ntrue"
    elif mutation == "false":
        step["if"] = "${{ false }}"
    elif mutation == "soft_fail":
        step["continue-on-error"] = True
    elif mutation == "shell":
        step["shell"] = "bash {0}"  # removes Actions' -e / pipefail defaults
    elif mutation == "env":
        step["env"] = {"MAKEFLAGS": "-i"}
    elif mutation == "cwd":
        step["working-directory"] = "other"
    else:
        step["run"] += " || true"
    save(path, data)
    assert validate(checkout)


@pytest.mark.parametrize(
    "mutation", ["job_skip", "job_soft_fail", "permissions", "events", "defaults", "install_skip"]
)
def test_job_and_install_cannot_disable_checks(checkout: Path, mutation: str) -> None:
    path, data = workflow(checkout)
    job = data["jobs"]["check"]
    if mutation == "job_skip":
        job["if"] = "false"
    elif mutation == "job_soft_fail":
        job["continue-on-error"] = True
    elif mutation == "permissions":
        data["permissions"] = {"contents": "write"}
    elif mutation == "events":
        data["on"]["pull_request"]["types"].remove("synchronize")
    elif mutation == "defaults":
        job["defaults"] = {"run": {"shell": "bash {0}"}}
    else:
        next(s for s in job["steps"] if s.get("id") == "sync")["if"] = "false"
    save(path, data)
    assert validate(checkout)


@pytest.mark.parametrize(
    "mutation", ["candidate_code", "untrusted_policy", "credentials", "skip", "remove"]
)
def test_trusted_policy_job_cannot_be_redirected_to_pr_code(checkout: Path, mutation: str) -> None:
    path, data = workflow(checkout, "integrity.yml")
    steps = data["jobs"]["ci-integrity"]["steps"]
    if mutation == "candidate_code":
        steps[-1]["run"] = (
            "uv run --project candidate python candidate/scripts/ci_integrity_gate.py"
        )
    elif mutation == "untrusted_policy":
        steps[0]["with"]["ref"] = "${{ github.event.pull_request.head.sha }}"
    elif mutation == "credentials":
        steps[1]["with"]["persist-credentials"] = True
    elif mutation == "skip":
        steps[-1]["if"] = "false"
    else:
        steps.pop()
    save(path, data)
    assert validate(checkout)


@pytest.mark.parametrize("job", ["guard", "finish"])
def test_merge_admission_requires_integrity(checkout: Path, job: str) -> None:
    path, data = workflow(checkout, "gate.yml")
    for step in data["jobs"][job]["steps"]:
        if "REQUIRED_CHECKS" in step.get("env", {}):
            step["env"]["REQUIRED_CHECKS"] = "check,hygiene"
    save(path, data)
    assert validate(checkout)


@pytest.mark.parametrize(
    "mutation",
    [
        "duplicate",
        "missing",
        "bypass",
        "not_strict",
        "wrong_check",
        "extra_approval",
        "code_owner",
        "last_push",
        "unresolved_threads",
    ],
)
def test_ruleset_is_unique_and_matches_real_contexts(checkout: Path, mutation: str) -> None:
    path = checkout / ".github/rulesets/ppma-main.json"
    data = json.loads(path.read_text())
    if mutation == "duplicate":
        shutil.copyfile(path, checkout / "ci/main-ruleset.json")
    elif mutation == "missing":
        path.unlink()
    elif mutation == "bypass":
        data["bypass_actors"] = [{"actor_id": 1, "actor_type": "Team", "bypass_mode": "always"}]
    elif mutation == "not_strict":
        data["rules"][1]["parameters"]["strict_required_status_checks_policy"] = False
    elif mutation == "wrong_check":
        data["rules"][1]["parameters"]["required_status_checks"][0]["context"] = "invented"
    elif mutation == "extra_approval":
        data["rules"][0]["parameters"]["required_approving_review_count"] = 1
    elif mutation == "code_owner":
        data["rules"][0]["parameters"]["require_code_owner_review"] = True
    elif mutation == "last_push":
        data["rules"][0]["parameters"]["require_last_push_approval"] = True
    else:
        data["rules"][0]["parameters"]["required_review_thread_resolution"] = False
    if mutation != "missing":
        path.write_text(json.dumps(data), encoding="utf-8")
    assert validate(checkout)


@pytest.mark.parametrize("mutation", ["no_dependency", "ignore_failure", "unlocked", "no_owner"])
def test_local_entrypoint_and_ownership_are_required(checkout: Path, mutation: str) -> None:
    if mutation == "no_owner":
        (checkout / ".github/CODEOWNERS").write_text("", encoding="utf-8")
    else:
        path = checkout / "Makefile"
        text = path.read_text()
        if mutation == "no_dependency":
            text = text.replace("arch ci-integrity security", "arch security")
        elif mutation == "ignore_failure":
            text = text.replace(
                "$(RUN) python scripts/security_gate.py", "-$(RUN) python scripts/security_gate.py"
            )
        else:
            text = text.replace("RUN := uv run --locked", "RUN := uv run")
        path.write_text(text, encoding="utf-8")
    assert validate(checkout)


@pytest.mark.parametrize(
    "source", ["jobs: {}\njobs: {}\n", "jobs: &x {}\non: *x\n", "[not, a, workflow]"]
)
def test_duplicate_keys_aliases_and_wrong_root_fail(checkout: Path, source: str) -> None:
    (checkout / ".github/workflows/ci.yml").write_text(source, encoding="utf-8")
    assert validate(checkout)


def test_secrets_scan_cannot_swallow_failure(checkout: Path) -> None:
    path, data = workflow(checkout, "hygiene.yml")
    step = next(
        s
        for s in data["jobs"]["hygiene"]["steps"]
        if str(s.get("run", "")).startswith("gitleaks git")
    )
    step["run"] = step["run"].strip() + " || true"
    save(path, data)
    assert validate(checkout)


def test_candidate_python_is_only_data(checkout: Path) -> None:
    scripts = checkout / "scripts"
    scripts.mkdir()
    marker = checkout / "executed"
    (scripts / "ci_integrity_gate.py").write_text(
        f"from pathlib import Path\nPath({str(marker)!r}).touch()\n", encoding="utf-8"
    )
    assert validate(checkout) == []
    assert not marker.exists()


def test_adding_check_target_is_allowed(checkout: Path) -> None:
    path = checkout / "Makefile"
    path.write_text(
        path.read_text().replace("check: lint types arch", "check: documentation lint types arch")
    )
    assert validate(checkout) == []


def test_checkout_action_major_upgrade_is_allowed(checkout: Path) -> None:
    path, data = workflow(checkout, "integrity.yml")
    for step in data["jobs"]["ci-integrity"]["steps"]:
        if str(step.get("uses", "")).startswith("actions/checkout@"):
            step["uses"] = "actions/checkout@v8"
    save(path, data)
    assert validate(checkout) == []


@pytest.mark.parametrize(
    "target",
    [
        "lint",
        "types",
        "arch",
        "test",
        "conformance-fake",
        "contracts-check",
        "contracts-breaking",
    ],
)
def test_replacing_critical_recipe_with_true_fails(checkout: Path, target: str) -> None:
    path = checkout / "Makefile"
    data = path.read_text()
    start = data.index(target + ":")
    first_command = data.index("\t", start)
    line_end = data.index("\n", first_command)
    data = data[:first_command] + "\ttrue" + data[line_end:]
    path.write_text(data)
    assert validate(checkout)


def test_makefile_override_RUN_rejected(checkout: Path) -> None:
    path = checkout / "Makefile"
    path.write_text(path.read_text() + "\noverride RUN := uv run\n")
    assert validate(checkout)


def test_revocation_predicate_cannot_exclude_pr_target(checkout: Path) -> None:
    path, data = workflow(checkout, "gate.yml")
    data["jobs"]["revoke"]["if"] = (
        "${{ github.event_name == 'workflow_run' && "
        "github.event.workflow_run.event == 'pull_request' }}"
    )
    save(path, data)
    assert validate(checkout)


def test_integrity_failure_must_revoke_candidate_sha(checkout: Path) -> None:
    path, data = workflow(checkout, "integrity.yml")
    data["jobs"].pop("revoke-on-failure")
    save(path, data)
    assert validate(checkout)


@pytest.mark.parametrize(
    "mutation",
    [
        "pr_event",
        "no_opt_in",
        "not_draft_safe",
        "broad_permissions",
        "candidate_checkout",
        "checkout_credentials",
        "skip_script",
        "redirect_script",
        "soft_failure",
        "secret_in_checkout",
        "extra_job",
        "extra_step",
        "noncancelled",
        "missing_update_trigger",
    ],
)
def test_advisory_ai_workflow_trust_boundary(checkout: Path, mutation: str) -> None:
    path, data = workflow(checkout, "ai-review.yml")
    job = data["jobs"]["ai-review"]
    steps = job["steps"]
    if mutation == "pr_event":
        data["on"] = {"pull_request": data["on"]["pull_request_target"]}
    elif mutation == "no_opt_in":
        job["if"] = "${{ !github.event.pull_request.draft }}"
    elif mutation == "not_draft_safe":
        job["if"] = "${{ vars.AI_REVIEW_ENABLED == 'true' }}"
    elif mutation == "broad_permissions":
        job["permissions"]["contents"] = "write"
    elif mutation == "candidate_checkout":
        steps[0]["with"]["ref"] = "${{ github.event.pull_request.head.sha }}"
    elif mutation == "checkout_credentials":
        steps[0]["with"]["persist-credentials"] = True
    elif mutation == "skip_script":
        steps[1]["if"] = "${{ false }}"
    elif mutation == "redirect_script":
        steps[1]["run"] = "python3 candidate/scripts/ci_ai_review.py"
    elif mutation == "soft_failure":
        steps[1]["continue-on-error"] = True
    elif mutation == "secret_in_checkout":
        steps[0]["env"] = {"AI_REVIEW_API_KEY": "${{ secrets.AI_REVIEW_API_KEY }}"}
    elif mutation == "extra_job":
        data["jobs"]["run-candidate"] = {"runs-on": "ubuntu-latest", "steps": [{"run": "true"}]}
    elif mutation == "extra_step":
        steps.append({"run": "python3 candidate/untrusted.py"})
    elif mutation == "noncancelled":
        data["concurrency"]["cancel-in-progress"] = False
    else:
        data["on"]["pull_request_target"]["types"].remove("synchronize")
    save(path, data)
    assert any("ai-review.yml" in problem for problem in validate(checkout))


def test_ai_workflow_missing_is_detected(checkout: Path) -> None:
    (checkout / ".github/workflows/ai-review.yml").unlink()
    assert any("ai-review.yml" in problem for problem in validate(checkout))


def test_ai_workflow_checkout_action_upgrade_keeps_trust_boundary(checkout: Path) -> None:
    path, data = workflow(checkout, "ai-review.yml")
    data["jobs"]["ai-review"]["steps"][0]["uses"] = "actions/checkout@v8"
    save(path, data)
    assert validate(checkout) == []


@pytest.mark.parametrize(
    ("filename", "mutation"),
    [
        ("gate.yml", "remove_evidence"),
        ("gate.yml", "skip_evidence"),
        ("gate.yml", "soft_fail"),
        ("gate.yml", "artifact_warning"),
        ("gate.yml", "remove_scenarios"),
        ("gate.yml", "tamper_pr_head"),
        ("gate.yml", "tamper_suite_pin"),
        ("gate.yml", "disable_scenario_job"),
        ("nightly.yml", "tamper_suite_pin"),
        ("nightly.yml", "disable_scenario_job"),
        ("nightly.yml", "remove_evidence"),
        ("nightly.yml", "skip_evidence"),
        ("nightly.yml", "wrong_repeat"),
        ("nightly.yml", "artifact_warning"),
        ("nightly.yml", "remove_pin"),
        ("nightly.yml", "remove_reporting"),
    ],
)
def test_e2e_and_nightly_evidence_is_non_bypassable(
    checkout: Path, filename: str, mutation: str
) -> None:
    path, data = workflow(checkout, filename)
    steps = data["jobs"]["scenarios"]["steps"]
    evidence_step = next(s for s in steps if "ci_scenario_evidence.py" in str(s.get("run", "")))
    artifact = next(
        s for s in steps if str(s.get("uses", "")).startswith("actions/upload-artifact@")
    )
    if mutation == "remove_evidence":
        steps.remove(evidence_step)
    elif mutation == "skip_evidence":
        evidence_step["if"] = "${{ false }}"
    elif mutation == "soft_fail":
        evidence_step["continue-on-error"] = True
    elif mutation == "wrong_repeat":
        evidence_step["run"] = evidence_step["run"].replace("--repeat ", "--bad-repeat ")
    elif mutation == "artifact_warning":
        artifact["with"]["if-no-files-found"] = "warn"
    elif mutation == "remove_scenarios":
        steps[:] = [s for s in steps if "make -C ppma scenarios" not in str(s.get("run", ""))]
    elif mutation == "tamper_pr_head":
        next(s for s in steps if s.get("with", {}).get("path") == "ppma")["with"]["ref"] = "main"
    elif mutation == "tamper_suite_pin":
        source_steps = (
            data["jobs"]["suite-source"]["steps"] if filename == "gate.yml" else steps
        )
        next(s for s in source_steps if s.get("with", {}).get("path") == "suite")[
            "with"
        ]["ref"] = "main"
    elif mutation == "disable_scenario_job":
        data["jobs"]["scenarios"]["if"] = "${{ false }}"
    elif mutation == "remove_pin":
        data["jobs"]["scenarios"]["strategy"]["matrix"]["suite"] = ["main"]
    else:
        data["jobs"]["report"]["needs"] = ["check"]
    save(path, data)
    assert any(filename in issue for issue in validate(checkout))


def test_reformatted_e2e_policy_keeps_working(checkout: Path) -> None:
    for filename in ("gate.yml", "nightly.yml"):
        path, data = workflow(checkout, filename)
        save(path, data)
    assert validate(checkout) == []


@pytest.mark.parametrize("target", ["check", "coverage"])
def test_full_suite_runs_once_before_coverage_validation(checkout: Path, target: str) -> None:
    make = shutil.which("make")
    if make is None:
        pytest.skip("make recipe execution is verified on the Linux CI runner")
    result = subprocess.run(
        [make, "--dry-run", target], cwd=checkout, capture_output=True, text=True, check=True
    )
    commands = result.stdout.splitlines()
    test_runs = [i for i, command in enumerate(commands) if "pytest --cov=ppma " in command]
    assert len(test_runs) == 1
    assert test_runs[0] < commands.index("uv run --locked python scripts/coverage_gate.py")


def test_coverage_cannot_trust_a_stale_report(checkout: Path) -> None:
    path = checkout / "Makefile"
    path.write_text(path.read_text().replace("coverage: test", "coverage:"))
    assert any("fresh tests" in problem for problem in validate(checkout))


@pytest.mark.parametrize(
    ("filename", "job_name", "position", "mutation"),
    [
        ("quality-metrics.yml", "metrics", 0, "action"),
        ("live-e2e.yml", "live-e2e", 1, "skip"),
        ("ai-review.yml", "ai-review", 0, "env"),
        ("integrity.yml", "ci-integrity", 0, "extra_option"),
    ],
)
def test_shared_checkout_policy_rejects_execution_overrides(
    checkout: Path, filename: str, job_name: str, position: int, mutation: str
) -> None:
    path, data = workflow(checkout, filename)
    step = data["jobs"][job_name]["steps"][position]
    if mutation == "action":
        step["uses"] = "untrusted/checkout@v1"
    elif mutation == "skip":
        step["if"] = "${{ false }}"
    elif mutation == "env":
        step["env"] = {"GIT_CONFIG_COUNT": "1"}
    else:
        step["with"]["token"] = "${{ secrets.UNREVIEWED_TOKEN }}"
    save(path, data)
    assert any(filename in error for error in validate(checkout))


@pytest.mark.parametrize(
    "mutation",
    [
        "drop_opt_in", "remove_mode", "remove_source", "unsafe_source",
        "disable_checks", "secret_in_scenarios", "tamper_bundle", "skip_source",
    ],
)
def test_auto_admission_and_credential_isolation(
    checkout: Path, mutation: str
) -> None:
    path, data = workflow(checkout, "gate.yml")
    guard = data["jobs"]["guard"]
    source = data["jobs"]["suite-source"]
    scenario = data["jobs"]["scenarios"]
    finish = data["jobs"]["finish"]
    if mutation == "drop_opt_in":
        del guard["steps"][-1]["env"]["AUTO_ADMISSION_ENABLED"]
    elif mutation == "remove_mode":
        finish["steps"][-1]["run"] = finish["steps"][-1]["run"].replace(
            "--mode ${{ needs.guard.outputs.mode }}", ""
        )
    elif mutation == "remove_source":
        del data["jobs"]["suite-source"]
    elif mutation == "unsafe_source":
        source["steps"].append({"run": "python3 ppma/malicious.py"})
    elif mutation == "disable_checks":
        guard["steps"][-1]["env"]["REQUIRED_CHECKS"] = "check"
    elif mutation == "secret_in_scenarios":
        scenario["steps"].append({
            "run": "echo token", "env": {"KEY": "${{ secrets.EXTRA }}"},
        })
    elif mutation == "tamper_bundle":
        scenario["steps"][1]["with"]["name"] = "other"
    else:
        source["steps"][1]["if"] = "${{ false }}"
    save(path, data)
    assert any("gate.yml" in error for error in validate(checkout))


@pytest.mark.parametrize(
    "field",
    ["AI_REVIEW_MODEL", "AI_REVIEW_BASE_URL", "AI_REVIEW_ALLOW_INSECURE_HTTP"],
)
def test_ai_model_gateway_settings_are_locked_to_reviewed_values(
    checkout: Path, field: str
) -> None:
    path, data = workflow(checkout, "ai-review.yml")
    env = data["jobs"]["ai-review"]["steps"][1]["env"]
    env[field] = "http://attacker.example/v1"
    save(path, data)
    assert any("ai-review.yml" in problem for problem in validate(checkout))
