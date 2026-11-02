"""Create-only biweekly candidate freeze from a finished Cadence evidence run (#1284).

This is the approved caller of :func:`scripts.ci_cadence_refs.create_biweekly_candidate`
(#1283 D11 fixes the release-week Tuesday and the candidate it freezes).  It runs only as a
``workflow_run`` observer of a completed ``cadence-evidence.yml`` run on ``main``, never as a
step inside that run: the lane executes the candidate tree, which must never be able to create
a ref.

A frozen candidate is not a release.  Nothing here authorizes a stable release, opens a release
PR, writes a gate status or replaces the #527 release path.  It writes at most one annotated
``refs/tags/biweekly-candidate-YYYY-MM-DD`` whose message is the canonical frozen-candidate
manifest, which is what ``scripts.ci_release`` reads and whose evidence gate still decides
whether a release may ever name that commit.
"""

from __future__ import annotations

import argparse
import http.client
import json
import os
import urllib.error
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.ci_cadence import CANDIDATE_PINS, DIGEST, SHA
from scripts.ci_cadence_actions import nightly_from_actions
from scripts.ci_cadence_audit import download_artifact
from scripts.ci_cadence_refs import create_biweekly_candidate
from scripts.ci_cadence_week import week
from scripts.ci_gate import GitHub
from scripts.ci_weekly_proof import _good_identity, _zip_json, write_proof_atomic

PREFIX = "biweekly-candidate-"
"""The immutable candidate namespace (#1283 D11)."""

RECEIPT = "candidate-pins-receipt.json"
"""The redacted pin receipt the Cadence evidence run publishes for this observer."""

OBSERVED = "OBSERVED_INPUTS"
"""The only receipt state whose seven pinned inputs may be frozen."""

NO_CANDIDATE_DUE = "not a release-week Tuesday: no candidate is due"
"""The Weekly tier's benign outcome: this observer stays green and writes no ref."""

_MAX_TEXT = 200
_API_ERRORS: tuple[type[BaseException], ...] = (
    OSError,
    ValueError,
    TypeError,
    KeyError,
    RuntimeError,
    http.client.HTTPException,
)


def _flat(value: Any) -> str:
    """Bound and flatten caller-visible text so no receipt can inject Markdown."""
    text = " ".join(str(value).split())
    return text[:_MAX_TEXT]


def _utc_moment(value: Any) -> datetime | None:
    """A UTC instant, or ``None`` when the value is not one."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.utcoffset() == UTC.utcoffset(None) else None


def _pins(receipt: Mapping[str, Any]) -> dict[str, str] | None:
    """Exactly the seven pinned inputs, each a SHA-256 digest, or ``None``."""
    pins = receipt.get("pins")
    if not isinstance(pins, Mapping) or set(pins) != set(CANDIDATE_PINS):
        return None
    if any(
        not isinstance(value, str) or DIGEST.fullmatch(value) is None for value in pins.values()
    ):
        return None
    return {name: pins[name] for name in CANDIDATE_PINS}


def _receipt(gh: Any, download: Callable[[int], bytes], *, run_id: int, attempt: int) -> Any:
    """The one exact-name pin receipt of this run and attempt, never another attempt's."""
    name = f"candidate-inputs-{run_id}-{attempt}"
    listing = gh.pages(f"/actions/runs/{run_id}/artifacts", key="artifacts", limit=100)
    if not isinstance(listing, list):
        return None
    matches = [
        item
        for item in listing
        if isinstance(item, Mapping)
        and item.get("name") == name
        and item.get("expired") is False
        and (item.get("workflow_run") or {}).get("id") == run_id
        and type(item.get("id")) is int
        and item["id"] > 0
    ]
    if len(matches) != 1:
        return None
    return _zip_json(download(matches[0]["id"]), RECEIPT)


