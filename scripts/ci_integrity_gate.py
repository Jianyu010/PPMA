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
                "AI_REVIEW_MODEL": "${{ vars.AI_REVIEW_MODEL }}",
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
            review.get("required_approving_review_count", 0) >= 1
            and review.get("require_code_owner_review") is True
            and review.get("dismiss_stale_reviews_on_push") is True
            and review.get("required_review_thread_resolution") is True,
            "ruleset: human/code-owner review must survive no unreviewed push",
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
