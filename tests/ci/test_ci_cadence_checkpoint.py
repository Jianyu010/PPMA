"""Offline, no-network tests for the create-only Weekly checkpoint writer (#1284)."""

from __future__ import annotations

import hashlib
import io
import json
import socket
import unittest
import urllib.error
import zipfile
from copy import deepcopy
from email.message import Message
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts.ci_cadence_checkpoint import advance, summary
from scripts.ci_weekly_proof import ARTIFACTS

A = "a" * 40  # the main commit the Cadence evidence run executed
B = "b" * 40  # the proven Nightly SHA the Weekly lane verified
REPO = "Jianyu010/PPMA"
RUN_ID = 72
ATTEMPT = 2
NIGHTLY_RUN_ID = 11
NIGHTLY_ATTEMPT = 3
NAME = "weekly-2026-10-27"
WORKFLOW = Path(__file__).resolve().parents[2] / ".github" / "workflows" / "weekly-checkpoint.yml"

CADENCE_STEPS = {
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


def zipped(members: dict[str, object]) -> bytes:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, value in members.items():
            archive.writestr(path, json.dumps(value, sort_keys=True))
    return raw.getvalue()


def cadence_jobs() -> list[dict[str, Any]]:
    """The three jobs the Weekly proof requires, each with its mandatory steps green."""
    return [
        {
            "name": name,
            "run_id": RUN_ID,
            "run_attempt": ATTEMPT,
            "status": "completed",
            "conclusion": "success",
            "steps": [
                {
                    "name": step + (" Weekly cases" if step == "Execute zero-model-call" else ""),
                    "status": "completed",
                    "conclusion": "success",
                }
                for step in steps
            ],
        }
        for name, steps in CADENCE_STEPS.items()
    ]


def nightly_jobs() -> list[dict[str, Any]]:
    """Nightly's check/soak/live jobs, including the two real proof steps."""
    proof = {
        "check / check": (),
        "soak": ("Soak night (make soak)",),
        "live": ("Live tests (make live)",),
    }
    return [
        {
            "name": name,
            "run_id": NIGHTLY_RUN_ID,
            "run_attempt": NIGHTLY_ATTEMPT,
            "status": "completed",
            "conclusion": "success",
            "steps": [
                {"name": step, "status": "completed", "conclusion": "success"} for step in steps
            ],
        }
        for name, steps in proof.items()
    ]


class FakeGH:
    """One authenticated completed Weekly run, its Nightly, its tags and its writes."""

    def __init__(self) -> None:
        self.run: dict[str, Any] = {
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
            "created_at": "2026-10-27T15:00:00Z",
            "updated_at": "2026-10-27T19:30:00Z",
        }
        self.nightly: dict[str, Any] = {
            "id": NIGHTLY_RUN_ID,
            "run_attempt": NIGHTLY_ATTEMPT,
            "path": ".github/workflows/nightly.yml",
            "event": "schedule",
            "head_branch": "main",
            "head_sha": B,
            "status": "completed",
            "conclusion": "success",
            "updated_at": "2026-10-27T04:00:00Z",
        }
        night = {"state": "PASS", "sha": B, "run_id": NIGHTLY_RUN_ID, "attempt": NIGHTLY_ATTEMPT}
        receipt = {
            "candidate_sha": B,
            "nightly_run_id": NIGHTLY_RUN_ID,
            "nightly_attempt": NIGHTLY_ATTEMPT,
            "mode": "report-only; no promotion",
            "state": "BLOCKED",
            "weekly_checkpoint": "NOT_AUTHORIZED",
        }
        fake = {
            "candidate_sha": B,
            "tier": "weekly",
            "state": "BLOCKED",
            "weekly_checkpoint": "NOT_AUTHORIZED",
            "backend": "fake",
            "repeats_per_case": 1,
            "planned_attempts": 1,
            "cases": [{"state": "OBSERVED_PASS"}],
            "observed_calls_used": 0,
            "observed_calls_complete": True,
        }
        live = {
            **fake,
            "backend": "openai-compat",
            "repeats_per_case": 3,
            "planned_attempts": 3,
            "cases": [{"state": "OBSERVED_PASS"} for _ in range(3)],
            "observed_calls_used": 3,
        }
        payloads: dict[str, dict[str, object]] = {
            "audit": {"audit.json": {"latest_proven_nightly": night}},
            "weekly": {
                "weekly-execution.json": receipt,
                "weekly-scenarios/scenario-execution.json": live,
            },
            "weekly_fake": {
                "weekly-fake-execution.json": receipt,
                "weekly-fake/scenario-execution.json": fake,
            },
        }
        self.archives = {i: zipped(payloads[kind]) for i, kind in enumerate(ARTIFACTS, 1)}
        self.artifacts = [
            {
                "id": i,
                "name": f"{ARTIFACTS[kind][0]}-{RUN_ID}-{ATTEMPT}",
                "digest": "sha256:" + hashlib.sha256(self.archives[i]).hexdigest(),
                "expired": False,
                "workflow_run": {"id": RUN_ID, "head_sha": A, "head_branch": "main"},
            }
            for i, kind in enumerate(ARTIFACTS, 1)
        ]
        self.tags: dict[str, str] = {}
        self.posts: list[dict[str, Any]] = []
        self.reads = 0
        self.flip_after: int | None = None
        self.downloads: list[int] = []
        self.cadence = cadence_jobs()
        self.post_fault: str | None = None

    def _source_run(self) -> dict[str, Any]:
        self.reads += 1
        if self.flip_after is not None and self.reads > self.flip_after:
            return {**deepcopy(self.run), "run_attempt": ATTEMPT + 1}
        return deepcopy(self.run)

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method == "POST":
            assert path == "/git/refs", path
            assert isinstance(body, dict), body
            self.posts.append(deepcopy(body))
            ref, sha = body["ref"], body["sha"]
            name = ref.removeprefix("refs/tags/")
            if name in self.tags:
                raise urllib.error.HTTPError(path, 422, "Reference already exists", Message(), None)
            self.tags[name] = sha
            if self.post_fault == "lost-response":
                raise urllib.error.HTTPError(path, 502, "Bad Gateway", Message(), None)
            if self.post_fault == "no-effect":
                del self.tags[name]
                return {}
            return {}
        assert method == "GET", method
        if path == f"/actions/runs/{RUN_ID}":
            return self._source_run()
        if path == f"/actions/runs/{NIGHTLY_RUN_ID}":
            return deepcopy(self.nightly)
        if path == f"/compare/{B}...main?per_page=1":
            return {"status": "ahead"}
        if path.startswith("/git/ref/tags/"):
            name = path.removeprefix("/git/ref/tags/")
            if name not in self.tags:
                raise urllib.error.HTTPError(path, 404, "Not Found", Message(), None)
            return {
                "ref": f"refs/tags/{name}",
                "object": {"type": "commit", "sha": self.tags[name]},
            }
        raise AssertionError(f"unexpected GET {path}")

    def pages(self, path: str, key: str, limit: int) -> list[dict[str, Any]]:
        if key == "jobs" and path == f"/actions/runs/{RUN_ID}/attempts/{ATTEMPT}/jobs":
            return deepcopy(self.cadence)
        if (
            key == "jobs"
            and path == f"/actions/runs/{NIGHTLY_RUN_ID}/attempts/{NIGHTLY_ATTEMPT}/jobs"
        ):
            return nightly_jobs()
        if key == "artifacts" and path == f"/actions/runs/{RUN_ID}/artifacts":
            return deepcopy(self.artifacts)
        raise AssertionError(f"unexpected pages {path}")

    def download(self, artifact_id: int) -> bytes:
        self.downloads.append(artifact_id)
        return self.archives[artifact_id]


class WeeklyCheckpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gh = FakeGH()

    def assess(self, **overrides: Any) -> dict[str, Any]:
        options: dict[str, Any] = {
            "repo": REPO,
            "run_id": RUN_ID,
            "attempt": ATTEMPT,
            "sha": A,
            "policy_approved": True,
        }
        options.update(overrides)
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            return advance(self.gh, self.gh.download, **options)

    def test_full_pass_creates_exactly_one_immutable_checkpoint(self) -> None:
        result = self.assess()
        assert result["checkpoint"]["state"] == "PASS", result
        assert result["checkpoint"]["ref"] == NAME
        assert result["created"] is True
        assert self.gh.posts == [{"ref": f"refs/tags/{NAME}", "sha": B}]
        assert self.gh.tags == {NAME: B}
        assert self.gh.downloads == [1, 2, 3]
        assert result["proven_nightly_sha"] == B
        assert result["proof_manifest_sha256"] is not None
        assert len(result["proof_manifest_sha256"]) == 64
        assert result["biweekly_candidate"] == "NOT_AUTHORIZED"
        assert result["stable_release"] == "NOT_AUTHORIZED"

    def test_rerun_of_the_same_proof_is_idempotent(self) -> None:
        self.assess()
        again = self.assess()
        assert again["checkpoint"]["state"] == "PASS"
        assert again["created"] is False
        assert self.gh.posts == [{"ref": f"refs/tags/{NAME}", "sha": B}]
        assert self.gh.tags == {NAME: B}

    def test_conflicting_checkpoint_is_reported_not_overwritten(self) -> None:
        self.gh.tags[NAME] = A
        result = self.assess()
        assert result["checkpoint"]["state"] == "BLOCKED"
        assert "another SHA" in result["checkpoint"]["reason"]
        assert self.gh.posts == []
        assert self.gh.tags == {NAME: A}

    def test_lost_create_response_is_resolved_by_a_reread_not_a_retry(self) -> None:
        self.gh.post_fault = "lost-response"
        result = self.assess()
        assert result["checkpoint"]["state"] == "PASS", result
        assert result["created"] is True
        assert len(self.gh.posts) == 1
        assert self.gh.tags == {NAME: B}

    def test_unconfirmed_create_is_blocked_and_never_retried(self) -> None:
        self.gh.post_fault = "no-effect"
        result = self.assess()
        assert result["checkpoint"]["state"] == "BLOCKED"
        assert "unconfirmed" in result["checkpoint"]["reason"]
        assert result["created"] is False
        assert len(self.gh.posts) == 1
        assert self.gh.tags == {}

    def test_red_or_partial_weekly_never_writes(self) -> None:
        for conclusion in ("failure", "cancelled", "skipped"):
            with self.subTest(conclusion=conclusion):
                self.setUp()
                self.gh.run["conclusion"] = conclusion
                assert self.assess()["checkpoint"]["state"] != "PASS"
                assert self.gh.posts == []
                assert self.gh.tags == {}

    def test_skipped_weekly_step_or_tampered_artifact_never_writes(self) -> None:
        self.gh.cadence[1]["steps"][1]["conclusion"] = "skipped"
        assert self.assess()["checkpoint"]["state"] == "BLOCKED"
        assert self.gh.posts == []

        self.setUp()
        self.gh.artifacts[1]["digest"] = "sha256:" + "0" * 64
        assert self.assess()["checkpoint"]["state"] == "BLOCKED"
        assert self.gh.posts == []

        self.setUp()
        self.gh.cadence[2]["conclusion"] = "skipped"
        assert self.assess()["checkpoint"]["state"] == "BLOCKED"
        assert self.gh.posts == []

    def test_nightly_must_still_be_green_for_the_candidate(self) -> None:
        for field, value in (("conclusion", "failure"), ("head_sha", A), ("head_branch", "dev")):
            with self.subTest(field=field):
                self.setUp()
                self.gh.nightly[field] = value
                assert self.assess()["checkpoint"]["state"] != "PASS"
                assert self.gh.posts == []

    def test_superseded_attempt_before_the_write_never_writes(self) -> None:
        # Reads of the source run: advance 1, proof 2, proof refresh 3, advance final 4.
        self.gh.flip_after = 3
        result = self.assess()
        assert result["checkpoint"]["state"] == "BLOCKED"
        assert "changed" in result["checkpoint"]["reason"]
        assert self.gh.posts == []

        self.setUp()
        self.gh.flip_after = 0
        assert self.assess()["checkpoint"]["state"] == "BLOCKED"
        assert self.gh.posts == []

    def test_pr_or_foreign_run_identity_never_writes(self) -> None:
        for field, value in (
            ("event", "pull_request"),
            ("head_branch", "feature"),
            ("name", "Something else"),
            ("path", ".github/workflows/ci.yml"),
            ("head_repository", {"full_name": "fork/PPMA"}),
            ("run_attempt", ATTEMPT + 1),
        ):
            with self.subTest(field=field):
                self.setUp()
                self.gh.run[field] = value
                assert self.assess()["checkpoint"]["state"] == "BLOCKED"
                assert self.gh.posts == []

    def test_invalid_identity_or_missing_approval_calls_nothing(self) -> None:
        def forbidden(*args: Any, **kwargs: Any) -> Any:
            raise AssertionError("no API call without an approved, well-formed source")

        gh = type("NoNetwork", (), {"call": forbidden, "pages": forbidden})()
        for overrides in (
            {"sha": "not-a-sha"},
            {"sha": "A" * 40},
            {"run_id": 0},
            {"attempt": True},
            {"repo": "not-a-repo"},
            {"policy_approved": False},
            {"policy_approved": 1},
        ):
            with self.subTest(**overrides):
                options: dict[str, Any] = {
                    "repo": REPO,
                    "run_id": RUN_ID,
                    "attempt": ATTEMPT,
                    "sha": A,
                    "policy_approved": True,
                }
                options.update(overrides)
                result = advance(gh, forbidden, **options)
                assert result["checkpoint"]["state"] == "BLOCKED"
                assert result["created"] is False

    def test_source_without_a_utc_creation_day_is_blocked(self) -> None:
        for value in (None, "2026-10-27T23:00:00+08:00", "yesterday", "2026-10-27"):
            with self.subTest(created_at=value):
                self.setUp()
                self.gh.run["created_at"] = value
                assert self.assess()["checkpoint"]["state"] == "BLOCKED"
                assert self.gh.posts == []

    def test_summary_is_bounded_redacted_and_never_authorizes_release(self) -> None:
        result = self.assess()
        text = summary(result)
        assert "NOT_AUTHORIZED" in text
        assert "Bearer" not in text
        assert NAME in text
        assert all(len(line) < 300 for line in text.splitlines())
        blocked = summary(
            {
                **result,
                "checkpoint": {"state": "BLOCKED", "reason": "x" * 1000, "ref": None},
            }
        )
        assert all(len(line) < 300 for line in blocked.splitlines())
        assert "## injected" not in blocked
        assert "## injected" not in text

    def test_workflow_is_the_only_write_path_and_never_runs_candidate_code(self) -> None:
        text = WORKFLOW.read_text(encoding="utf-8")
        assert "workflow_run:" in text
        assert "pull_request:" not in text
        assert "actions/checkout" not in text
        assert 'cd "$RUNNER_TEMP/weekly-checkpoint"' in text
        assert 'PYTHONPATH="$RUNNER_TEMP/weekly-checkpoint" PYTHONSAFEPATH=1' in text
        assert "--policy-approved" in text
        assert '-H "Authorization: Bearer $GH_TOKEN"' not in text
        assert "contents: write" in text
        # The write permission belongs to the one job that creates the ref.
        assert text.index("jobs:") < text.index("contents: write")
        assert "permissions:\n  actions: read\n  contents: read\n" in text
        for guard in ("conclusion == 'success'", "head_branch == 'main'"):
            assert guard in text


if __name__ == "__main__":
    unittest.main()