class _PostCounter:
    """Count acknowledged ref creations, not tag-object POSTs or lost replies.

    An annotated tag object can be created without publishing its ref. A
    concurrent writer may win the ref race, and a lost ref POST response is
    not an acknowledgement even when a fresh read finds the desired tag.
    """

    def __init__(self, gh: Any) -> None:
        self._gh = gh
        self.acknowledged_ref_posts = 0
        self.ref_posts_attempted = 0
        self.ref_posts_rejected_4xx = 0
        # Preserve the version-1 422-only audit field for existing readers.
        self.ref_posts_rejected_422 = 0

    def call(self, method: str, path: str, *args: Any) -> Any:
        is_ref_post = method == "POST" and path == "/git/refs"
        if is_ref_post:
            self.ref_posts_attempted += 1
        try:
            response = self._gh.call(method, path, *args)
        except urllib.error.HTTPError as exc:
            # A definitive client rejection is not a lost reply. Timeouts and
            # rate-limit replies (408/429) remain ambiguous for audit safety.
            if is_ref_post and 400 <= exc.code < 500 and exc.code not in (408, 429):
                self.ref_posts_rejected_4xx += 1
                if exc.code == 422:
                    self.ref_posts_rejected_422 += 1
            raise
        if is_ref_post:
            self.acknowledged_ref_posts += 1
        return response


