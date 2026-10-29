"""Human-attested, immutable Weekly MANUAL rollback labels (#1893).

Never use this route for the automated `weekly-YYYY-MM-DD` PASS namespace,
latest-weekly-pass, a biweekly candidate, stable release or merge-gate.
The only authority here is an owner's recorded manual attestation; it does not
prove an automated full run. No untrusted candidate code is executed.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import urllib.error
from contextlib import suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from scripts.ci_gate import GitHub

REPO = "Jianyu010/PPMA"
OWNER = "Jianyu010"
ISSUE = 1893
SHA = re.compile(r"[0-9a-f]{40}\Z")
COMMENT_URL = re.compile(rf"https://github\.com/{REPO}/issues/{ISSUE}#issuecomment-([1-9][0-9]*)\Z")
ACKNOWLEDGMENT = "MANUAL ROLLBACK ONLY"
OUTCOMES = frozenset({"PASS", "OVERRULE"})
_REASONS = re.compile(r"[\w \-.,;:()/\u4e00-\u9fff]{12,160}\Z", re.UNICODE)


def _tag(gh: Any, name: str) -> dict[str, Any] | None:
    """Fetch exactly one annotated ref and its immutable annotation."""
    try:
        ref = gh.call("GET", f"/git/ref/tags/{name}")
    except urllib.error.HTTPError as exc:
        if exc.code == 404:
            return None
        raise
    if (
        not isinstance(ref, dict)
        or ref.get("ref") != f"refs/tags/{name}"
        or not isinstance(ref.get("object"), dict)
        or ref["object"].get("type") != "tag"
        or not isinstance(ref["object"].get("sha"), str)
        or not SHA.fullmatch(ref["object"]["sha"])
    ):
        raise ValueError("unexpected tag reference")
    tag = gh.call("GET", f"/git/tags/{ref['object']['sha']}")
    if (
        not isinstance(tag, dict)
        or tag.get("tag") != name
        or not isinstance(tag.get("object"), dict)
    ):
        raise ValueError("unexpected annotation")
    if tag["object"].get("type") != "commit" or not isinstance(tag.get("message"), str):
        raise ValueError("non-commit manual tag")
    return tag


def _receipt(
    *,
    candidate_sha: str,
    actor: str,
    outcome: str,
    evidence: str,
    reason: str,
    comment_digest: str,
) -> str:
    """Canonical durable annotation: never claim an automated Weekly PASS."""
    return (
        "PPMA MANUAL WEEKLY ROLLBACK — NOT AUTOMATED PASS\n"
        f"candidate_sha: {candidate_sha}\n"
        f"operator: {actor}\n"
        f"manual_outcome: {outcome}\n"
        f"evidence_comment: {evidence}\n"
        f"evidence_comment_sha256: {comment_digest}\n"
        f"reason: {reason}\n"
        "promotion: NOT_AUTHORIZED\n"
    )


def attest(
    gh: Any,
    *,
    actor: str,
    repo: str,
    branch: str,
    run_sha: str,
    candidate_sha: str,
    evidence_url: str,
    reason: str,
    outcome: str,
    acknowledgement: str,
    run_id: int,
    attempt: int,
    now: datetime,
) -> dict[str, Any]:
    """Write at most one annotated, create-only human rollback ref.

    User-supplied evidence is corroborated with a comment authored by the same
    account on #1893. The comment must bind the exact SHA and chosen outcome.
    Re-reading ambiguous POST results is allowed; a second ref POST is not.
    """
    result: dict[str, Any] = {
        "schema_version": 1,
        "mode": "MANUAL_ATTESTATION_ONLY",
        "operator": actor,
        "manual_outcome": outcome,
        "evidence_comment": evidence_url,
        "candidate_sha": candidate_sha if isinstance(candidate_sha, str) else None,
        "tag": None,
        "state": "BLOCKED",
        "reason": "manual evidence not verified",
        "created": False,
        "biweekly_candidate": "NOT_AUTHORIZED",
        "stable_release": "NOT_AUTHORIZED",
    }

    def block(why: str) -> dict[str, Any]:
        result["reason"] = why
        return result

    if (
        actor != OWNER
        or repo != REPO
        or branch != "refs/heads/main"
        or acknowledgement != ACKNOWLEDGMENT
        or outcome not in OUTCOMES
        or not isinstance(run_sha, str)
        or not SHA.fullmatch(run_sha)
        or not isinstance(candidate_sha, str)
        or not SHA.fullmatch(candidate_sha)
        or not isinstance(reason, str)
        or not _REASONS.fullmatch(reason)
        or type(run_id) is not int
        or run_id <= 0
        or type(attempt) is not int
        or attempt <= 0
        or not isinstance(now, datetime)
        or now.utcoffset() != UTC.utcoffset(None)
    ):
        return block("manual authority, source, SHA or acknowledgement invalid")
    if not isinstance(evidence_url, str) or (match := COMMENT_URL.fullmatch(evidence_url)) is None:
        return block("a same-repo manual evidence comment URL is required")
    # Only exact GitHub URL syntax is permitted: no query strings, redirects,
    # userinfo or other destinations. The regex above checks the complete URI.
    parsed = urlsplit(evidence_url)
    if parsed.scheme != "https" or parsed.netloc != "github.com":
        return block("invalid evidence origin")
    name = f"weekly-manual-{now.date().isoformat()}-{candidate_sha[:12]}"
    expected_comment_id = int(match.group(1))
    try:
        compare = gh.call("GET", f"/compare/{candidate_sha}...main?per_page=1")
        if not isinstance(compare, dict) or compare.get("status") not in ("ahead", "identical"):
            return block("candidate is not on main ancestry")
        # The author and body are read from the authenticated GitHub API, not
        # from the dispatch form. A link alone is not manual execution evidence.
        comment = gh.call("GET", f"/issues/comments/{expected_comment_id}")
        if (
            not isinstance(comment, dict)
            or comment.get("id") != expected_comment_id
            or comment.get("html_url") != evidence_url
            or comment.get("issue_url") != f"https://api.github.com/repos/{REPO}/issues/{ISSUE}"
            or not isinstance(comment.get("user"), dict)
            or comment["user"].get("login") != actor
            or not isinstance(comment.get("body"), str)
            or len(comment["body"]) > 20000
            or f"Candidate SHA: {candidate_sha}" not in comment["body"].splitlines()
            or f"Outcome: {outcome}" not in comment["body"].splitlines()
            or "MANUAL_WEEKLY_RUN" not in comment["body"].splitlines()
            or "Run checks: " not in comment["body"]
        ):
            return block("manual evidence comment identity or attestation mismatch")
        comment_digest = hashlib.sha256(comment["body"].encode("utf-8")).hexdigest()
        message = _receipt(
            candidate_sha=candidate_sha,
            actor=actor,
            outcome=outcome,
            evidence=evidence_url,
            reason=reason,
            comment_digest=comment_digest,
        )
        # Exact annotation binding makes a retry idempotent. A conflicting
        # annotation/ref is BLOCKED even if it targets the same commit.
        old = _tag(gh, name)
        if old is not None:
            if old["object"].get("sha") != candidate_sha or old["message"] != message:
                return block("manual tag already exists with different attestation")
            result.update(tag=name, state="MANUAL_ATTESTED", reason="already exists")
            return result
        tag = gh.call(
            "POST",
            "/git/tags",
            {"tag": name, "message": message, "object": candidate_sha, "type": "commit"},
        )
        if (
            not isinstance(tag, dict)
            or not isinstance(tag.get("sha"), str)
            or not SHA.fullmatch(tag["sha"])
        ):
            return block("annotation creation not confirmed")
        # Create-only Git ref. Never use PATCH/DELETE and never retry an
        # ambiguous POST: reread it to distinguish success from failure.
        with suppress(OSError, ValueError, TypeError, urllib.error.HTTPError):
            gh.call("POST", "/git/refs", {"ref": f"refs/tags/{name}", "sha": tag["sha"]})
        final = _tag(gh, name)
        if (
            final is None
            or final["object"].get("sha") != candidate_sha
            or final["message"] != message
        ):
            return block("manual ref unconfirmed or conflicting")
        result.update(
            tag=name,
            state="MANUAL_ATTESTED",
            reason="create-only manual rollback ref",
            created=True,
        )
        return result
    except (OSError, ValueError, TypeError, KeyError, urllib.error.HTTPError):
        return block("GitHub manual attestation evidence unavailable")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--evidence-url", required=True)
    parser.add_argument("--outcome", choices=sorted(OUTCOMES), required=True)
    parser.add_argument("--reason", required=True)
    parser.add_argument("--acknowledge", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    gh = GitHub(os.environ.get("GITHUB_REPOSITORY", ""), os.environ.get("GITHUB_TOKEN", ""))
    try:
        run_id = int(os.environ.get("GITHUB_RUN_ID", "0"))
        attempt = int(os.environ.get("GITHUB_RUN_ATTEMPT", "0"))
    except ValueError:
        run_id, attempt = 0, 0
    result = attest(
        gh,
        actor=os.environ.get("GITHUB_ACTOR", ""),
        repo=os.environ.get("GITHUB_REPOSITORY", ""),
        branch=os.environ.get("GITHUB_REF", ""),
        run_sha=os.environ.get("GITHUB_SHA", ""),
        candidate_sha=args.sha,
        evidence_url=args.evidence_url,
        outcome=args.outcome,
        reason=args.reason,
        acknowledgement=args.acknowledge,
        run_id=run_id,
        attempt=attempt,
        now=datetime.now(UTC),
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as stream:
            stream.write("## MANUAL / OVERRULE Weekly rollback (never automated PASS)\n\n")
            stream.write(f"State: {result['state']}\n\n")
            stream.write(f"Candidate SHA: {result['candidate_sha']}\n\n")
            stream.write(f"Operator: {result['operator']}\n\n")
            stream.write(f"Manual outcome: {result['manual_outcome']}\n\n")
            stream.write(f"Evidence comment: {result['evidence_comment']}\n\n")
            stream.write(f"Rollback tag: {result['tag'] or 'BLOCKED'}\n\n")
            stream.write(f"Reason: {result['reason']}\n\n")
            stream.write("Biweekly candidate and release: NOT_AUTHORIZED.\n")
    return 0 if result["state"] == "MANUAL_ATTESTED" else 2


if __name__ == "__main__":
    raise SystemExit(main())
