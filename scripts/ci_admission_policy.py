"""Pure, offline admission triage. No GitHub permissions or approval side effects.

This module deliberately does NOT set a commit status, add the maintainer-only
ready label, or authorize auto-merge. Trusted automation may consume a verdict
only after an owner-approved ADR and paired Health Suite gate change.
"""

from __future__ import annotations

import re
from typing import Any

REQUIRED_CHECKS = frozenset({"check", "hygiene", "ci-integrity"})
SENSITIVE_PREFIXES = (
    ".github/",
    "ci/",
    "contracts/",
    "docs/adr/",
    "scripts/ci_",
)
SENSITIVE_EXACT = frozenset({"Makefile", "AGENTS.md", "uv.lock"})
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def evaluate(snapshot: dict[str, Any]) -> dict[str, Any]:
    """A deterministic advisory decision over *trusted, SHA-bound* input facts.

    The caller must gather data through trusted APIs and verify authentic job
    provenance. Arbitrary JSON from PR code is NOT a trustworthy input.
    """
    problems: list[str] = []

    def verdict(state: str, reason: str) -> dict[str, Any]:
        return {"verdict": state, "reason": reason}

    sha = snapshot.get("head_sha")
    if not isinstance(sha, str) or not SHA_RE.fullmatch(sha):
        return verdict("BLOCKED", "invalid candidate SHA")
    if snapshot.get("reviewed_sha") != sha:
        return verdict("BLOCKED", "AI review is stale or missing on this SHA")
    checks = snapshot.get("checks")
    if not isinstance(checks, dict) or any(
        checks.get(name) != "success" for name in REQUIRED_CHECKS
    ):
        return verdict(
            "BLOCKED", "missing, pending or failed required deterministic check"
        )
    if snapshot.get("draft") is not False or snapshot.get("mergeable") is not True:
        return verdict("BLOCKED", "draft or missing/negative mergeability proof")
    if snapshot.get("shared_head") is not False:
        return verdict("BLOCKED", "duplicate head ownership not excluded")
    paths = snapshot.get("changed_paths")
    if not isinstance(paths, list) or not paths or not all(
        isinstance(p, str) for p in paths
    ):
        return verdict("BLOCKED", "missing trusted changed-file inventory")
    if any(
        path in SENSITIVE_EXACT or path.startswith(SENSITIVE_PREFIXES) for path in paths
    ):
        problems.append("sensitive code/contract/CI policy files")
    review = snapshot.get("ai_review")
    if not isinstance(review, dict) or review.get("coverage") != "complete":
        problems.append("AI review incomplete or unavailable")
    else:
        if review.get("sha") != sha:
            return verdict("BLOCKED", "AI report belongs to a different SHA")
        if review.get("omitted_findings") not in (0,):
            problems.append("AI findings omitted from report")
        findings = review.get("findings")
        if not isinstance(findings, list):
            problems.append("invalid AI findings evidence")
        elif any(
            not isinstance(f, dict) or f.get("severity") in ("high", "medium")
            or f.get("severity") not in ("high", "medium", "low")
            for f in findings
        ):
            problems.append("AI findings require human triage")
    if problems:
        return verdict("ESCALATE", "; ".join(problems))
    scenarios = snapshot.get("scenarios")
    if scenarios is None:
        return verdict("RUN_SCENARIOS", "eligible for paired S1/S2 execution")
    if (
        not isinstance(scenarios, dict)
        or scenarios.get("ppma_sha") != sha
        or scenarios.get("suite_sha") != snapshot.get("pinned_suite_sha")
        or not isinstance(scenarios.get("suite_sha"), str)
        or not SHA_RE.fullmatch(scenarios["suite_sha"])
        or scenarios.get("s1") != "success"
        or scenarios.get("s2") != "success"
        or scenarios.get("evidence_verified") is not True
    ):
        return verdict("BLOCKED", "incomplete or stale S1/S2 evidence")
    return verdict(
        "ELIGIBLE_FOR_POLICY_APPROVAL",
        "all supplied trusted evidence qualifies; existing maintainer ready is still required",
    )