def freeze(
    gh: Any,
    download: Callable[[int], bytes],
    *,
    repo: str,
    run_id: int,
    attempt: int,
    source_sha: str,
    policy_approved: bool = False,
) -> dict[str, Any]:
    """Verify one completed Cadence evidence run and create at most one candidate tag.

    ``source_sha`` is the commit the observing Cadence evidence run executed (``main``'s
    tip); the candidate SHA it freezes is the proved Nightly the receipt names, and that is
    re-authenticated here rather than read from the receipt.
    """
    result: dict[str, Any] = {
        "schema_version": 1,
        "mode": "create-only biweekly candidate freeze; no release authorization",
        "source_run_id": run_id,
        "source_attempt": attempt,
        "source_sha": source_sha,
        "candidate_sha": None,
        "release_friday": None,
        "candidate": {"state": "BLOCKED", "reason": "evidence unavailable", "ref": None},
        "manifest_sha256": None,
        "created": False,
        "created_ambiguous": False,
        "ref_posts_attempted": 0,
        "ref_posts_acknowledged": 0,
        "ref_posts_rejected_4xx": 0,
        "ref_posts_rejected_422": 0,
        "stable_release": "NOT_AUTHORIZED",
    }

    def block(reason: str, *, state: str = "BLOCKED") -> dict[str, Any]:
        result["candidate"] = {"state": state, "reason": _flat(reason), "ref": None}
        return result

    if (
        type(run_id) is not int
        or run_id <= 0
        or type(attempt) is not int
        or attempt <= 0
        or not isinstance(source_sha, str)
        or SHA.fullmatch(source_sha) is None
    ):
        return block("invalid source identity")
    if policy_approved is not True:
        # Without the literal #1283 D11 approval this function reads and writes nothing.
        return block("#1283 candidate-freeze policy not approved")
    try:
        run = gh.call("GET", f"/actions/runs/{run_id}")
    except _API_ERRORS as exc:
        return block(f"source run unavailable ({type(exc).__name__})")
    if not _good_identity(run, repo=repo, run_id=run_id, attempt=attempt, sha=source_sha):
        return block("source workflow, SHA or latest attempt mismatch")
    if run.get("conclusion") != "success":
        return block(
            "source Cadence evidence run did not complete successfully",
            state="FAIL" if run.get("conclusion") in ("failure", "cancelled") else "BLOCKED",
        )
    created = _utc_moment(run.get("created_at"))
    if created is None:
        return block("source run has no valid UTC creation time")
    # The same classifier the lane used, read from the run's own event: a release-week
    # Tuesday is only the scheduled run, so a dispatch freezes nothing (#1284 F1).
    scheduled = run.get("event") == "schedule"
    tier = week(created, scheduled=scheduled)
    # A scheduled run outside the authenticated Tuesday window has no trusted
    # release-week identity. Never turn a missed candidate freeze into SKIPPED.
    # Manual dispatches remain benign non-candidate observations.
    if scheduled and tier["week"] is None:
        return block("scheduled run outside authenticated Tuesday window")
    if tier["tier"] != "biweekly":
        result["candidate"] = {"state": "SKIPPED", "reason": NO_CANDIDATE_DUE, "ref": None}
        return result

    try:
        receipt = _receipt(gh, download, run_id=run_id, attempt=attempt)
    except _API_ERRORS as exc:
        return block(f"candidate receipt unavailable ({type(exc).__name__})")
    if not isinstance(receipt, Mapping):
        return block("the published candidate receipt is missing or not the exact attempt's")
    state = receipt.get("state")
    # The authenticated source run was already classified as a release-week Tuesday.
    # A NOT_DUE receipt contradicts that tier; treating it as a benign skip would
    # hide a broken Tuesday freeze instead of exposing the missing candidate.
    if state == "NOT_DUE":
        return block("release-week candidate receipt contradicts scheduled tier")
    if state != OBSERVED:
        return block(f"candidate inputs were not observed ({_flat(state)})")
    candidate = receipt.get("candidate_sha")
    if not isinstance(candidate, str) or SHA.fullmatch(candidate) is None:
        return block("the receipt names no valid candidate SHA")
    pins = _pins(receipt)
    if pins is None:
        return block("candidate inputs incomplete or unpinned")
    nightly_run_id = receipt.get("source_nightly_run_id")
    nightly_attempt = receipt.get("source_nightly_attempt")
    if type(nightly_run_id) is not int or nightly_run_id <= 0:
        return block("proven Nightly run identity missing")
    if type(nightly_attempt) is not int or nightly_attempt <= 0:
        return block("proven Nightly attempt missing")
    # The receipt is a redacted claim about the Nightly. The Actions API is the proof:
    # nothing about a Nightly PASS is taken from the artifact the lane published.
    try:
        night = nightly_from_actions(
            gh, run_id=nightly_run_id, sha=candidate, attempt=nightly_attempt
        )
        source = gh.call("GET", f"/actions/runs/{nightly_run_id}")
    except _API_ERRORS as exc:
        return block(f"Nightly evidence unavailable ({type(exc).__name__})")
    if night.state != "PASS" or night.sha != candidate:
        return block(f"proven Nightly is not verifiable ({night.state}: {_flat(night.reason)})")
    if (
        not isinstance(source, Mapping)
        or source.get("id") != nightly_run_id
        or source.get("run_attempt") != nightly_attempt
        or source.get("head_sha") != candidate
    ):
        return block("the Nightly run changed during verification")
    completed = _utc_moment(source.get("updated_at"))
    if completed is None:
        return block("the Nightly run has no valid UTC completion time")

    name = f"{PREFIX}{tier['week']}"
    writes = _PostCounter(gh)

    def record_creation() -> None:
        # Raw write facts must survive a later BLOCKED verification result.
        # Definitive 4xx rejections are not lost replies; tag-object POSTs do not count.
        result["ref_posts_attempted"] = writes.ref_posts_attempted
        if writes.ref_posts_attempted:
            # Known input identity survives a post-write verification failure.
            # Do not turn a BLOCKED candidate verdict into an accepted ref.
            result["attempted_candidate_ref"] = name
            result["candidate_sha"] = candidate
            result["release_friday"] = tier["release_friday"]
        result["ref_posts_acknowledged"] = writes.acknowledged_ref_posts
        result["ref_posts_rejected_4xx"] = writes.ref_posts_rejected_4xx
        result["ref_posts_rejected_422"] = writes.ref_posts_rejected_422
        result["created"] = writes.acknowledged_ref_posts > 0
        result["created_ambiguous"] = (
            writes.ref_posts_attempted
            > writes.acknowledged_ref_posts + writes.ref_posts_rejected_4xx
        )

    try:
        decision = create_biweekly_candidate(
            writes,
            name=name,
            desired_sha=candidate,
            pins=pins,
            cutoff_at=created.isoformat(),
            nightly_completed_at=completed.isoformat(),
            night=night,
            # Reached only with the literal approval above, exactly as the Weekly observer.
            policy_approved=True,
        )
    except _API_ERRORS as exc:
        record_creation()
        return block(f"candidate API evidence unavailable ({type(exc).__name__})")
    record_creation()
    result["candidate_sha"] = candidate
    result["release_friday"] = tier["release_friday"]
    result["manifest_sha256"] = decision.manifest_digest
    result["candidate"] = {
        "state": decision.state,
        "reason": _flat(decision.reason),
        "ref": name if decision.state == "PASS" else None,
    }
    return result


