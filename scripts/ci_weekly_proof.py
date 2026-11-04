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
SCENARIO_TIERS = ("weekly", "biweekly")
"""The tiers whose scenario receipts this proof authenticates.

A release-week Tuesday runs the same cases under ``biweekly`` (#1283 D11).  The
list stays local instead of importing :mod:`scripts.ci_cadence_week`: the
observer is fetched from the *observed* run's head SHA, which may predate that
module, and a missing import would refuse a run with valid evidence (#1284 F2).
"""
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
        "Publish redacted Weekly receipt and bounded soak checks (no raw model transcripts)",
    ),
    # These are the labels ``cadence-evidence.yml`` really gives the fake-profile steps. A
    # shorter label here made the proof refuse every completed lane, so the names are pinned
    # verbatim and a test compares them with the workflow file (#1909).
    "weekly_fake": (
        "Execute zero-model-call Weekly fake cases",
        "Publish redacted fake observations (never a promotion receipt)",
    ),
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


# Spec §15 D4: the Weekly bar is at least one counted (active, non-probation) case with a
# pass, its rate reported with a warning below two thirds, and a probation-only lane can
# never create a checkpoint. The same rows decide the fake lane, which has no rate bar.
ROW_STATES = frozenset({"OBSERVED_PASS", "FAIL", "BLOCKED", "NOT_COMPARABLE"})
RATE_WARN = 2 / 3


def _case_verdicts(rows: Any, *, repeats: Any, planned: Any) -> list[dict[str, Any]]:
    """Spec §15 D4's per-case verdicts, re-derived from the lane's own attempt rows.

    The runner publishes the same summary; the proof recomputes it rather than trusting it,
    so a duplicated repeat, a case missing a planned repeat, or a rate that quietly counted
    a hard-invariant failure cannot survive the read. A case passes at two of three decided
    repeats, and §13 keeps a counted pass that came with a hard failure out of the count.
    Every planned slot must be present: an empty or truncated row list is incomplete
    evidence, never an empty pass (#1901 F1).
    """
    if type(repeats) is not int or repeats <= 0 or not isinstance(rows, list) or not rows:
        raise ValueError("malformed scenario rows")
    if type(planned) is not int or planned <= 0 or planned != len(rows):
        raise ValueError("planned attempts do not match the rows")
    groups: dict[tuple[str, str], list[Mapping[str, Any]]] = {}
    for row in rows:
        if (
            not isinstance(row, Mapping)
            or not isinstance(row.get("scenario_id"), str)
            or not row["scenario_id"]
            or not isinstance(row.get("case_id"), str)
            or not row["case_id"]
            or type(row.get("counts")) is not bool
            or type(row.get("repeat")) is not int
            or row.get("retry") != 0
            or row.get("state") not in ROW_STATES
            or type(row.get("hard_invariant_failed", False)) is not bool
        ):
            raise ValueError("malformed scenario attempt row")
        groups.setdefault((row["scenario_id"], row["case_id"]), []).append(row)
    verdicts: list[dict[str, Any]] = []
    for (scenario_id, case_id), group in groups.items():
        if sorted(row["repeat"] for row in group) != list(range(1, repeats + 1)):
            raise ValueError("case repeats missing or duplicated")
        counts_set = {row["counts"] for row in group}
        if len(counts_set) != 1 and not any(row["state"] == "NOT_COMPARABLE" for row in group):
            raise ValueError("case counted flag disagrees with itself")
        passes = sum(
            1
            for row in group
            if row["state"] == "OBSERVED_PASS" and not row.get("hard_invariant_failed", False)
        )
        hard_failures = sum(1 for row in group if row.get("hard_invariant_failed", False))
        is_not_comparable = any(row["state"] == "NOT_COMPARABLE" for row in group)
        if hard_failures > 0:
            case_state = "FAIL"
            counts = group[0]["counts"]
        elif is_not_comparable:
            case_state = "NOT_COMPARABLE"
            counts = False
        elif passes * 3 >= repeats * 2:
            case_state = "PASS"
            counts = group[0]["counts"]
        else:
            case_state = "FAIL"
            counts = group[0]["counts"]
        verdicts.append(
            {
                "scenario_id": scenario_id,
                "case_id": case_id,
                "counts": counts,
                "attempts": repeats,
                "passes": passes,
                "hard_failures": hard_failures,
                "state": case_state,
            }
        )
    if len(verdicts) * repeats != len(rows):
        raise ValueError("case rows disagree with the planned attempts")
    return verdicts


