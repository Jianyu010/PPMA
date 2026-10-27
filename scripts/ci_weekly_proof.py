"""Completed-run GitHub Actions/Artifact proof for #1284; deliberately read-only.

A workflow_run observer operates *after* the source workflow has finished.  A
step in the source run cannot authenticate its own not-yet-uploaded artifacts.
Even OBSERVED_PASS is not release authorization or a Weekly checkpoint.
"""

from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import tempfile
import zipfile
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from scripts.ci_cadence_audit import download_artifact
from scripts.ci_gate import GitHub

SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"sha256:([0-9a-f]{64})\Z")
WORKFLOW = ".github/workflows/cadence-evidence.yml"
JOBS = {
    "audit": (
        "Inspect authenticated Nightly evidence without promotion",
        "Pin a fully authenticated Nightly SHA",
    ),
    "weekly": (
        "Full offline gate (make check)",
        "Execute every applicable Weekly scenario",
        "Full live-model soak (make soak)",
        "Full live system tests (make live)",
        "Publish redacted Weekly receipt (no raw model transcripts)",
    ),
    "weekly_fake": ("Execute zero-model-call", "Publish redacted fake observations"),
}
ARTIFACTS = {
    "audit": ("cadence-evidence", "audit.json"),
    "weekly": ("weekly-execution", "weekly-execution.json"),
    "weekly_fake": ("weekly-fake", "weekly-fake-execution.json"),
}
# The three authenticated Weekly steps that authorize a rollback point (#1283 D4).
# The proof derives them from job receipts; nothing downstream may hardcode success.
WEEKLY_VERDICT_STEPS = {
    "scenarios": "Execute every applicable Weekly scenario",
    "soak": "Full live-model soak (make soak)",
    "live": "Full live system tests (make live)",
}
MAX_ZIP = 32 * 1024 * 1024
MAX_MEMBER = 8 * 1024 * 1024


def _good_identity(run: Any, *, repo: str, run_id: int, attempt: int, sha: str) -> bool:
    """Refuse events from PRs/forks or a superseded attempt."""
    if not isinstance(run, Mapping):
        return False
    head = run.get("head_repository")
    return (
        type(run.get("id")) is int
        and run["id"] == run_id
        and type(run.get("run_attempt")) is int
        and run["run_attempt"] == attempt
        and run.get("name") == "Cadence evidence (report-only)"
        and run.get("path") == WORKFLOW
        and run.get("event") in ("schedule", "workflow_dispatch")
        and run.get("head_branch") == "main"
        and run.get("head_sha") == sha
        and isinstance(head, Mapping)
        and head.get("full_name") == repo
        and run.get("status") == "completed"
    )


def _zip_json(blob: bytes, filename: str) -> Mapping[str, Any]:
    """Accept only bounded, unique, flat file entries; never extract archives."""
    if not blob or len(blob) > MAX_ZIP:
        raise ValueError("invalid artifact archive size")
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        entries = archive.infolist()
        if not entries or len(entries) > 24:
            raise ValueError("invalid artifact member count")
        names: set[str] = set()
        for item in entries:
            name = item.filename
            if (
                name in names
                or "\\" in name
                or name.startswith("/")
                or ":" in name
                or item.is_dir()
                or item.flag_bits & 1
                or any(part in ("", ".", "..") for part in name.split("/"))
                or item.file_size <= 0
                or item.file_size > MAX_MEMBER
            ):
                raise ValueError("unsafe artifact member")
            names.add(name)
        if filename not in names:
            raise ValueError("missing required evidence JSON")
        raw = archive.read(filename)
        if len(raw) > MAX_MEMBER:
            raise ValueError("oversized evidence JSON")
    value = json.loads(raw)
    if not isinstance(value, dict):
        raise ValueError("malformed evidence JSON")
    return value