def summary(report: Mapping[str, Any]) -> str:
    """Deterministic Markdown from fixed fields; never tokens, transcripts or ref dumps."""
    candidate = report["candidate"]
    skipped = candidate["state"] == "SKIPPED"
    ref = candidate["ref"] or ("none due" if skipped else "BLOCKED")
    print_sha = report["candidate_sha"] or ("none due" if skipped else "BLOCKED")
    creation = (
        "yes (acknowledged)"
        if report["created"]
        else "unconfirmed (ref POST attempted without acknowledgement)"
        if report.get("created_ambiguous")
        else "no (ref POST rejected HTTP 4xx)"
        if report.get("ref_posts_rejected_4xx")
        else "no (no ref creation attempted)"
    )
    lines = [
        "## Biweekly candidate freeze (#1284; create-only)",
        "",
        "A frozen candidate is not a release: matrix and sign-off still decide the release.",
        "",
        f"- State: {candidate['state']}",
        f"- Candidate ref: {ref}",
        f"- Candidate SHA: {print_sha}",
        f"- Release Friday: {report['release_friday'] or ('none due' if skipped else 'BLOCKED')}",
        f"- Source run / attempt: {report['source_run_id']} / {report['source_attempt']}",
        f"- Attempted candidate ref: {report.get('attempted_candidate_ref') or 'none'}",
        f"- Tag created by this run: {creation}",
        "- Ref POST attempted / acknowledged / HTTP 4xx: "
        f"{report.get('ref_posts_attempted', 0)} / "
        f"{report.get('ref_posts_acknowledged', 0)} / "
        f"{report.get('ref_posts_rejected_4xx', 0)}",
    ]
    if report["manifest_sha256"]:
        lines.append(f"- Frozen manifest SHA-256: {report['manifest_sha256']}")
    lines += [f"- Reason: {candidate['reason']}", "", "Stable release: NOT_AUTHORIZED.", ""]
    return "\n".join(lines)


def _receipt_file(path: Path) -> Mapping[str, Any]:
    """Read a receipt the workflow already downloaded; ``{}`` when it is unusable."""
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeError):
        return {}
    return value if isinstance(value, dict) else {}


def main() -> int:
    """Verify one completed Cadence evidence run; freeze only on a complete receipt."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument("--source-sha", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--policy-approved",
        action="store_true",
        help="literal #1283 D11 approval of the biweekly-candidate-YYYY-MM-DD namespace",
    )
    args = parser.parse_args()
    token, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    if not token:
        raise SystemExit("BLOCKED: missing GitHub token")
    gh = GitHub(repo, token)
    result = freeze(
        gh,
        lambda artifact_id: download_artifact(repo, token, artifact_id),
        repo=repo,
        run_id=args.run_id,
        attempt=args.attempt,
        source_sha=args.source_sha,
        policy_approved=args.policy_approved,
    )
    write_proof_atomic(args.out, result)
    print(summary(result))
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write(summary(result))
    # A refused freeze is visibly red; a Weekly Tuesday and an idempotent rerun are green.
    return 0 if result["candidate"]["state"] in ("PASS", "SKIPPED") else 1


if __name__ == "__main__":
    raise SystemExit(main())
