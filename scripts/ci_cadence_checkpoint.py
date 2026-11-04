"""Create-only Weekly rollback checkpoint from a finished Weekly run (#1284).

This is the approved caller of :func:`scripts.ci_cadence_refs.create_weekly_checkpoint`
(#1283 D11 approves the ``weekly-YYYY-MM-DD`` namespace).  It runs only as a
``workflow_run`` observer of a completed ``cadence-evidence.yml`` run on ``main``:
a step inside that run cannot authenticate its own not-yet-uploaded artifacts, and
the Weekly lane executes the candidate tree, which must never be able to create a ref.

A checkpoint is a rollback point.  Nothing here freezes a biweekly candidate,
authorizes a stable release, writes a gate status or replaces the #527 release path.
A release-week Tuesday runs the biweekly lane instead of Weekly
(:mod:`scripts.ci_cadence_week`), so that run yields ``SKIPPED`` and no tag.
"""

from __future__ import annotations

import argparse
import contextlib
import hashlib
import http.client
import json
import os
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from scripts.ci_cadence import (
    DIGEST,
    SHA,
    STANDARD_SECONDARY_PLATFORMS,
    validate_rotation_config,
    weekly,
)
from scripts.ci_cadence_actions import nightly_from_actions
from scripts.ci_cadence_audit import download_artifact
from scripts.ci_cadence_refs import create_weekly_checkpoint
from scripts.ci_cadence_week import NO_WEEKLY_CHECKPOINT, week
from scripts.ci_gate import GitHub
from scripts.ci_weekly_proof import _good_identity, inspect, write_proof_atomic

_REPO = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\Z")
_JOBS = {"audit", "weekly", "weekly_fake"}
# The Weekly lane runs `tests.scenarios run` with no `--judge-model`, so a PASS means no judge
# model scored an answer; the manifest pin records that fact instead of leaving the pin empty.
_JUDGE_UNUSED = "none"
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
    return " ".join(str(value).split())[:_MAX_TEXT]


def _utc_moment(value: Any) -> datetime | None:
    """The source run's own UTC creation instant, never a caller choice."""
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.utcoffset() == UTC.utcoffset(None) else None


def _manifest(
    *,
    source_run_id: int,
    source_attempt: int,
    source_sha: str,
    candidate: str,
    nightly_run_id: int,
    nightly_attempt: int,
    artifacts: Mapping[str, Any],
    coverage_manifest_sha256: str | None = None,
) -> str:
    """One canonical digest binding the tag to the exact evidence that was verified."""
    payload = {
        "artifacts": {name: artifacts[name] for name in sorted(artifacts)},
        "candidate": {
            "nightly_attempt": nightly_attempt,
            "nightly_run_id": nightly_run_id,
            "sha": candidate,
        },
        "coverage_manifest_sha256": coverage_manifest_sha256,
        "source": {"attempt": source_attempt, "run_id": source_run_id, "sha": source_sha},
    }
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class _PostCounter:
    """Distinguish an attempted ref POST from an acknowledged creation.

    A 422 duplicate or lost response may leave the desired ref present after a
    fresh GET, but that does not prove this observer created it. Never report
    such a race/ambiguous response as a newly created checkpoint.
    """

    def __init__(self, gh: Any) -> None:
        self._gh = gh
        self.posts = 0
        self.acknowledged_posts = 0

    def call(self, method: str, path: str, *args: Any) -> Any:
        if method == "POST":
            self.posts += 1
            response = self._gh.call(method, path, *args)
            self.acknowledged_posts += 1
            return response
        return self._gh.call(method, path, *args)