def inspect(
    gh: Any, download: Callable[[int], bytes], *, repo: str, run_id: int, attempt: int, sha: str
) -> dict[str, Any]:
    """Verify the finished real Weekly jobs and all three authenticated ZIPs.

    The verified outcome remains non-promotable until #1284's Weekly hard
    invariants, full suite, ref CAS, and #1288 release sign-off are integrated.
    """
    result: dict[str, Any] = {
        "schema_version": 1,
        "source_run_id": run_id,
        "source_attempt": attempt,
        "source_sha": sha,
        "proven_nightly_sha": None,
        "proven_nightly_run_id": None,
        "proven_nightly_attempt": None,
        "state": "BLOCKED",
        "reason": "evidence unavailable",
        "job_results": {},
        "artifact_sha256": {},
        "weekly_verdict": None,
        "weekly_checkpoint": "NOT_AUTHORIZED",
        "latest_weekly_pass": "NOT_AUTHORIZED",
        "biweekly_candidate": "NOT_AUTHORIZED",
        "stable_release": "NOT_AUTHORIZED",
    }

    def block(reason: str, *, state: str = "BLOCKED") -> dict[str, Any]:
        result["state"], result["reason"] = state, reason
        return result

    if (
        type(run_id) is not int
        or run_id <= 0
        or type(attempt) is not int
        or attempt <= 0
        or not isinstance(sha, str)
        or not SHA.fullmatch(sha)
        or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo)
    ):
        return block("invalid source identity")
    try:
        run = gh.call("GET", f"/actions/runs/{run_id}")
        if not _good_identity(run, repo=repo, run_id=run_id, attempt=attempt, sha=sha):
            return block("source workflow, SHA or latest attempt mismatch")
        if run.get("conclusion") != "success":
            return block(
                "source Weekly workflow did not complete successfully",
                state="FAIL" if run.get("conclusion") in ("failure", "cancelled") else "BLOCKED",
            )

        jobs = gh.pages(f"/actions/runs/{run_id}/attempts/{attempt}/jobs", key="jobs", limit=3)
        if not isinstance(jobs, list):
            return block("job listing unavailable")
        # Filled from the authenticated Weekly job/steps and its scenario receipts;
        # the checkpoint writer consumes these instead of inventing success.
        verdict_steps: dict[str, str] = {}
        verdict_attempts = 0
        verdict_counted = 0
        for job_name, required_steps in JOBS.items():
            matches = [j for j in jobs if isinstance(j, Mapping) and j.get("name") == job_name]
            if len(matches) != 1:
                return block(f"{job_name}: job missing or ambiguous")
            job = matches[0]
            if (
                job.get("run_id") != run_id
                or job.get("run_attempt") != attempt
                or job.get("status") != "completed"
                or job.get("conclusion") != "success"
            ):
                return block(f"{job_name}: did not execute successfully")
            steps = job.get("steps")
            if not isinstance(steps, list):
                return block(f"{job_name}: missing step receipts")
            step_states: dict[str, str] = {}
            for required in required_steps:
                # The fake executor's step label includes additional detail.
                matches_steps = [
                    s
                    for s in steps
                    if isinstance(s, Mapping)
                    and isinstance(s.get("name"), str)
                    and (
                        s["name"].startswith(required)
                        if required == "Execute zero-model-call"
                        else s["name"] == required
                    )
                ]
                if (
                    len(matches_steps) != 1
                    or matches_steps[0].get("status") != "completed"
                    or matches_steps[0].get("conclusion") != "success"
                ):
                    return block(f"{job_name}: mandatory step not proven: {required}")
                step_states[required] = matches_steps[0]["conclusion"]
            if job_name == "weekly":
                verdict_steps = {
                    key: step_states[name] for key, name in WEEKLY_VERDICT_STEPS.items()
                }
            result["job_results"][job_name] = "success"

        artifacts = gh.pages(f"/actions/runs/{run_id}/artifacts", key="artifacts", limit=3)
        if not isinstance(artifacts, list):
            return block("artifact listing unavailable")
        for job_name, (prefix, filename) in ARTIFACTS.items():
            artifact_name = f"{prefix}-{run_id}-{attempt}"
            matches = [
                a for a in artifacts if isinstance(a, Mapping) and a.get("name") == artifact_name
            ]
            if len(matches) != 1:
                return block(f"{job_name}: artifact missing or ambiguous")
            item = matches[0]
            source = item.get("workflow_run")
            if (
                type(item.get("id")) is not int
                or item["id"] <= 0
                or item.get("expired") is not False
                or not isinstance(source, Mapping)
                or source.get("id") != run_id
                or source.get("head_sha") != sha
                or source.get("head_branch") != "main"
            ):
                return block(f"{job_name}: artifact not from source main SHA")
            digest = item.get("digest")
            match = DIGEST.fullmatch(digest) if isinstance(digest, str) else None
            if match is None:
                return block(f"{job_name}: missing authenticated artifact digest")
            blob = download(item["id"])
            if hashlib.sha256(blob).hexdigest() != match.group(1):
                return block(f"{job_name}: downloaded ZIP SHA-256 differs")
            evidence = _zip_json(blob, filename)
            if job_name == "audit":
                night = evidence.get("latest_proven_nightly")
                if (
                    not isinstance(night, Mapping)
                    or night.get("state") != "PASS"
                    or not isinstance(night.get("sha"), str)
                    or not SHA.fullmatch(night["sha"])
                ):
                    return block("audit: proven Nightly SHA missing or invalid")
                nightly_sha = night["sha"]
                result["proven_nightly_sha"] = nightly_sha
                nightly_id, nightly_attempt = night.get("run_id"), night.get("attempt")
                if (
                    type(nightly_id) is not int
                    or nightly_id <= 0
                    or type(nightly_attempt) is not int
                    or nightly_attempt <= 0
                ):
                    return block("audit: source Nightly attempt missing")
                result["proven_nightly_run_id"] = nightly_id
                result["proven_nightly_attempt"] = nightly_attempt
            else:
                if (
                    evidence.get("candidate_sha") != nightly_sha
                    or evidence.get("nightly_run_id") != nightly_id
                    or evidence.get("nightly_attempt") != nightly_attempt
                    or evidence.get("mode") != "report-only; no promotion"
                    or evidence.get("state") != "BLOCKED"
                    or evidence.get("weekly_checkpoint") != "NOT_AUTHORIZED"
                ):
                    return block(f"{job_name}: receipt disagrees with proven Nightly")

            if job_name != "audit":
                scenario_path = (
                    "weekly-scenarios/scenario-execution.json"
                    if job_name == "weekly"
                    else "weekly-fake/scenario-execution.json"
                )
                scenario = _zip_json(blob, scenario_path)
                observed = scenario.get("cases")
                count = scenario.get("planned_attempts")
                if (
                    scenario.get("candidate_sha") != nightly_sha
                    or scenario.get("tier") != "weekly"
                    or scenario.get("state") != "BLOCKED"
                    or scenario.get("weekly_checkpoint") != "NOT_AUTHORIZED"
                    or type(count) is not int
                    or count <= 0
                    or not isinstance(observed, list)
                    or len(observed) != count
                    or any(
                        not isinstance(row, dict)
                        or row.get("state") != "OBSERVED_PASS"
                        # ``counts`` is the runner's active-vs-probation flag; a
                        # receipt without it cannot support the D4 counted bar.
                        or type(row.get("counts")) is not bool
                        for row in observed
                    )
                ):
                    return block(f"{job_name}: complete scenario attempts not proven")
                counted = sum(1 for row in observed if row["counts"])
                if job_name == "weekly" and (
                    scenario.get("backend") not in ("openai-compat", "claude-code", "jiuwenswarm")
                    or scenario.get("repeats_per_case") != 3
                    or count % 3 != 0
                    or type(scenario.get("observed_calls_used")) is not int
                    or scenario["observed_calls_used"] <= 0
                    or scenario.get("observed_calls_complete") is not True
                ):
                    return block("weekly: real three-repeat paid lane not proven")
                # #1283 D4: a Weekly PASS needs at least one counted (active) case;
                # a probation-only lane runs but may not authorize a rollback point.
                if job_name == "weekly" and counted < 1:
                    return block("weekly: no counted (active) case passed")
                if job_name == "weekly":
                    verdict_attempts, verdict_counted = count, counted
                if job_name == "weekly_fake" and (
                    scenario.get("backend") != "fake"
                    or scenario.get("repeats_per_case") != 1
                    or scenario.get("observed_calls_used") != 0
                    or scenario.get("observed_calls_complete") is not True
                ):
                    return block("weekly_fake: not a complete zero-call observation")
            result["artifact_sha256"][job_name] = match.group(1)

        refreshed = gh.call("GET", f"/actions/runs/{run_id}")
        if (
            not _good_identity(refreshed, repo=repo, run_id=run_id, attempt=attempt, sha=sha)
            or refreshed.get("conclusion") != "success"
        ):
            return block("source reran or changed while collecting evidence")
        if set(verdict_steps) != set(WEEKLY_VERDICT_STEPS) or verdict_counted < 1:
            return block("weekly: counted-case verdict evidence incomplete")
        result["weekly_verdict"] = {
            "steps": dict(verdict_steps),
            "attempts": verdict_attempts,
            "counted_attempts": verdict_counted,
        }
        return block(
            "all source artifacts and required steps verified; "
            "Weekly full-suite release authorization not yet established",
            state="OBSERVED_PASS",
        )
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        RuntimeError,
        zipfile.BadZipFile,
        zipfile.LargeZipFile,
        EOFError,
        OverflowError,
    ) as exc:
        return block(f"authenticated evidence unavailable ({type(exc).__name__})")


