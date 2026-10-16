"""Validate executable CI structure as YAML data, plus one deployable ruleset.

Run locally on this checkout or from trusted policy code with --root pointing to PR data.
This deliberately accepts a small explicit workflow grammar; policy changes need review.
"""

from __future__ import annotations

import argparse
import copy
import json
import re
from pathlib import Path
from typing import Any

import yaml

REQUIRED = {"check", "hygiene", "ci-integrity", "merge-gate"}
SYNC_GUARD = "${{ !cancelled() && steps.sync.outcome == 'success' }}"
DRAFT_GUARD = "${{ !github.event.pull_request.draft }}"
CHECK_GUARD = "${{ github.event_name != 'pull_request' || !github.event.pull_request.draft }}"
TARGETS = (
    "lint",
    "types",
    "arch",
    "ci-integrity",
    "security",
    "coverage",
    "module-ut",
    "performance",
    "conformance-fake",
    "contracts-check",
    "contracts-breaking",
)


class WorkflowLoader(yaml.SafeLoader):
    """Keep Actions' `on` a string, and reject duplicate YAML mapping keys."""

    yaml_implicit_resolvers = copy.deepcopy(yaml.SafeLoader.yaml_implicit_resolvers)
    for _key, _values in yaml_implicit_resolvers.items():
        yaml_implicit_resolvers[_key] = [v for v in _values if v[0] != "tag:yaml.org,2002:bool"]

    def construct_mapping(self, node: Any, deep: bool = False) -> Any:
        keys = [self.construct_object(key, deep=deep) for key, _ in node.value]
        if any(not isinstance(key, str) for key in keys) or len(keys) != len(set(keys)):
            raise ValueError("non-string or duplicate YAML key")
        return super().construct_mapping(node, deep=deep)


WorkflowLoader.add_implicit_resolver(
    "tag:yaml.org,2002:bool", re.compile(r"^(?:true|false|True|False|TRUE|FALSE)$"), list("tTfF")
)


def load_workflow(path: Path) -> dict[str, Any]:
    """Read bounded YAML without aliases, custom objects or implicit `on` booleans."""
    text = path.read_text(encoding="utf-8")
    if len(text) > 100_000 or any(isinstance(t, yaml.AliasToken) for t in yaml.scan(text)):
        raise ValueError("workflow too large or contains aliases")
    data = yaml.load(text, Loader=WorkflowLoader)
    if not isinstance(data, dict):
        raise ValueError("workflow must be a mapping")
    return data


def _has_keys(scope: dict[str, Any], *keys: str) -> bool:
    return not scope.keys().isdisjoint(keys)


def _unsafe_step(step: dict[str, Any]) -> bool:
    return _has_keys(step, "continue-on-error", "env", "working-directory") or (
        step.get("shell") not in (None, "bash")
    )


def _checkout(step: dict[str, Any], options: dict[str, Any]) -> bool:
    """Validate immutable checkout options; allow reviewed Action major/SHA upgrades."""
    return (
        re.fullmatch(
            r"actions/checkout@(?:v[1-9][0-9]*|[a-fA-F0-9]{40})", str(step.get("uses", ""))
        )
        is not None
        and step.get("with") == {**options, "persist-credentials": False}
        and "if" not in step
        and not _unsafe_step(step)
    )


