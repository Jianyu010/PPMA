"""Offline failure-path tests for a completed, authenticated Weekly (#1284)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import socket
import subprocess
import sys
import tempfile
import textwrap
import unittest
import zipfile
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_weekly_proof import ARTIFACTS, JOBS, _zip_json, inspect, write_proof_atomic

A = "a" * 40
B = "b" * 40
REPO = "Jianyu010/PPMA"
RUN_ID = 72
ATTEMPT = 2


def zipped(members: dict[str, object]) -> bytes:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, value in members.items():
            archive.writestr(path, json.dumps(value, sort_keys=True))
    return raw.getvalue()


def fake_data() -> tuple[
    dict[str, Any], list[dict[str, Any]], list[dict[str, Any]], dict[int, bytes]
]:
    run = {
        "id": RUN_ID,
        "run_attempt": ATTEMPT,
        "name": "Cadence evidence (report-only)",
        "path": ".github/workflows/cadence-evidence.yml",
        "event": "schedule",
        "head_branch": "main",
        "head_sha": A,
        "head_repository": {"full_name": REPO},
        "status": "completed",
        "conclusion": "success",
    }
    jobs = []
    for name, steps in JOBS.items():
        steps_data = [
            {
                "name": step + (" Weekly cases" if step == "Execute zero-model-call" else ""),
                "status": "completed",
                "conclusion": "success",
            }
            for step in steps
        ]
        jobs.append(
            {
                "name": name,
                "run_id": RUN_ID,
                "run_attempt": ATTEMPT,
                "status": "completed",
                "conclusion": "success",
                "steps": steps_data,
            }
        )

    night = {"state": "PASS", "sha": B, "run_id": 11, "attempt": 3}
    receipt = {
        "candidate_sha": B,
        "nightly_run_id": 11,
        "nightly_attempt": 3,
        "mode": "report-only; no promotion",
        "state": "BLOCKED",
        "weekly_checkpoint": "NOT_AUTHORIZED",
    }
    scenario = {
        "candidate_sha": B,
        "tier": "weekly",
        "state": "BLOCKED",
        "weekly_checkpoint": "NOT_AUTHORIZED",
        "backend": "fake",
        "repeats_per_case": 1,
        "planned_attempts": 1,
        "cases": [{"state": "OBSERVED_PASS", "counts": True}],
        "observed_calls_used": 0,
        "observed_calls_complete": True,
    }
    live_scenario = {
        **scenario,
        "backend": "openai-compat",
        "repeats_per_case": 3,
        "planned_attempts": 3,
        "cases": [{"state": "OBSERVED_PASS", "counts": True} for _ in range(3)],
        "observed_calls_used": 3,
    }
    payloads: dict[str, dict[str, object]] = {
        "audit": {"audit.json": {"latest_proven_nightly": night}},
        "weekly": {
            "weekly-execution.json": receipt,
            "weekly-scenarios/scenario-execution.json": live_scenario,
        },
        "weekly_fake": {
            "weekly-fake-execution.json": receipt,
            "weekly-fake/scenario-execution.json": scenario,
        },
    }
    archives = {i: zipped(payloads[name]) for i, name in enumerate(ARTIFACTS, 1)}
    artifacts = []
    for i, name in enumerate(ARTIFACTS, 1):
        archive = archives[i]
        artifacts.append(
            {
                "id": i,
                "name": f"{ARTIFACTS[name][0]}-{RUN_ID}-{ATTEMPT}",
                "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
                "expired": False,
                "workflow_run": {"id": RUN_ID, "head_sha": A, "head_branch": "main"},
            }
        )
    return run, jobs, artifacts, archives


class MockGH:
    def __init__(self) -> None:
        self.run, self.jobs, self.artifacts, self.archives = fake_data()
        self.calls = 0
        self.recheck: dict[str, Any] | None = None

    def call(self, method: str, path: str) -> dict[str, Any]:
        assert method == "GET", "write attempted by read-only evidence collector"
        assert path == f"/actions/runs/{RUN_ID}"
        self.calls += 1
        return deepcopy(self.recheck if self.calls == 2 and self.recheck is not None else self.run)

    def pages(self, path: str, *, key: str, limit: int) -> list[dict[str, Any]]:
        assert limit <= 3
        if key == "jobs":
            assert path == f"/actions/runs/{RUN_ID}/attempts/{ATTEMPT}/jobs"
            return deepcopy(self.jobs)
        assert key == "artifacts"
        assert path == f"/actions/runs/{RUN_ID}/artifacts"
        return deepcopy(self.artifacts)

    def download(self, artifact_id: int) -> bytes:
        return self.archives[artifact_id]


class WeeklyProofTests(unittest.TestCase):
    def assess(self, gh: MockGH) -> dict[str, Any]:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            return inspect(gh, gh.download, repo=REPO, run_id=RUN_ID, attempt=ATTEMPT, sha=A)

    def test_complete_evidence_is_observed_but_never_authorizes_tag(self) -> None:
        gh = MockGH()
        report = self.assess(gh)
        assert report["state"] == "OBSERVED_PASS", report
        assert report["source_sha"] == A
        assert report["proven_nightly_sha"] == B
        assert set(report["artifact_sha256"]) == set(ARTIFACTS)
        # The verdict is derived from the authenticated job steps and case rows.
        assert report["weekly_verdict"] == {
            "steps": {"scenarios": "success", "soak": "success", "live": "success"},
            "attempts": 3,
            "counted_attempts": 3,
        }
        assert gh.calls == 2
        assert all(
            report[field] == "NOT_AUTHORIZED"
            for field in (
                "weekly_checkpoint",
                "latest_weekly_pass",
                "biweekly_candidate",
                "stable_release",
            )
        )

    def test_red_weekly_or_skipped_fake_cannot_count_as_complete(self) -> None:
        for state in ("failure", "cancelled", "skipped"):
            gh = MockGH()
            gh.run["conclusion"] = state
            assert self.assess(gh)["state"] != "OBSERVED_PASS"
        gh = MockGH()
        gh.jobs[2]["conclusion"] = "skipped"
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_missing_step_and_partial_scenario_never_pass(self) -> None:
        gh = MockGH()
        gh.jobs[1]["steps"][1]["conclusion"] = "skipped"
        assert self.assess(gh)["state"] == "BLOCKED"
        gh = MockGH()
        # Simulates uploaded full-weekly receipt without a single real case attempt.
        with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        payload["weekly-scenarios/scenario-execution.json"]["cases"] = []
        gh.archives[2] = zipped(payload)
        gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_probation_only_or_unlabelled_case_rows_never_count(self) -> None:
        """D4/F1: a lane of probation cases runs but cannot authorize a checkpoint."""

        def probation(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [dict(row, counts=False) for row in rows]

        def unlabelled(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
            return [{key: value for key, value in row.items() if key != "counts"} for row in rows]

        for mutation in (probation, unlabelled):
            gh = MockGH()
            with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
                payload = {name: json.loads(source.read(name)) for name in source.namelist()}
            live = payload["weekly-scenarios/scenario-execution.json"]
            live["cases"] = mutation(live["cases"])
            gh.archives[2] = zipped(payload)
            gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
            with self.subTest(mutation=mutation.__name__):
                assert self.assess(gh)["state"] == "BLOCKED"

    def test_candidate_must_match_the_authenticated_nightly_not_workflow_main(self) -> None:
        gh = MockGH()
        assert self.assess(gh)["state"] == "OBSERVED_PASS"
        with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        payload["weekly-execution.json"]["candidate_sha"] = A
        gh.archives[2] = zipped(payload)
        gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_wrong_sha_source_or_run_identity_blocked(self) -> None:
        gh = MockGH()
        gh.run["head_sha"] = B
        assert self.assess(gh)["state"] == "BLOCKED"
        gh = MockGH()
        gh.run["head_repository"]["full_name"] = "fork/PPMA"
        assert self.assess(gh)["state"] == "BLOCKED"
        gh = MockGH()
        gh.jobs[0]["run_attempt"] = 1
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_new_attempt_between_reads_is_blocked(self) -> None:
        gh = MockGH()
        gh.recheck = dict(gh.run, run_attempt=ATTEMPT + 1)
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_missing_expired_duplicate_or_tampered_zip_blocked(self) -> None:
        for case in ("missing", "expired", "duplicate", "tampered", "digest_missing"):
            gh = MockGH()
            if case == "missing":
                gh.artifacts.pop()
            elif case == "expired":
                gh.artifacts[1]["expired"] = True
            elif case == "duplicate":
                gh.artifacts.append(deepcopy(gh.artifacts[1]))
            elif case == "tampered":
                gh.archives[2] = b"fake-zipped-bytes"
            else:
                gh.artifacts[1]["digest"] = None
            with self.subTest(case=case):
                assert self.assess(gh)["state"] == "BLOCKED"

    def test_untrusted_claim_to_promote_does_not_count_as_receipt(self) -> None:
        gh = MockGH()
        with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        payload["weekly-execution.json"]["weekly_checkpoint"] = "weekly-2026-10-27"
        gh.archives[2] = zipped(payload)
        gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_fake_only_weekly_receipt_cannot_masquerade_as_real_lane(self) -> None:
        for forged_backend, forged_calls in (
            ("fake", 3),
            (None, 3),
            ("openai-compat", 0),
        ):
            gh = MockGH()
            with zipfile.ZipFile(io.BytesIO(gh.archives[2])) as source:
                payload = {name: json.loads(source.read(name)) for name in source.namelist()}
            scenario = payload["weekly-scenarios/scenario-execution.json"]
            scenario["backend"] = forged_backend
            scenario["observed_calls_used"] = forged_calls
            gh.archives[2] = zipped(payload)
            gh.artifacts[1]["digest"] = "sha256:" + hashlib.sha256(gh.archives[2]).hexdigest()
            with self.subTest(backend=forged_backend, calls=forged_calls):
                assert self.assess(gh)["state"] == "BLOCKED"

    def test_fake_paid_call_cannot_pass(self) -> None:
        gh = MockGH()
        with zipfile.ZipFile(io.BytesIO(gh.archives[3])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        payload["weekly-fake/scenario-execution.json"]["observed_calls_used"] = 1
        gh.archives[3] = zipped(payload)
        gh.artifacts[2]["digest"] = "sha256:" + hashlib.sha256(gh.archives[3]).hexdigest()
        assert self.assess(gh)["state"] == "BLOCKED"

    def test_zip_traversal_and_duplicate_are_rejected(self) -> None:
        for unsafe in ("../secrets.json", "/absolute", "C:evil", "a\\\\b", "./x"):
            with (
                self.subTest(unsafe=unsafe),
                pytest.raises(ValueError, match="unsafe artifact member"),
            ):
                _zip_json(
                    zipped({"audit.json": {"ok": True}, unsafe: {"secret": False}}),
                    "audit.json",
                )

    def test_bad_run_attempt_and_input_sha_block(self) -> None:
        gh = MockGH()
        for kwargs in ({"attempt": True}, {"run_id": 0}, {"sha": B}):
            with self.subTest(kwargs=kwargs):
                options: dict[str, Any] = {
                    "repo": REPO,
                    "run_id": RUN_ID,
                    "attempt": ATTEMPT,
                    "sha": A,
                }
                options.update(kwargs)
                report = inspect(gh, gh.download, **options)
                assert report["state"] == "BLOCKED"


class WeeklyReceiptTests(unittest.TestCase):
    """The observer must upload a well-typed BLOCKED result on failure."""

    def test_atomic_publication_never_leaves_a_truncated_proof(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "result" / "proof.json"
            write_proof_atomic(target, {"state": "BLOCKED"})
            assert json.loads(target.read_text(encoding="utf-8")) == {"state": "BLOCKED"}
            with (
                patch("scripts.ci_weekly_proof.os.replace", side_effect=OSError("no rename")),
                pytest.raises(OSError, match="no rename"),
            ):
                write_proof_atomic(target, {"state": "OBSERVED_PASS"})
            assert json.loads(target.read_text(encoding="utf-8")) == {"state": "BLOCKED"}
            assert list(target.parent.iterdir()) == [target]

    @staticmethod
    def fallback(initial: str | None, *, outcome: str) -> dict[str, Any]:
        workflow = (
            Path(__file__).resolve().parents[2] / ".github" / "workflows" / "weekly-proof.yml"
        ).read_text(encoding="utf-8")
        assert "id: verify" in workflow
        assert "VERIFY_OUTCOME: ${{ steps.verify.outcome }}" in workflow
        code = workflow.split("python3 -I - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
        code = textwrap.dedent(code)
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "weekly-proof-result" / "proof.json"
            dest.parent.mkdir(parents=True)
            if initial is not None:
                dest.write_text(initial, encoding="utf-8")
            env = {
                **os.environ,
                "RUNNER_TEMP": tmp,
                "SOURCE_RUN_ID": str(RUN_ID),
                "SOURCE_ATTEMPT": str(ATTEMPT),
                "SOURCE_SHA": A,
                "VERIFY_OUTCOME": outcome,
            }
            subprocess.run([sys.executable, "-I", "-c", code], check=True, env=env)
            result = json.loads(dest.read_text(encoding="utf-8"))
            assert isinstance(result, dict)
            assert not list(dest.parent.glob(".proof.json.*"))
            return result

    def test_missing_truncated_wrong_types_and_partial_schema_block(self) -> None:
        gh = MockGH()
        verified = inspect(gh, gh.download, repo=REPO, run_id=RUN_ID, attempt=ATTEMPT, sha=A)
        cases = (
            None,
            '{"schema_version": 1, "source_run_id":',
            json.dumps({**verified, "source_run_id": str(RUN_ID)}),
            json.dumps({**verified, "artifact_sha256": {}}),
            json.dumps({"schema_version": 1, "state": "OBSERVED_PASS"}),
        )
        for value in cases:
            with self.subTest(value=value):
                result = self.fallback(value, outcome="success")
                assert result["state"] == "BLOCKED"
                assert type(result["source_run_id"]) is int
                assert result["source_run_id"] == RUN_ID
                assert type(result["source_attempt"]) is int
                assert result["source_attempt"] == ATTEMPT
                assert result["proven_nightly_sha"] is None
                assert result["job_results"] == {}
                assert result["artifact_sha256"] == {}
                assert set(result) == set(verified)

    def test_untrusted_hashes_fields_and_private_reasons_are_blocked(self) -> None:
        """An apparently successful verifier must not publish malformed/private receipts."""
        gh = MockGH()
        verified = inspect(gh, gh.download, repo=REPO, run_id=RUN_ID, attempt=ATTEMPT, sha=A)
        assert verified["state"] == "OBSERVED_PASS"
        cases = (
            {**verified, "proven_nightly_sha": "x" * 40},
            {
                **verified,
                "artifact_sha256": {**verified["artifact_sha256"], "audit": "g" * 64},
            },
            {**verified, "job_results": {**verified["job_results"], "untrusted": "success"}},
            {**verified, "reason": "sensitive\\ncontent"},
            {**verified, "reason": "x" * 257},
            {**verified, "state": "BLOCKED", "job_results": {"untrusted": "success"}},
            {**verified, "state": "FAIL", "artifact_sha256": {"weekly": "z" * 64}},
        )
        for candidate in cases:
            with self.subTest(candidate=candidate):
                result = self.fallback(json.dumps(candidate), outcome="success")
                assert result["state"] == "BLOCKED"
                assert result["reason"] == "verifier incomplete or invalid; no trusted evidence"
                assert result["proven_nightly_sha"] is None
                assert result["job_results"] == {}
                assert result["artifact_sha256"] == {}

    def test_valid_observation_retained_only_after_successful_verifier(self) -> None:
        gh = MockGH()
        verified = inspect(gh, gh.download, repo=REPO, run_id=RUN_ID, attempt=ATTEMPT, sha=A)
        assert verified["state"] == "OBSERVED_PASS"
        initial = json.dumps(verified)
        assert self.fallback(initial, outcome="success") == verified
        blocked = self.fallback(initial, outcome="failure")
        assert blocked["state"] == "BLOCKED"
        assert blocked["artifact_sha256"] == {}

    def test_failed_verifier_preserves_valid_blocked_and_fail_reasons(self) -> None:
        """A deliberate negative verdict is evidence, not a verifier crash (F1)."""
        gh = MockGH()
        verified = inspect(gh, gh.download, repo=REPO, run_id=RUN_ID, attempt=ATTEMPT, sha=A)
        for state in ("BLOCKED", "FAIL"):
            with self.subTest(state=state):
                report = {
                    **verified,
                    "state": state,
                    "reason": "weekly real lane not proven",
                    "proven_nightly_sha": None,
                    "job_results": {},
                    "artifact_sha256": {},
                    "weekly_verdict": None,
                }
                assert self.fallback(json.dumps(report), outcome="failure") == report

    def test_invalid_receipt_removed_if_fallback_publication_fails(self) -> None:
        """An ENOSPC/rename failure cannot upload an invalid old proof (F2)."""
        workflow = (
            Path(__file__).resolve().parents[2] / ".github" / "workflows" / "weekly-proof.yml"
        ).read_text(encoding="utf-8")
        assert "id: fallback" in workflow
        assert "steps.fallback.outcome == 'success'" in workflow
        code = textwrap.dedent(
            workflow.split("python3 -I - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
        )
        assert "os.replace(temporary, target)" in code
        code = code.replace(
            "os.replace(temporary, target)", 'raise OSError("simulated rename failure")'
        )
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "weekly-proof-result" / "proof.json"
            dest.parent.mkdir(parents=True)
            dest.write_text('{"invalid": true}', encoding="utf-8")
            env = {
                **os.environ,
                "RUNNER_TEMP": tmp,
                "SOURCE_RUN_ID": str(RUN_ID),
                "SOURCE_ATTEMPT": str(ATTEMPT),
                "SOURCE_SHA": A,
                "VERIFY_OUTCOME": "failure",
            }
            completed = subprocess.run(
                [sys.executable, "-I", "-c", code], check=False, env=env, capture_output=True
            )
            assert completed.returncode != 0
            assert not dest.exists()
            assert not list(dest.parent.glob(".proof.json.*"))

    def test_atomic_publication_fsyncs_parent_directory(self) -> None:
        """After rename, the POSIX directory entry must also be fsynced (F3)."""
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "proof.json"
            with patch("scripts.ci_weekly_proof.os.fsync", wraps=os.fsync) as fsync:
                write_proof_atomic(target, {"state": "BLOCKED"})
            assert fsync.call_count == (2 if os.name == "posix" else 1)
            assert json.loads(target.read_text(encoding="utf-8")) == {"state": "BLOCKED"}


if __name__ == "__main__":
    unittest.main()