def _artifact_bytes(gh: Any, url: str) -> bytes:
    import urllib.parse
    import urllib.request

    class _NoTokenBesides(urllib.request.HTTPRedirectHandler):
        def redirect_request(
            self,
            req: urllib.request.Request,
            fp: Any,
            code: int,
            msg: str,
            headers: Any,
            newurl: str,
        ) -> urllib.request.Request | None:
            moved = super().redirect_request(req, fp, code, msg, headers, newurl)
            if moved is not None and urllib.parse.urlsplit(newurl).hostname != "api.github.com":
                moved.remove_header("Authorization")
            return moved

    req = urllib.request.Request(url)
    req.add_header("Authorization", f"Bearer {gh.token}")
    req.add_header("Accept", "application/vnd.github+json")
    with urllib.request.build_opener(_NoTokenBesides).open(req, timeout=60) as resp:
        return bytes(resp.read())


def _row_accounting(
    gh: Any,
    candidate: str | None,
    secondary_evidence: Sequence[Mapping[str, Any]] | None,
) -> tuple[list[str], list[str], list[str], list[str]]:
    cfg_text: str | None = None
    if candidate and SHA.fullmatch(candidate):
        try:
            remote_cfg = gh.call(
                "GET",
                f"/contents/docs/ops/cadence-rotation.json?ref={candidate}",
            )
            if isinstance(remote_cfg, dict) and "content" in remote_cfg:
                import base64

                cfg_text = base64.b64decode(remote_cfg["content"]).decode("utf-8")
        except Exception:
            pass

    if cfg_text is None:
        rotation_file = Path("docs/ops/cadence-rotation.json")
        if rotation_file.is_file():
            with contextlib.suppress(Exception):
                cfg_text = rotation_file.read_text(encoding="utf-8")

    rows_ran: list[str] = ["linux"]
    rows_blocked: list[str] = []
    rows_not_configured: list[str] = list(STANDARD_SECONDARY_PLATFORMS)
    rows_not_proven: list[str] = []

    if cfg_text:
        try:
            cfg = json.loads(cfg_text)
            val = validate_rotation_config(cfg)
            configured_platforms = {r["platform"] for r in val["rows"]}
            rows_not_configured = [
                p for p in STANDARD_SECONDARY_PLATFORMS if p not in configured_platforms
            ]
            for r in val["rows"]:
                if r.get("primary"):
                    continue
                if not r.get("runner"):
                    rows_blocked.append(r["id"])
                    rows_not_proven.append(r["id"])
                else:
                    rows_not_proven.append(r["id"])
        except Exception:
            pass

    if secondary_evidence is not None:
        for item in secondary_evidence:
            if candidate and item.get("sha") and item.get("sha") != candidate:
                continue
            row_id = str(item.get("id") or item.get("platform") or "unknown")
            if item.get("result") == "PASS":
                if row_id not in rows_ran:
                    rows_ran.append(row_id)
                if row_id in rows_not_proven:
                    rows_not_proven.remove(row_id)
            else:
                if row_id not in rows_not_proven:
                    rows_not_proven.append(row_id)
                if item.get("result") == "BLOCKED" and row_id not in rows_blocked:
                    rows_blocked.append(row_id)

    return rows_ran, rows_blocked, rows_not_configured, rows_not_proven