def _label(value: Any, limit: int = 120) -> str | None:
    """A printable, bounded label from a receipt field, or ``None`` when it names nothing."""
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())[:limit]
    return text if text and text.isascii() and text.isprintable() else None


def _name_failures(items: list[dict[str, Any]], *, limit: int = 3) -> str:
    """`` (scenario/case passes/attempts, ...)``: the cause, bounded for a receipt reason.

    #1922: a veto that says only "a hard invariant failed" leaves the owner no way to triage
    from the published receipt. The proof already holds the verdicts, so it names them; the
    text stays inside the receipt's printable-ASCII length bound (weekly-proof.yml).
    """
    if not items:
        return ""
    names = [
        (
            f"{item['scenario_id']}/{item['case_id']} {item['passes']}/{item['attempts']}"
            + (" hard" if item["hard_failures"] else "")
        )
        for item in items[:limit]
    ]
    if len(items) > limit:
        names.append(f"+{len(items) - limit} more")
    return " (" + ", ".join(names)[:180] + ")"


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
        "environment_digest": None,
        "environment_drift": False,
        "weekly_backend": None,
        "weekly_version": None,
        "weekly_model": None,
        "pass_rate": None,
        "pass_rate_warning": False,
        "weekly_checkpoint": "NOT_AUTHORIZED",
        "latest_weekly_pass": "NOT_AUTHORIZED",
        "biweekly_candidate": "NOT_AUTHORIZED",
        "stable_release": "NOT_AUTHORIZED",
        "coverage_manifest_sha256": None,
        "required_coverage_verdict": None,
        "recovery_verdict": None,
        "performance_verdict": None,
        "legacy_rollout_state": None,
        "full_cadence_contract": "NOT_AUTHORIZED",
    }

    def block(reason: str, *, state: str = "BLOCKED") -> dict[str, Any]:
        result["state"], result["reason"] = state, reason
        if state != "OBSERVED_PASS":
            # #2100: a non-PASS freezes no checkpoint, so it names no backend, version or model
            # for a manifest -- cleared even when the Weekly artifact was read before the veto.
            result["weekly_backend"] = None
            result["weekly_version"] = None
            result["weekly_model"] = None
            # F28: weekly-proof.yml's fallback accepts a non-PASS receipt only with no
            # counted-case verdict (a verdict belongs to an observed PASS alone); without
            # this the fallback would rewrite a coverage refusal and lose its reason.
            result["weekly_verdict"] = None
            # F35: a refused proof never carries the full-cadence contract.
            result["full_cadence_contract"] = "NOT_AUTHORIZED"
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
            result["_observer_error"] = True
            return block("job listing unavailable")
        # Filled from the authenticated Weekly job/steps and its scenario receipts;
        # the checkpoint writer consumes these instead of inventing success.
        verdict_steps: dict[str, str] = {}
        verdict_attempts = 0
        verdict_counted = 0
        weekly_scenario: Mapping[str, Any] = {}
        # F16/F17: the manifest spans lanes (live rows and fake rows), so the Weekly
        # gate requires a PASS receipt from every scenario lane; a lane receipt with the
        # field absent or null is missing evidence, never a pass.
        fake_coverage_verdict: Any = None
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
                # Exact labels only: a prefix rule once let a renamed step look proven while
                # the real lane used a longer label the proof could never match (#1909).
                matches_steps = [
                    s for s in steps if isinstance(s, Mapping) and s.get("name") == required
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
            result["_observer_error"] = True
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
                if job_name == "weekly_fake":
                    fake_coverage_verdict = scenario.get("required_coverage_verdict")
                repeats = scenario.get("repeats_per_case")
                if (
                    scenario.get("candidate_sha") != nightly_sha
                    # A release-week Tuesday runs the lane as ``biweekly`` (#1284); both
                    # tiers execute the same cases and stay report-only, so either tier
                    # may be proven here (#1283 D11).
                    or scenario.get("tier") not in SCENARIO_TIERS
                    or scenario.get("state") != "BLOCKED"
                    or scenario.get("weekly_checkpoint") != "NOT_AUTHORIZED"
                ):
                    return block(f"{job_name}: receipt disagrees with proven Nightly")
                try:
                    verdicts = _case_verdicts(
                        scenario.get("cases"),
                        repeats=repeats,
                        planned=scenario.get("planned_attempts"),
                    )
                except ValueError:
                    return block(f"{job_name}: complete scenario attempts not proven")
                counted = [item for item in verdicts if item["counts"]]
                counted_passes = [
                    item
                    for item in counted
                    if item["state"] == "PASS" and not item["hard_failures"]
                ]
                rate = len(counted_passes) / len(counted) if counted else None
                warning = rate is not None and rate < RATE_WARN
                if job_name == "weekly" and (
                    scenario.get("backend") not in ("openai-compat", "claude-code", "jiuwenswarm")
                    or repeats != 3
                    or type(scenario.get("observed_calls_used")) is not int
                    or scenario["observed_calls_used"] <= 0
                    or scenario.get("observed_calls_complete") is not True
                ):
                    return block("weekly: real three-repeat paid lane not proven")
                if job_name == "weekly":
                    # The lane publishes this same summary; the proof compares it with its
                    # own reading of the rows, so a rosy rate cannot outrun its samples.
                    reported = (
                        scenario.get("counted_cases"),
                        scenario.get("counted_passes"),
                        scenario.get("pass_rate"),
                        scenario.get("pass_rate_warning"),
                    )
                    derived = (len(counted), len(counted_passes), rate, warning)
                    if any(
                        type(left) is not type(right) or left != right
                        for left, right in zip(reported, derived, strict=True)
                    ):
                        return block("weekly: reported rate disagrees with its own rows")
                # #1283 D4 / §13: a Weekly PASS needs at least one counted (active) case
                # that really passed; a probation-only lane runs but never authorizes a
                # rollback point, and a counted pass carrying a hard failure is no pass.
                # Include probation failures in the refusal's diagnostic even when no
                # active case passed. Their failures never authorize a checkpoint.
                if job_name == "weekly" and not counted_passes:
                    # The bounded three-name list prioritizes counted failures, but
                    # must never conceal a probation hard-invariant failure beyond it.
                    reason = "weekly: no counted (active) case passed" + _name_failures(
                        sorted(
                            (
                                item
                                for item in verdicts
                                if item["state"] != "PASS" or item["hard_failures"]
                            ),
                            # The receipt is bounded to three names: always show
                            # the active case that failed the counted-pass bar before
                            # probation failures, regardless of source row order.
                            key=lambda item: not item["counts"],
                        )
                    )
                    hard_count = sum(bool(item["hard_failures"]) for item in verdicts)
                    if hard_count:
                        reason += f"; {hard_count} hard-invariant failure(s)"
                    return block(reason)
                # §13.1's promotion matrix: a counted PASS plus *any* hard-invariant failure
                # allows no checkpoint, and only the failed case's own promotion PR survives.
                # §8.1 checks the invariants on every case run, so this veto reads all rows,
                # probation ones included -- a hard failure is never voted around (#1284).
                if job_name == "weekly" and any(item["hard_failures"] for item in verdicts):
                    return block(
                        "weekly: a hard invariant failed; no checkpoint"
                        + _name_failures([item for item in verdicts if item["hard_failures"]])
                    )
                if job_name == "weekly":
                    weekly_scenario = scenario
                    result["pass_rate"] = rate
                    result["pass_rate_warning"] = warning
                    # Every case's repeats are validated, so these are the lane's own counts.
                    verdict_attempts = sum(item["attempts"] for item in verdicts)
                    verdict_counted = sum(item["attempts"] for item in counted)
                    result["environment_digest"] = scenario.get("environment_digest")
                    result["environment_drift"] = scenario.get("environment_drift", False)
                    result["coverage_manifest_sha256"] = scenario.get("coverage_manifest_sha256")
                    result["required_coverage_verdict"] = scenario.get("required_coverage_verdict")
                    result["recovery_verdict"] = scenario.get("recovery_verdict")
                    result["performance_verdict"] = scenario.get("performance_verdict")
                    result["legacy_rollout_state"] = scenario.get("legacy_rollout_state")
                    # #2100: what the checkpoint froze, for the manifest the observer publishes.
                    # The backend comes from the authenticated scenario receipt; the version and
                    # the model name travel in the lane's own receipt in the same artifact.
                    result["weekly_backend"] = _label(scenario.get("backend"))
                    result["weekly_version"] = _label(evidence.get("version"), 40)
                    result["weekly_model"] = _label(evidence.get("model"))
                if job_name == "weekly_fake" and (
                    scenario.get("backend") != "fake"
                    or repeats != 1
                    or scenario.get("observed_calls_used") != 0
                    or scenario.get("observed_calls_complete") is not True
                    or not all(
                        item["state"] in ("PASS", "NOT_COMPARABLE") and not item["hard_failures"]
                        for item in verdicts
                    )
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
        env_digest = result.get("environment_digest")
        env_drift = result.get("environment_drift", False)
        if (
            env_drift
            or not env_digest
            or env_digest == "unverified"
            or not isinstance(env_digest, str)
            or re.fullmatch(r"[0-9a-f]{64}", env_digest) is None
        ):
            return block(
                "BLOCKED (environment): environment drift or unverified environment",
                state="BLOCKED",
            )
        result["weekly_verdict"] = {
            "steps": dict(verdict_steps),
            "attempts": verdict_attempts,
            "counted_attempts": verdict_counted,
        }
        evidence_sha = nightly_sha or sha
        recovery_sha = weekly_scenario.get("recovery_sha")
        performance_sha = weekly_scenario.get("performance_sha")
        sha_valid = bool(
            evidence_sha and recovery_sha == evidence_sha and performance_sha == evidence_sha
        )
        # F17: every scenario lane's required-coverage verdict must be exactly PASS. A
        # FAIL or BLOCKED refuses with that state; a missing or null verdict (an older
        # runner, an omitted field) is missing evidence and fails closed as BLOCKED.
        for lane_name, lane_verdict in (
            ("weekly", result.get("required_coverage_verdict")),
            ("weekly_fake", fake_coverage_verdict),
        ):
            if lane_verdict != "PASS":
                return block(
                    f"required coverage not verified ({lane_name}: {lane_verdict or 'missing'})",
                    state=lane_verdict if lane_verdict in ("FAIL", "BLOCKED") else "BLOCKED",
                )
        # F35/F37: the full-cadence contract is computed only after every lane verified,
        # and a PASS must name the reviewed coverage manifest it was evaluated against.
        if not re.fullmatch(r"[0-9a-f]{64}", str(result.get("coverage_manifest_sha256") or "")):
            return block("required coverage manifest digest missing or malformed")
        if (
            sha_valid
            and result["required_coverage_verdict"] == "PASS"
            and fake_coverage_verdict == "PASS"
            and result["recovery_verdict"] == "PASS"
            and result["performance_verdict"] == "PASS"
        ):
            result["full_cadence_contract"] = "PASS"
        else:
            result["full_cadence_contract"] = "NOT_AUTHORIZED"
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
        # A verifier/API/ZIP failure is an observer health failure, not a
        # completed negative verdict from the source Weekly lane (F2).
        result["_observer_error"] = True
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
    observer_error = result.pop("_observer_error", False) is True
    write_proof_atomic(args.out, result)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as output:
            output.write("## Completed Weekly evidence (#1284; no promotion)\n\n")
            output.write(f"Run/attempt: {args.run_id}/{args.attempt} · Main SHA: {args.sha}\n\n")
            output.write(f"Proven Nightly SHA: {result['proven_nightly_sha'] or 'BLOCKED'}\n\n")
            output.write(f"Observed: {result['state']} — {result['reason']}\n\n")
            output.write("Rollback / candidate / stable release: NOT_AUTHORIZED\n")
    # Source FAIL/BLOCKED is a completed observation, but an API, parser or
    # verifier failure must keep the observer red for Workflow Health (#2027).
    # The private marker is stripped before publishing the stable receipt schema.
    return 1 if observer_error else 0


if __name__ == "__main__":
    raise SystemExit(main())
