"""Read-only audit of GitHub-side CI merge enforcement (PPMA #163).

Use an admin-capable token. This script reads secret metadata only, never values,
and never changes any setting. Kept outside make check to avoid PR admin access.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any

REQUIRED_WORKFLOWS = (
    "ci.yml", "hygiene.yml", "gate.yml", "nightly.yml", "anti-corruption-gate.yml"
)
REQUIRED_CONTEXTS = frozenset({"check", "hygiene", "anti-corruption-gate", "merge-gate"})


def covers_main(ruleset: dict[str, Any]) -> bool:
    """Fail closed if scope or enforcement does not definitively cover main."""
    if ruleset.get("target") != "branch" or ruleset.get("enforcement") != "active":
        return False
    names = (ruleset.get("conditions") or {}).get("ref_name") or {}
    inc, exc = names.get("include") or [], names.get("exclude") or []
    return any(x in inc for x in ("~DEFAULT_BRANCH", "refs/heads/main")) and not any(
        x in exc for x in ("~DEFAULT_BRANCH", "refs/heads/main")
    )


def evaluate(
    actions: dict[str, Any],
    workflows: list[dict[str, Any]],
    rulesets: list[dict[str, Any]],
    suite_key_exists: bool,
) -> list[str]:
    """List absent safeguards. Passing this is not a substitute for a real red PR."""
    errors: list[str] = []
    if actions.get("enabled") is not True:
        errors.append("GitHub Actions is disabled (check organization policy)")
    active = {
        str(w.get("path", "")).rsplit("/", 1)[-1]
        for w in workflows
        if w.get("state") == "active"
    }
    for name in REQUIRED_WORKFLOWS:
        if name not in active:
            errors.append(f"workflow {name} is not active")
    if not suite_key_exists:
        errors.append("SUITE_DEPLOY_KEY Actions secret is missing")
    applicable = [rule for rule in rulesets if covers_main(rule)]
    if not applicable:
        errors.append("no active branch ruleset covers main")
        return errors
    if any(rule.get("bypass_actors") for rule in applicable):
        errors.append("main has ruleset bypass actors; review exceptions")
    types = {r.get("type") for group in applicable for r in group.get("rules", [])}
    for kind in ("deletion", "non_fast_forward", "pull_request"):
        if kind not in types:
            errors.append(f"main is missing rule {kind}")
    contexts: set[str] = set()
    for group in applicable:
        for rule in group.get("rules", []):
            if rule.get("type") == "required_status_checks":
                params = rule.get("parameters") or {}
                if params.get("strict_required_status_checks_policy") is True:
                    contexts.update(
                        str(c.get("context", ""))
                        for c in params.get("required_status_checks", [])
                    )
    for context in sorted(REQUIRED_CONTEXTS - contexts):
        errors.append(f"main must require up-to-date status check {context}")
    return errors


class GitHubAPI:
    """Minimal read-only GitHub REST client."""

    def __init__(self, repo: str, token: str) -> None:
        self.repo = repo
        self.token = token
        self.base = os.environ.get("GITHUB_API_URL", "https://api.github.com").rstrip("/")

    def get(self, path: str) -> Any:
        req = urllib.request.Request(
            f"{self.base}/repos/{self.repo}/{path}",
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(req, timeout=20) as response:
            return json.load(response)

    def has_secret(self, name: str) -> bool:
        try:
            self.get(f"actions/secrets/{name}")
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return False
            raise
        return True


def main() -> int:
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        print("ci-audit: set GH_TOKEN to an admin-capable token (GH_TOKEN=$(gh auth token))")
        return 2
    repo = os.environ.get("CI_AUDIT_REPO", "ThinkFlowLab/PPMA")
    api = GitHubAPI(repo, token)
    try:
        actions = api.get("actions/permissions")
        workflows = api.get("actions/workflows?per_page=100").get("workflows", [])
        entries = api.get("rulesets?includes_parents=true&per_page=100")
        rulesets = [
            api.get(f"rulesets/{entry['id']}?includes_parents=true")
            for entry in entries
            if entry.get("enforcement") == "active"
        ]
        secret_present = api.has_secret("SUITE_DEPLOY_KEY")
    except (urllib.error.HTTPError, urllib.error.URLError, ValueError, KeyError) as exc:
        print(f"ci-audit: unable to read settings ({exc}); use a repo-admin token", file=sys.stderr)
        return 2
    missing = evaluate(actions, workflows, rulesets, secret_present)
    for reason in missing:
        print(f"FAIL: {reason}")
    if missing:
        print("See docs/ops/ci-enforcement.md")
        return 1
    print("PASS: main's CI enforcement settings are present.")
    print("Still verify real green workflow runs and a deliberately failing PR blocked by GitHub.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