def validate(root: Path) -> list[str]:
    """Return policy violations; never import or execute anything from root."""
    problems: list[str] = []

    def require(ok: bool, message: str) -> None:
        if not ok:
            problems.append(message)

    workflows: dict[str, dict[str, Any]] = {}
    # Online issue observation never runs candidate code with an issue token on a PR event.
    try:
        metrics = load_workflow(root / ".github/workflows/quality-metrics.yml")
        job = metrics["jobs"]["metrics"]
        require(
            set(metrics["on"]) == {"schedule", "workflow_dispatch"}
            and metrics.get("permissions") == {"contents": "read", "issues": "read"}
            and job.get("if")
            == "${{ github.ref == format('refs/heads/{0}', "
            "github.event.repository.default_branch) }}"
            and not _has_keys(job, "env", "permissions", "continue-on-error"),
            "quality-metrics.yml: require read-only main-only observational reporting",
        )
        checkout = job["steps"][0]
        require(
            _checkout(checkout, {"ref": "${{ github.sha }}"}),
            "quality-metrics.yml: checkout must use immutable trusted SHA",
        )
    except (OSError, KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
        problems.append(f"quality-metrics.yml: invalid observational workflow: {exc}")
    for filename, job_name in (
        ("ci.yml", "check"),
        ("hygiene.yml", "hygiene"),
        ("integrity.yml", "ci-integrity"),
        ("gate.yml", "guard"),
    ):
        try:
            data = load_workflow(root / ".github/workflows" / filename)
            workflows[filename] = data
            job = data.get("jobs", {}).get(job_name, {})
            require(bool(job), f"{filename}: missing {job_name} job")
            for scope in (data, job):
                require(
                    not _has_keys(scope, "env", "defaults", "continue-on-error"),
                    f"{filename}: job/workflow overrides execution or failure propagation",
                )
            if filename != "gate.yml":
                require(
                    data.get("permissions") == {"contents": "read"},
                    f"{filename}: require read-only contents permissions",
                )
                require(
                    "permissions" not in job and "environment" not in job,
                    f"{filename}: job must not elevate permissions or use an environment",
                )
                require(
                    job.get("if") == (CHECK_GUARD if filename == "ci.yml" else DRAFT_GUARD),
                    f"{filename}: unexpected job admission predicate",
                )
                event = "pull_request_target" if filename == "integrity.yml" else "pull_request"
                events = data.get("on", {}).get(event, {}).get("types", [])
                require(
                    set(events) >= {"opened", "reopened", "synchronize", "ready_for_review"},
                    f"{filename}: missing required PR events",
                )
        except (OSError, ValueError, yaml.YAMLError, AttributeError, TypeError) as exc:
            problems.append(f"{filename}: unreadable/invalid workflow: {exc}")
    # Protect the optional model workflow, which handles an external API credential.
    # Untrusted candidate code and patch content must never be executed with that secret.
    try:
        ai = load_workflow(root / ".github/workflows/ai-review.yml")
        require(
            set(ai.get("on", {})) == {"pull_request_target"}
            and set(ai["on"]["pull_request_target"].get("types", []))
            >= {"opened", "reopened", "synchronize", "ready_for_review"},
            "ai-review.yml: require pull_request_target and all PR update events",
        )
        require(
            ai.get("permissions") == {"contents": "read"}
            and not _has_keys(ai, "env", "defaults", "continue-on-error"),
            "ai-review.yml: workflow must not elevate permissions or override execution",
        )
        concurrency = ai.get("concurrency", {})
        require(
            concurrency.get("cancel-in-progress") is True
            and concurrency.get("group") == "ai-review-${{ github.event.pull_request.number }}",
            "ai-review.yml: cancel stale PR model reviews",
        )
        require(
            set(ai["jobs"]) == {"ai-review"},
            "ai-review.yml: no unreviewed jobs may inherit AI review permissions",
        )
        job = ai["jobs"]["ai-review"]
        require(
            job.get("if")
            == "${{ vars.AI_REVIEW_ENABLED == 'true' && !github.event.pull_request.draft }}"
            and job.get("permissions") == {"contents": "read", "pull-requests": "write"}
            and job.get("runs-on") == "ubuntu-latest"
            and not _has_keys(
                job, "env", "defaults", "continue-on-error", "environment", "container", "services"
            ),
            "ai-review.yml: require explicit opt-in, bounded write access and no job overrides",
        )
        steps = job["steps"]
        require(
            isinstance(steps, list) and len(steps) == 2,
            "ai-review.yml: only trusted checkout and bounded reviewer may run",
        )
        if isinstance(steps, list) and len(steps) == 2:
            checkout, review = steps
            require(
                _checkout(checkout, {"ref": "${{ github.sha }}"}),
                "ai-review.yml: checkout must use base SHA with credentials disabled",
            )
            expected_env = {
                "AI_REVIEW_ENABLED": "${{ vars.AI_REVIEW_ENABLED }}",
                "AI_REVIEW_API_KEY": "${{ secrets.AI_REVIEW_API_KEY }}",
                "AI_REVIEW_MODEL": "GLM-5.3",
                "AI_REVIEW_BASE_URL": "http://113.46.219.251:8080/",
                "AI_REVIEW_ALLOW_INSECURE_HTTP": "true",
                "GH_TOKEN": "${{ github.token }}",
                "GITHUB_REPOSITORY": "${{ github.repository }}",
                "PR_NUMBER": "${{ github.event.pull_request.number }}",
                "PR_HEAD_SHA": "${{ github.event.pull_request.head.sha }}",
            }
            require(
                review.get("run") == "python3 scripts/ci_ai_review.py"
                and review.get("env") == expected_env
                and not _has_keys(
                    review, "if", "uses", "continue-on-error", "shell", "working-directory"
                ),
                "ai-review.yml: model secret must reach only the base-branch advisory script",
            )
    except (OSError, ValueError, KeyError, TypeError, AttributeError, yaml.YAMLError) as exc:
        problems.append(f"ai-review.yml: unreadable/invalid trusted-review structure: {exc}")

    # External acceptance is main-only, explicitly dispatched and environment-protected.
    try:
        live = load_workflow(root / ".github/workflows/live-e2e.yml")
        job = live["jobs"]["live-e2e"]
        steps = job["steps"]
        require(
            set(live["on"]) == {"workflow_dispatch"}
            and set(live["jobs"]) == {"live-e2e"}
            and live.get("permissions") == {"contents": "read"}
            and job.get("environment") == "live-e2e"
            and job.get("runs-on") == "ubuntu-latest"
            and 0 < job.get("timeout-minutes", 0) <= 8
            and len(steps) == 6
            and not any(
                k in scope
                for scope in (live, job)
                for k in (
                    "if",
                    "env",
                    "defaults",
                    "continue-on-error",
                    "container",
                    "services",
                    "strategy",
                )
            ),
            "live-e2e.yml: main-only protected manual acceptance cannot be bypassed",
        )
        require(
            steps[0].get("run") == 'test "$REF" = "refs/heads/$DEFAULT_BRANCH"'
            and steps[0].get("env")
            == {
                "REF": "${{ github.ref }}",
                "DEFAULT_BRANCH": "${{ github.event.repository.default_branch }}",
            }
            and _checkout(steps[1], {"ref": "${{ github.sha }}"})
            and str(steps[2].get("uses", "")).startswith("astral-sh/setup-uv@")
            and steps[3].get("run") == "uv sync --locked"
            and steps[4].get("run") == "make live-e2e"
            and steps[4].get("env")
            == {
                "PPMA_LLM_BASE_URL": "${{ vars.LIVE_LLM_BASE_URL }}",
                "PPMA_LLM_MODEL": "${{ vars.LIVE_LLM_MODEL }}",
                "PPMA_LLM_API_KEY": "${{ secrets.LIVE_LLM_API_KEY }}",
                "PPMA_LIVE_SERVICE_URL": "${{ vars.LIVE_SERVICE_URL }}",
                "PPMA_LIVE_SERVICE_JSON_KEY": "${{ vars.LIVE_SERVICE_JSON_KEY }}",
            }
            and all(
                not _has_keys(step, "if", "continue-on-error", "shell", "working-directory")
                for step in steps[:5]
            )
            and all("env" not in steps[i] for i in (1, 2, 3, 5))
            and steps[5].get("if") == "${{ always() }}"
            and str(steps[5].get("uses", "")).startswith("actions/upload-artifact@")
            and steps[5].get("with", {}).get("path") == ".data/ci/live-e2e.json"
            and steps[5].get("with", {}).get("if-no-files-found") == "error",
            "live-e2e.yml: secrets, default-branch preflight and sanitized evidence are required",
        )
    except (OSError, KeyError, ValueError, IndexError, TypeError, yaml.YAMLError) as exc:
        problems.append(f"live-e2e.yml: invalid protected acceptance: {exc}")

    # A successful process exit alone is insufficient evidence of an S1+S2 take.
    # Guard the independent artifact/provenance check against future CI edits.
    for filename, repeat_expr in (
        ("gate.yml", "1"),
        ("nightly.yml", "${{ steps.plan.outputs.repeat }}"),
    ):
        try:
            workflow = (
                workflows["gate.yml"]
                if filename == "gate.yml"
                else load_workflow(root / ".github/workflows/nightly.yml")
            )
            scenario = workflow["jobs"]["scenarios"]
            steps = scenario["steps"]
            require(
                not _has_keys(
                    scenario, "env", "defaults", "continue-on-error", "container", "services"
                )
                and (
                    scenario.get("if") == (
                        "${{ needs.guard.outputs.proceed == 'true' "
                        "&& needs.suite-source.result == 'success' }}"
                    )
                    if filename == "gate.yml"
                    else "if" not in scenario
                ),
                f"{filename}: scenarios job may not bypass evidence or failure",
            )
            command = (
                "python3 ppma/scripts/ci_scenario_evidence.py "
                "--ppma-dir ppma --suite-dir suite "
                "--out suite/.data/ci/scenarios "
                "--golden ppma/ci/golden/s1+s2.json "
                f"--repeat {repeat_expr}"
            )
            evidence = [
                step for step in steps if "ci_scenario_evidence.py" in str(step.get("run", ""))
            ]
            # Optional additional CLI flags are allowed: the safety-critical
            # executable and required arguments must remain unchanged.
            evidence_run = str(evidence[0].get("run", "")) if len(evidence) == 1 else ""
            require(
                (evidence_run == command or evidence_run.startswith(command + " --"))
                and not any(symbol in evidence_run for symbol in ("||", "&&", ";", "$(", "\\n"))
                and len(evidence) == 1
                and "if" not in evidence[0]
                and not _unsafe_step(evidence[0]),
                f"{filename}: independent scenario evidence cannot be skipped",
            )
            uploads = [
                step
                for step in steps
                if str(step.get("uses", "")).startswith("actions/upload-artifact@")
            ]
            require(
                len(uploads) == 1
                and uploads[0].get("if") == "${{ always() }}"
                and uploads[0].get("with", {}).get("path") == "suite/.data/ci/scenarios"
                and uploads[0].get("with", {}).get("if-no-files-found") == "error"
                and not _unsafe_step(uploads[0]),
                f"{filename}: missing scenario artifacts must fail closed",
            )
            runner = [
                step
                for step in steps
                if str(step.get("run", "")).startswith("make -C ")
                and "scenarios" in str(step.get("run", ""))
            ]
            require(
                len(runner) == 1
                and "SUITE_DIR" in str(runner[0].get("run", ""))
                and (filename != "nightly.yml" or "repeat=" in runner[0]["run"])
                and "if" not in runner[0]
                and not _unsafe_step(runner[0]),
                f"{filename}: paired real-app scenario must execute",
            )
            # Guard both checkout identities, not just the S1+S2 command.
            checkouts = [
                step for step in steps if str(step.get("uses", "")).startswith("actions/checkout@")
            ]
            ppma_checkout = [
                step for step in checkouts if step.get("with", {}).get("path") == "ppma"
            ]
            suite_checkout = [
                step for step in checkouts if step.get("with", {}).get("path") == "suite"
            ]
            source_steps = []
            if filename == "gate.yml":
                source = workflow["jobs"]["suite-source"]
                source_steps = source["steps"]
                suite_checkout = [
                    step for step in source_steps
                    if str(step.get("uses", "")).startswith("actions/checkout@")
                    and step.get("with", {}).get("path") == "suite"
                ]
            ppma_options = {"path": "ppma"}
            suite_options = {
                "path": "suite",
                "repository": "ThinkFlowLab/ppma-health-suite",
                "ssh-key": "${{ secrets.SUITE_DEPLOY_KEY }}",
            }
            if filename == "gate.yml":
                ppma_options["ref"] = "${{ needs.guard.outputs.sha }}"
                ppma_options["fetch-depth"] = 0
                suite_options["ref"] = "${{ steps.suite.outputs.ref }}"
                suite_options["fetch-depth"] = 0
            else:
                suite_options["ref"] = "${{ steps.plan.outputs.ref }}"
            require(
                len(ppma_checkout) == len(suite_checkout) == 1
                and _checkout(ppma_checkout[0], ppma_options)
                and _checkout(suite_checkout[0], suite_options)
                and any(
                    "ppma/ci/suite.ref" in str(step.get("run", ""))
                    and (filename == "gate.yml" or "ref=main" in str(step.get("run", "")))
                    for step in (source_steps if filename == "gate.yml" else steps)
                ),
                f"{filename}: preserve PPMA HEAD and pinned/main Suite checkout",
            )
            if filename == "gate.yml":
                source = workflow["jobs"]["suite-source"]
                require(
                    source.get("needs") == "guard"
                    and source.get("permissions") == {"contents": "read"}
                    and source.get("if")
                    == "${{ needs.guard.outputs.proceed == 'true' }}"
                    and len(source_steps) == 5
                    and _checkout(
                        source_steps[0], {
                            "path": "ppma", "ref": "${{ needs.guard.outputs.sha }}"
                        },
                    )
                    and source_steps[1].get("id") == "suite"
                    and "^[0-9a-f]{40}$" in str(source_steps[1].get("run", ""))
                    and "ppma/ci/suite.ref" in str(source_steps[1].get("run", ""))
                    and "git -C suite bundle create" in str(source_steps[3].get("run", ""))
                    and str(source_steps[4].get("uses", "")).startswith(
                        "actions/upload-artifact@"
                    )
                    and source_steps[4].get("with", {}).get("if-no-files-found") == "error"
                    and all("continue-on-error" not in step for step in source_steps)
                    and scenario.get("needs") == ["guard", "suite-source"]
                    and not any(
                        secret in str(scenario)
                        for secret in ("secrets.", "github.token", "x-access-token:")
                    )
                    and str(steps[1].get("uses", "")).startswith(
                        "actions/download-artifact@"
                    )
                    and steps[1].get("with", {}).get("name")
                    == "pinned-suite-${{ needs.guard.outputs.sha }}"
                    and "git clone --quiet pinned-suite.bundle suite" in str(
                        steps[2].get("run", "")
                    )
                    and "git -C suite checkout --detach" in str(steps[2].get("run", ""))
                    and not any("continue-on-error" in step for step in steps),
                    "gate.yml: secret-bearing source job must be isolated from PR execution",
                )
            if filename == "nightly.yml":
                require(
                    set(scenario["strategy"]["matrix"]["suite"]) == {"pinned", "main"}
                    and "schedule" in workflow["on"]
                    and "workflow_dispatch" in workflow["on"]
                    and set(workflow["jobs"]["report"]["needs"]) >= {"check", "scenarios"}
                    and "always()" in workflow["jobs"]["report"]["if"],
                    "nightly.yml: preserve pinned/main matrix and failure reporting",
                )
        except (KeyError, OSError, TypeError, ValueError, AttributeError, yaml.YAMLError) as exc:
            problems.append(f"{filename}: invalid paired scenario policy: {exc}")

    try:
        ci = workflows["ci.yml"]["jobs"]["check"]
        steps = ci["steps"]
        require(
            sum(s.get("id") == "sync" and s.get("run") == "uv sync --locked" for s in steps) == 1,
            "ci.yml: locked dependency install missing or duplicated",
        )
        for target in TARGETS:
            found = [s for s in steps if str(s.get("run", "")).strip() == f"make {target}"]
            require(len(found) == 1, f"ci.yml: missing/duplicate executable make {target}")
            for step in found:
                require(
                    step.get("if") == SYNC_GUARD and not _unsafe_step(step),
                    f"ci.yml: make {target} is conditional, overridden or allowed to fail",
                )
        sync = [s for s in steps if s.get("id") == "sync"]
        require(
            all("if" not in s and not _unsafe_step(s) for s in sync),
            "ci.yml: dependency install can be skipped or allowed to fail",
        )

        integrity = workflows["integrity.yml"]["jobs"]["ci-integrity"]["steps"]
        by_id = {s["id"]: s for s in integrity if "id" in s}
        for name, ref in (
            ("policy", "${{ github.sha }}"),
            ("candidate", "${{ github.event.pull_request.head.sha }}"),
        ):
            step = by_id.get(name, {})
            require(
                _checkout(step, {"ref": ref, "path": name}),
                f"integrity.yml: {name} checkout must preserve the trust boundary",
            )
        for name, command in {
            "sync": "uv sync --project policy --locked",
            "validate": (
                "uv run --project policy --locked python "
                "policy/scripts/ci_integrity_gate.py --root candidate"
            ),
        }.items():
            require(
                by_id.get(name, {}).get("run") == command,
                f"integrity.yml: {name} must execute trusted policy, never candidate code",
            )
        require(
            len(by_id) == 4 and all("if" not in s and not _unsafe_step(s) for s in integrity),
            "integrity.yml: a required step can be skipped/overridden/allowed to fail",
        )

        gate = workflows["gate.yml"]
        require(
            set(gate["on"]["workflow_run"]["workflows"]) >= {"CI", "PR hygiene", "CI integrity"},
            "gate.yml: a tier-1 failure cannot revoke merge-gate",
        )
        revoke = str(gate["jobs"]["revoke"].get("if", ""))
        require(
            "pull_request_target" in revoke
            and "workflow_run.pull_requests[0].head.sha" in revoke
            and "pull_request_target"
            in str(gate["jobs"]["revoke"]["steps"][-1].get("env", {}).get("SHA", "")),
            "gate.yml: pull_request_target revocation must resolve the candidate head, not base",
        )
        integrity_revoke = workflows["integrity.yml"]["jobs"].get("revoke-on-failure", {})
        require(
            integrity_revoke.get("needs") == "ci-integrity"
            and "always()" in str(integrity_revoke.get("if", ""))
            and "needs.ci-integrity.result != 'success'" in str(integrity_revoke.get("if", ""))
            and integrity_revoke.get("permissions") == {"statuses": "write"}
            and any(
                "repos/$GITHUB_REPOSITORY/statuses/$SHA" in str(step.get("run", ""))
                and "state=failure" in str(step.get("run", ""))
                and step.get("env", {}).get("SHA") == "${{ github.event.pull_request.head.sha }}"
                and step.get("env", {}).get("GH_TOKEN") == "${{ github.token }}"
                for step in integrity_revoke.get("steps", [])
            ),
            "integrity.yml: failed PR-target check must revoke merge-gate on PR head",
        )
        for name in ("guard", "finish"):
            values = [
                s.get("env", {}).get("REQUIRED_CHECKS")
                for s in gate["jobs"][name]["steps"]
                if "REQUIRED_CHECKS" in s.get("env", {})
            ]
            require(
                values == ["check,hygiene,ci-integrity"],
                f"gate.yml: {name} must require all tier-1 checks",
            )
        # Auto-admission must be a trusted, explicit owner opt-in and must never
        # impersonate the maintainer-only ready label.
        guard_job = gate["jobs"]["guard"]
        finish_job = gate["jobs"]["finish"]
        require(
            guard_job.get("timeout-minutes", 0) >= 25
            and guard_job.get("outputs", {}).get("mode")
            == "${{ steps.guard.outputs.mode }}"
            and guard_job.get("outputs", {}).get("pr")
            == "${{ steps.guard.outputs.pr }}"
            and guard_job["steps"][-1].get("env", {}).get("AUTO_ADMISSION_ENABLED")
            == "${{ vars.AUTO_ADMISSION_ENABLED }}"
            and finish_job["steps"][-1].get("env", {}).get("AUTO_ADMISSION_ENABLED")
            == "${{ vars.AUTO_ADMISSION_ENABLED }}"
            and guard_job["steps"][-1].get("env", {}).get(
                "AUTO_ADMISSION_ALLOWED_AUTHORS"
            ) == "${{ vars.AUTO_ADMISSION_ALLOWED_AUTHORS }}"
            and finish_job["steps"][-1].get("env", {}).get(
                "AUTO_ADMISSION_ALLOWED_AUTHORS"
            ) == "${{ vars.AUTO_ADMISSION_ALLOWED_AUTHORS }}"
            and "--mode ${{ needs.guard.outputs.mode }}" in str(
                finish_job["steps"][-1].get("run", "")
            )
            and "--pr ${{ needs.guard.outputs.pr }}" in str(
                finish_job["steps"][-1].get("run", "")
            ),
            "gate.yml: opt-in auto policy must be bound to trusted guard and finish",
        )
        hygiene = workflows["hygiene.yml"]["jobs"]["hygiene"]["steps"]
        require(
            any(
                s.get("run") == "python3 scripts/ci_hygiene.py"
                and not _unsafe_step(s)
                and "if" not in s
                for s in hygiene
            ),
            "hygiene.yml: PR rules must execute",
        )
        require(
            any(
                str(s.get("run", "")).strip()
                == (
                    "gitleaks git --no-banner --redact --exit-code 1 "
                    '--log-opts="--no-merges origin/'
                    '${{ github.event.pull_request.base.ref }}..HEAD"'
                )
                and s.get("if") == "${{ !cancelled() }}"
                and not _unsafe_step(s)
                for s in hygiene
            ),
            "hygiene.yml: secrets scan must execute and propagate failure",
        )
    except (KeyError, TypeError, AttributeError) as exc:
        problems.append(f"missing/malformed required executable structure: {exc}")

    try:
        makefile = (root / "Makefile").read_text(encoding="utf-8")
        require(
            re.findall(r"(?m)^RUN\s*:=\s*(.+)$", makefile) == ["uv run --locked"],
            "Makefile: RUN must use the locked interpreter",
        )
        require(
            not re.search(r"(?m)^\s*(?:override|export|private)\s+RUN\s*[:+?]?=", makefile),
            "Makefile: RUN must not be overridden later",
        )
        checks = re.findall(r"(?m)^check:\s*([^\n#]+)", makefile)
        require(
            len(checks) == 1 and set(TARGETS) <= set(checks[0].split()),
            "Makefile: check must include all required targets",
        )
        # Verify the concrete recipes as well as the aggregate check dependencies.
        required_recipes = {
            "lint": ("$(RUN) ruff check .", "$(RUN) ruff format --check ."),
            "types": ("$(RUN) mypy",),
            "arch": ("$(RUN) lint-imports",),
            "security": ("$(RUN) python scripts/security_gate.py",),
            "ci-integrity": ("$(RUN) python scripts/ci_integrity_gate.py",),
            "test": (
                "$(RUN) pytest --cov=ppma --cov=ppma_contracts --cov=scripts --cov-branch "
                "--cov-report=json:.data/ci/coverage.json --cov-report=xml:.data/ci/coverage.xml "
                "--cov-report=term:skip-covered",
            ),
            "coverage": ("$(RUN) python scripts/coverage_gate.py",),
            "performance": ("$(RUN) python -m scripts.performance_gate",),
            "module-ut": (
                "$(RUN) python -m scripts.module_ut",
                "$(RUN) python -m scripts.quality_dashboard",
            ),
            "live-e2e": (
                "$(RUN) pytest tests/live -m live -q --tb=short --junitxml=.data/ci/live-e2e.xml",
            ),
            "conformance-fake": ("$(RUN) python scripts/conformance_fake.py",),
            "contracts-check": ("$(RUN) python contracts/scripts/export.py --check",),
            "contracts-breaking": ("$(RUN) python contracts/scripts/breaking.py",),
        }
        require(
            [deps.split() for deps in re.findall(r"(?m)^coverage:\s*([^\n#]+)", makefile)]
            == [["test"]],
            "Makefile: coverage must depend on fresh tests",
        )
        for target, commands in required_recipes.items():
            recipes = re.findall(
                rf"(?m)^{re.escape(target)}:[^\n]*\n((?:\t[^\n]*\n)+)",
                makefile,
            )
            lines = recipes[0].splitlines() if len(recipes) == 1 else []
            require(
                tuple(line.strip() for line in lines) == commands,
                f"Makefile: {target} must run its required commands",
            )

        template = root / ".github/rulesets/ppma-main.json"
        ruleset = json.loads(template.read_text(encoding="utf-8"))
        require(not (root / "ci/main-ruleset.json").exists(), "duplicate ruleset template")
        require(
            ruleset.get("target") == "branch"
            and ruleset.get("enforcement") == "active"
            and ruleset.get("bypass_actors") == [],
            "ruleset: inactive or bypassable",
        )
        require(
            ruleset.get("conditions")
            == {"ref_name": {"include": ["~DEFAULT_BRANCH"], "exclude": []}},
            "ruleset: unexpected branch scope",
        )
        rules = {r["type"]: r.get("parameters", {}) for r in ruleset["rules"]}
        require(
            set(rules)
            == {"pull_request", "required_status_checks", "non_fast_forward", "deletion"},
            "ruleset: missing required protections",
        )
        status = rules["required_status_checks"]
        require(
            status.get("strict_required_status_checks_policy") is True
            and {s["context"] for s in status["required_status_checks"]} == REQUIRED,
            "ruleset: checks must match executable contexts and require an up-to-date branch",
        )
        review = rules["pull_request"]
        require(
            review.get("required_approving_review_count") == 0
            and review.get("require_code_owner_review") is False
            and review.get("require_last_push_approval") is False
            and review.get("dismiss_stale_reviews_on_push") is True
            and review.get("required_review_thread_resolution") is True,
            "ruleset: maintainer ready is the review signal; no additional approval gate (#277)",
        )
        owners = (root / ".github/CODEOWNERS").read_text(encoding="utf-8")
        for path in (
            "/contracts/",
            "/ci/",
            "/scripts/",
            "/.github/",
            "/Makefile",
            "/pyproject.toml",
            "/uv.lock",
        ):
            require(
                re.search(rf"(?m)^{re.escape(path)}\s+@\S+", owners) is not None,
                f"CODEOWNERS: missing {path}",
            )
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        problems.append(f"invalid Makefile/ruleset/ownership policy: {exc}")
    return problems


def main() -> int:
    """Validate files only; effective GitHub policy needs a separate admin audit."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    problems = validate(args.root)
    for problem in problems:
        print(f"CI_INTEGRITY_FAILED: {problem}")
    if problems:
        return 1
    print("CI_INTEGRITY_PASS (files only; live ruleset/merge denial is separate evidence)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