def advance(
    gh: Any,
    download: Callable[[int], bytes],
    *,
    repo: str,
    run_id: int,
    attempt: int,
    sha: str,
    policy_approved: bool = False,
    secondary_evidence: Sequence[Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Verify one completed Weekly run and create at most one checkpoint tag."""
    result: dict[str, Any] = {
        "schema_version": 1,
        "mode": "create-only Weekly rollback checkpoint; no release authorization",
        "source_run_id": run_id,
        "source_attempt": attempt,
        "source_sha": sha,
        "proven_nightly_sha": None,
        "proven_nightly_attempt": None,
        "checkpoint": {"state": "BLOCKED", "reason": "evidence unavailable", "ref": None},
        "proof_manifest_sha256": None,
        "environment_digest": None,
        # #2100: what the checkpoint manifest pins, and the authenticated artifact digests it
        # attests. Only a PASS fills them; every other decision leaves them empty.
        "version": None,
        "backend": None,
        "model": None,
        "judge": None,
        "artifact_sha256": {},
        "source_completed_at": None,
        "created": False,
        "biweekly_candidate": "NOT_AUTHORIZED",
        "stable_release": "NOT_AUTHORIZED",
        "coverage_manifest_sha256": None,
        "required_coverage_verdict": None,
        "recovery_verdict": None,
        "performance_verdict": None,
        # F20: a SKIPPED or early-FAIL receipt never reaches inspect(), yet must keep a
        # rollout state the weekly-checkpoint.yml fallback shape accepts, or the fallback
        # would rewrite a legitimate SKIPPED as its generic BLOCKED template.
        "legacy_rollout_state": "NOT_PERMITTED",
        "full_cadence_contract": "NOT_AUTHORIZED",
    }
    try:
        rows_ran, rows_blocked, rows_not_configured, rows_not_proven = _row_accounting(
            gh, sha, secondary_evidence
        )
        result["rows_ran"] = rows_ran
        result["rows_blocked"] = rows_blocked
        result["rows_not_configured"] = rows_not_configured
        result["rows_not_proven"] = rows_not_proven
    except Exception:
        pass

    def block(reason: str, *, state: str = "BLOCKED") -> dict[str, Any]:
        # Every reason is bounded here so the receipt always fits its upload shape.
        result["checkpoint"] = {"state": state, "reason": _flat(reason), "ref": None}
        # F40: a refused checkpoint never carries the proof's full-cadence contract; the
        # contract belongs to a verified run, not to a receipt that refused its checks.
        result["full_cadence_contract"] = "NOT_AUTHORIZED"
        return result

    if (
        type(run_id) is not int
        or run_id <= 0
        or type(attempt) is not int
        or attempt <= 0
        or not isinstance(sha, str)
        or not SHA.fullmatch(sha)
        or not isinstance(repo, str)
        or not _REPO.fullmatch(repo)
    ):
        return block("invalid source identity")
    if policy_approved is not True:
        # Without the literal #1283 D11 approval this function reads and writes nothing.
        return block("#1283 Weekly checkpoint policy not approved")
    try:
        run = gh.call("GET", f"/actions/runs/{run_id}")
    except _API_ERRORS as exc:
        return block(f"source run unavailable ({type(exc).__name__})")
    if not _good_identity(run, repo=repo, run_id=run_id, attempt=attempt, sha=sha):
        return block("source workflow, SHA or latest attempt mismatch")
    if run.get("conclusion") != "success":
        return block(
            "source Weekly workflow did not complete successfully",
            state="FAIL" if run.get("conclusion") in ("failure", "cancelled") else "BLOCKED",
        )
    created = _utc_moment(run.get("created_at"))
    if created is None:
        return block("source run has no valid UTC creation time")
    # Scheduled runs may start after midnight UTC (the runner has been delayed
    # for hours). Use the authenticated scheduled Tuesday, not the actual UTC
    # creation day, or retries can mint a different immutable checkpoint date.
    # Manual dispatches retain their existing observed UTC-day naming rule.
    scheduled = run.get("event") == "schedule"
    tier = week(created, scheduled=scheduled)
    if scheduled and tier["week"] is None:
        return block("scheduled run outside authenticated Tuesday window")
    checkpoint_date = tier["week"] if scheduled else created.date().isoformat()
    # The lane and this observer must agree on the tier, so both read the run's own
    # event: a release-week Tuesday is a biweekly week only when it is the scheduled
    # run, and a dispatch is a Weekly run whatever day the calendar says (#1284 F6).
    if tier["tier"] == "biweekly":
        # A release-week Tuesday runs the biweekly lane (#1284), which is not a Weekly
        # run: there is no Weekly evidence to prove and no weekly-YYYY-MM-DD tag due.
        result["checkpoint"] = {"state": "SKIPPED", "reason": NO_WEEKLY_CHECKPOINT, "ref": None}
        return result

    report = inspect(gh, download, repo=repo, run_id=run_id, attempt=attempt, sha=sha)
    result["coverage_manifest_sha256"] = report.get("coverage_manifest_sha256")
    result["required_coverage_verdict"] = report.get("required_coverage_verdict")
    result["recovery_verdict"] = report.get("recovery_verdict")
    result["performance_verdict"] = report.get("performance_verdict")
    result["legacy_rollout_state"] = report.get("legacy_rollout_state") or "NOT_PERMITTED"
    result["full_cadence_contract"] = report.get("full_cadence_contract", "NOT_AUTHORIZED")
    if report.get("state") != "OBSERVED_PASS":
        return block(
            f"Weekly proof not authenticated ({_flat(report.get('state'))}: "
            f"{_flat(report.get('reason'))})"
        )
    if result.get("required_coverage_verdict") != "PASS":
        # F17: exactly PASS verifies; FAIL/BLOCKED carry their state and a missing or
        # null verdict (no coverage evidence at all) fails closed as BLOCKED.
        coverage_state = result.get("required_coverage_verdict")
        return block(
            "required coverage not verified "
            f"({_flat(coverage_state) if coverage_state in ('FAIL', 'BLOCKED') else 'missing'})"
        )
    # F37: a PASS must name the reviewed coverage manifest the verdict was evaluated
    # against; the checkpoint manifest binds the digest, never a null.
    if re.fullmatch(r"[0-9a-f]{64}", str(result.get("coverage_manifest_sha256") or "")) is None:
        return block("required coverage manifest digest missing or malformed")
    candidate = report.get("proven_nightly_sha")
    nightly_run_id = report.get("proven_nightly_run_id")
    nightly_attempt = report.get("proven_nightly_attempt")
    artifacts = report.get("artifact_sha256")
    verdict = report.get("weekly_verdict")
    if not isinstance(candidate, str) or not SHA.fullmatch(candidate):
        return block("proven Nightly SHA missing")
    if type(nightly_run_id) is not int or nightly_run_id <= 0:
        return block("proven Nightly run identity missing")
    if type(nightly_attempt) is not int or nightly_attempt <= 0:
        return block("proven Nightly attempt missing")
    # The receipt's step map is the proof's own evidence, never a constant: the
    # counted-case Weekly verdict (D4) plus the authenticated scenario/soak/live
    # states is the only input that can authorize a rollback point.
    if (
        not isinstance(verdict, Mapping)
        or set(verdict) != {"steps", "attempts", "counted_attempts"}
        or not isinstance(verdict["steps"], Mapping)
        or set(verdict["steps"]) != {"scenarios", "soak", "live"}
        or not all(isinstance(state, str) for state in verdict["steps"].values())
        or type(verdict["attempts"]) is not int
        or type(verdict["counted_attempts"]) is not int
        or not 1 <= verdict["counted_attempts"] <= verdict["attempts"]
    ):
        return block("Weekly counted-case verdict missing")
    if (
        not isinstance(artifacts, Mapping)
        or set(artifacts) != _JOBS
        or not all(isinstance(value, str) for value in artifacts.values())
    ):
        return block("authenticated artifact digests incomplete")
    # The Weekly lane's claim about which Nightly it verified is authenticated twice:
    # once as the audit artifact's digest-checked content, once by this fresh API read.
    night = nightly_from_actions(gh, run_id=nightly_run_id, sha=candidate, attempt=nightly_attempt)
    if night.state != "PASS" or night.sha != candidate:
        return block(f"proven Nightly is not verifiable ({night.state}: {_flat(night.reason)})")
    # Environment verification (#2098 F5)
    env_digest = report.get("environment_digest")
    env_drift = report.get("environment_drift", False)
    if not isinstance(env_digest, str) or not DIGEST.fullmatch(env_digest) or env_drift:
        return block("BLOCKED (environment)")
    result["environment_digest"] = env_digest

    expected_env_digest: str | None = None
    try:
        from scripts.ci_env_fingerprint import environment_digest

        pinned_bytes: bytes | None = None
        try:
            pinned_resp = gh.call(
                "GET", f"/contents/docs/ops/cadence-environment.json?ref={candidate}"
            )
            if isinstance(pinned_resp, dict) and "content" in pinned_resp:
                import base64

                pinned_bytes = base64.b64decode(pinned_resp["content"])
        except Exception:
            pass
        if pinned_bytes is None:
            local_pinned = Path("docs/ops/cadence-environment.json")
            if local_pinned.is_file():
                pinned_bytes = local_pinned.read_bytes()
        if pinned_bytes:
            expected_env_digest = environment_digest(json.loads(pinned_bytes.decode("utf-8")))
    except Exception:
        pass

    if not isinstance(expected_env_digest, str) or not DIGEST.fullmatch(expected_env_digest):
        return block("BLOCKED (environment)")
    if env_digest != expected_env_digest:
        return block("BLOCKED (environment)")

    manifest = _manifest(
        source_run_id=run_id,
        source_attempt=attempt,
        source_sha=sha,
        candidate=candidate,
        nightly_run_id=nightly_run_id,
        nightly_attempt=nightly_attempt,
        artifacts=artifacts,
        coverage_manifest_sha256=result["coverage_manifest_sha256"],
    )
    proof = weekly(
        {
            "sha": candidate,
            "verified": True,
            "run_id": run_id,
            "attempt": attempt,
            "completed_at": run.get("updated_at"),
            "nightly_run_id": nightly_run_id,
            "verified_nightly_run_id": nightly_run_id,
            "artifact_sha256": artifacts["weekly"],
            "manifest_sha256": manifest,
            "steps": dict(verdict["steps"]),
            "environment_digest": env_digest,
            "environment_drift": env_drift,
        },
        sha=candidate,
        night=night,
        checkpoint_date=checkpoint_date,
        expected_environment_digest=expected_env_digest,
    )
    if proof.state != "PASS" or not isinstance(proof.planned_ref, str):
        return block(proof.reason, state=proof.state)
    try:
        latest = gh.call("GET", f"/actions/runs/{run_id}")
    except _API_ERRORS as exc:
        return block(f"source run unavailable ({type(exc).__name__})")
    if not _good_identity(latest, repo=repo, run_id=run_id, attempt=attempt, sha=sha) or (
        latest.get("conclusion") != "success"
    ):
        return block("source run changed during checkpoint verification")

    writes = _PostCounter(gh)
    checkpoint = create_weekly_checkpoint(
        writes,
        name=proof.planned_ref,
        desired_sha=candidate,
        proof=proof,
        policy_approved=True,
    )
    result["proven_nightly_sha"] = candidate
    result["proven_nightly_attempt"] = nightly_attempt
    result["proof_manifest_sha256"] = manifest
    # A matching ref after a 422/timeout is idempotent PASS, not proof that
    # this observer created it. Only an acknowledged POST can set created.
    result["created"] = writes.acknowledged_posts == 1 and checkpoint.state == "PASS"
    result["checkpoint"] = {
        "state": checkpoint.state,
        "reason": _flat(checkpoint.reason),
        "ref": proof.planned_ref,
    }
    if checkpoint.state != "PASS":
        # F40: a refused tag never carries the proof's full-cadence contract, on this
        # path either -- the writer's refusal bypasses block().
        result["full_cadence_contract"] = "NOT_AUTHORIZED"
    if checkpoint.state == "PASS":
        # #2100: what a durable manifest is built from, fixed at the moment the tag was proven.
        # They come from the digest-authenticated Weekly receipt (version, model), the
        # authenticated scenario receipt (backend) and the artifact API (ZIP digests); a lane that
        # records none of them publishes no manifest, because the build refuses an empty field.
        result["version"] = report.get("weekly_version")
        result["backend"] = report.get("weekly_backend")
        result["model"] = report.get("weekly_model")
        result["judge"] = _JUDGE_UNUSED
        result["artifact_sha256"] = {name: artifacts[name] for name in sorted(artifacts)}
        # The proof's own completion instant, so a rebuild publishes the same manifest.
        result["source_completed_at"] = run.get("updated_at")
    try:
        sec_ev = secondary_evidence
        if sec_ev is None and candidate:
            from scripts import ci_release_evidence

            listed = gh.pages("/actions/artifacts?per_page=100", key="artifacts")
            sec_ev = ci_release_evidence.collect_secondary_receipts(
                frozen_sha=candidate,
                listed=listed,
                fetch=lambda url: _artifact_bytes(gh, url),
                run_metadata=lambda run_id: gh.call("GET", f"/actions/runs/{run_id}"),
            )
        rows_ran, rows_blocked, rows_not_configured, rows_not_proven = _row_accounting(
            gh, candidate, sec_ev
        )
        result["rows_ran"] = rows_ran
        result["rows_blocked"] = rows_blocked
        result["rows_not_configured"] = rows_not_configured
        result["rows_not_proven"] = rows_not_proven
    except Exception:
        pass
    return result


def summary(report: Mapping[str, Any]) -> str:
    """Deterministic Markdown from fixed fields; never tokens, transcripts or ref dumps."""
    checkpoint = report["checkpoint"]
    skipped = checkpoint["state"] == "SKIPPED"
    ref = checkpoint["ref"] or ("none due" if skipped else "BLOCKED")
    proven = "none due" if skipped else "BLOCKED"
    rows_ran = ", ".join(report.get("rows_ran", ["linux"]))
    rows_blocked = ", ".join(report.get("rows_blocked", [])) or "none"
    rows_not_configured = (
        ", ".join(report.get("rows_not_configured", ["macos", "windows"])) or "none"
    )
    rows_not_proven = ", ".join(report.get("rows_not_proven", [])) or "none"
    lines = [
        "## Weekly rollback checkpoint (#1284; create-only)",
        "",
        "A checkpoint is a rollback point, never a release or candidate authorization.",
        "",
        f"- State: {checkpoint['state']}",
        f"- Planned ref: {ref}",
        f"- Proven Nightly SHA: {report['proven_nightly_sha'] or proven}",
        f"- Source run / attempt: {report['source_run_id']} / {report['source_attempt']}",
        f"- Tag created by this run: {'yes' if report['created'] else 'no'}",
        f"- Reason: {_flat(checkpoint['reason'])}",
        "",
        "### Platform rows",
        f"- Rows that ran: {rows_ran}",
        f"- Rows blocked: {rows_blocked}",
        f"- Rows not configured: {rows_not_configured}",
        f"- Rows not proven: {rows_not_proven}",
        "",
        "Biweekly candidate / stable release: NOT_AUTHORIZED.",
        "",
    ]
    return "\n".join(lines)


def main() -> int:
    """Verify one completed Weekly run; create the checkpoint only on a full PASS."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--policy-approved",
        action="store_true",
        help="literal #1283 D11 approval of the weekly-YYYY-MM-DD checkpoint namespace",
    )
    args = parser.parse_args()
    token, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    if not token:
        raise SystemExit("BLOCKED: missing GitHub token")
    result = advance(
        GitHub(repo, token),
        lambda artifact_id: download_artifact(repo, token, artifact_id),
        repo=repo,
        run_id=args.run_id,
        attempt=args.attempt,
        sha=args.sha,
        policy_approved=args.policy_approved,
    )
    write_proof_atomic(args.out, result)
    print(summary(result))
    step_summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary:
        with open(step_summary, "a", encoding="utf-8") as handle:
            handle.write(summary(result))
    # A refused or failed checkpoint makes the observer visibly red; at most one tag
    # exists.  A release-week biweekly run has no Weekly checkpoint due, which is a
    # correct outcome, not a failure (#1283 D11).
    return 0 if result["checkpoint"]["state"] in ("PASS", "SKIPPED") else 1


if __name__ == "__main__":
    raise SystemExit(main())