def write_proof_atomic(path: Path, proof: Mapping[str, Any]) -> None:
    """Publish complete JSON or keep the former file; never leave partial receipts."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=path.parent,
            prefix=f".{path.name}.",
            delete=False,
        ) as handle:
            temporary = Path(handle.name)
            json.dump(proof, handle, sort_keys=True, indent=2)
            handle.write("\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, path)
        # The file fsync alone does not make the directory rename durable.
        # POSIX directory fsync is supported on the trusted Linux runner.
        if os.name == "posix":
            directory_fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-id", type=int, required=True)
    parser.add_argument("--attempt", type=int, required=True)
    parser.add_argument("--sha", required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    token, repo = os.environ.get("GITHUB_TOKEN", ""), os.environ.get("GITHUB_REPOSITORY", "")
    if not token:
        raise SystemExit("BLOCKED: missing read-only Actions token")
    result = inspect(
        GitHub(repo, token),
        lambda aid: download_artifact(repo, token, aid),
        repo=repo,
        run_id=args.run_id,
        attempt=args.attempt,
        sha=args.sha,
    )
    write_proof_atomic(args.out, result)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as output:
            output.write("## Completed Weekly evidence (#1284; no promotion)\n\n")
            output.write(f"Run/attempt: {args.run_id}/{args.attempt} · Main SHA: {args.sha}\n\n")
            output.write(f"Proven Nightly SHA: {result['proven_nightly_sha'] or 'BLOCKED'}\n\n")
            output.write(f"Observed: {result['state']} — {result['reason']}\n\n")
            output.write("Rollback / candidate / stable release: NOT_AUTHORIZED\n")
    # BLOCKED/FAIL makes the read-only observer visibly red; no ref is ever written.
    return 0 if result["state"] == "OBSERVED_PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
