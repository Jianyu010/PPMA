"""Offline, no-network tests for the create-only Weekly checkpoint writer (#1284)."""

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
import urllib.error
import zipfile
from collections.abc import Callable
from copy import deepcopy
from email.message import Message
from pathlib import Path
from typing import Any
from unittest.mock import patch

from scripts.ci_cadence_checkpoint import _manifest, advance, summary
from scripts.ci_cadence_week import NO_WEEKLY_CHECKPOINT
from scripts.ci_env_fingerprint import environment_digest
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
CADENCE_ENV_PATH = Path(__file__).resolve().parents[2] / "docs" / "ops" / "cadence-environment.json"
EXPECTED_ENV_DIGEST = environment_digest(json.loads(CADENCE_ENV_PATH.read_text(encoding="utf-8")))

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
        "Publish redacted Weekly receipt and bounded soak checks (no raw model transcripts)",
    ),
    "weekly_fake": (
        "Execute zero-model-call Weekly fake cases",
        "Publish redacted fake observations (never a promotion receipt)",
    ),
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
                {"name": step, "status": "completed", "conclusion": "success"} for step in steps
            ],
        }
        for name, steps in CADENCE_STEPS.items()
    ]


def nightly_jobs() -> list[dict[str, Any]]:
    """Nightly's check/soak/live jobs, including the two real proof steps."""
    proof = {
        "check / check": (),
        "soak": ("Soak night (make soak)",),
        "Live model (synthetic inputs, real engine)": ("Live tests (make live)",),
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
            # #2100: what the checkpoint manifest pins, recorded by the lane's own receipt.
            "version": "0.0.42",
            "model": "openai/gpt-5.1",
        }
        fake = {
            "candidate_sha": B,
            "tier": "weekly",
            "state": "BLOCKED",
            "weekly_checkpoint": "NOT_AUTHORIZED",
            "backend": "fake",
            "repeats_per_case": 1,
            "planned_attempts": 1,
            "cases": [
                {
                    "scenario_id": "core-confidence",
                    "case_id": "clear-command",
                    "repeat": 1,
                    "retry": 0,
                    "counts": True,
                    "state": "OBSERVED_PASS",
                }
            ],
            "observed_calls_used": 0,
            "observed_calls_complete": True,
            "required_coverage_verdict": "PASS",
            "coverage_manifest_sha256": "d" * 64,
        }
        live = {
            **fake,
            "backend": "openai-compat",
            "repeats_per_case": 3,
            "planned_attempts": 3,
            "environment_digest": EXPECTED_ENV_DIGEST,
            "environment_drift": False,
            "cases": [
                {
                    "scenario_id": "missions-delegation",
                    "case_id": "real-engine-request-to-review",
                    "repeat": repeat,
                    "retry": 0,
                    "counts": True,
                    "state": "OBSERVED_PASS",
                }
                for repeat in (1, 2, 3)
            ],
            "counted_cases": 1,
            "counted_passes": 1,
            "pass_rate": 1.0,
            "pass_rate_warning": False,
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
            if self.post_fault == "raced-duplicate":
                # Another observer creates the same tag between our GET and POST.
                self.tags[name] = sha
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
        if path.startswith("/contents/docs/ops/cadence-rotation.json"):
            raise urllib.error.HTTPError(path, 404, "Not Found", Message(), None)
        if path.startswith("/contents/docs/ops/cadence-environment.json"):
            import base64

            raw = CADENCE_ENV_PATH.read_bytes()
            return {"content": base64.b64encode(raw).decode("ascii")}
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

    def replace(self, kind: str, mutate: Callable[[dict[str, Any]], None]) -> None:
        """Re-zip one artifact after an in-place edit, keeping its digest consistent."""
        index = list(ARTIFACTS).index(kind) + 1
        with zipfile.ZipFile(io.BytesIO(self.archives[index])) as source:
            payload = {name: json.loads(source.read(name)) for name in source.namelist()}
        mutate(payload)
        self.archives[index] = zipped(payload)
        digest = hashlib.sha256(self.archives[index]).hexdigest()
        self.artifacts[index - 1]["digest"] = f"sha256:{digest}"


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
        # #2100: the receipt records what a durable manifest pins and attests.
        assert result["version"] == "0.0.42"
        assert result["backend"] == "openai-compat"
        assert result["model"] == "openai/gpt-5.1"
        assert result["judge"] == "none"
        artifact_digests: dict[str, str] = {}
        for kind, item in zip(ARTIFACTS, self.gh.artifacts, strict=True):
            digest = item["digest"]
            assert isinstance(digest, str)
            artifact_digests[kind] = digest.removeprefix("sha256:")
        assert result["artifact_sha256"] == artifact_digests
        assert result["source_completed_at"] == "2026-10-27T19:30:00Z"
        assert result["biweekly_candidate"] == "NOT_AUTHORIZED"
        assert result["stable_release"] == "NOT_AUTHORIZED"

    def test_late_scheduled_start_keeps_the_scheduled_tuesday_tag(self) -> None:
        # Tuesday's 15:00 UTC cron can start after midnight UTC. The same
        # scheduled lane must not create a different Wednesday checkpoint.
        self.gh.run["created_at"] = "2026-10-28T00:30:00Z"
        self.gh.run["updated_at"] = "2026-10-28T04:30:00Z"
        result = self.assess()
        assert result["checkpoint"]["state"] == "PASS", result
        assert result["checkpoint"]["ref"] == NAME
        assert self.gh.tags == {NAME: B}
        assert self.gh.posts == [{"ref": f"refs/tags/{NAME}", "sha": B}]

    def test_unanchored_scheduled_run_never_creates_an_undated_weekly_tag(self) -> None:
        # A 37-hour delay exceeds the classifier's explicit 36-hour window.
        # Do not silently relabel the source as Thursday's Weekly.
        self.gh.run["created_at"] = "2026-10-29T04:00:00Z"
        self.gh.run["updated_at"] = "2026-10-29T05:00:00Z"
        result = self.assess()
        assert result["checkpoint"]["state"] == "BLOCKED", result
        assert "Tuesday window" in result["checkpoint"]["reason"]
        assert self.gh.posts == []
        assert self.gh.tags == {}
        assert self.gh.downloads == []

    def test_release_week_outside_anchor_is_blocked_not_unverified_skip(self) -> None:
        # #1284 review F1: the release-week skip is proven only while the
        # scheduled Tuesday can be authenticated. At exactly 36h it is known;
        # after that, claiming SKIPPED would conceal an unknown run identity.
        self.gh.run["created_at"] = "2026-11-05T03:00:00Z"
        self.gh.run["updated_at"] = "2026-11-05T04:00:00Z"
        within = self.assess()
        assert within["checkpoint"]["state"] == "SKIPPED", within
        assert self.gh.posts == []
        assert self.gh.downloads == []

        self.setUp()
        self.gh.run["created_at"] = "2026-11-05T04:00:01Z"
        self.gh.run["updated_at"] = "2026-11-05T05:00:00Z"
        beyond = self.assess()
        assert beyond["checkpoint"]["state"] == "BLOCKED", beyond
        assert "Tuesday window" in beyond["checkpoint"]["reason"]
        assert self.gh.posts == []
        assert self.gh.tags == {}
        assert self.gh.downloads == []

    def test_manual_dispatch_keeps_its_existing_utc_day_tag(self) -> None:
        self.gh.run["event"] = "workflow_dispatch"
        self.gh.run["created_at"] = "2026-10-28T00:30:00Z"
        self.gh.run["updated_at"] = "2026-10-28T04:30:00Z"
        result = self.assess()
        assert result["checkpoint"]["state"] == "PASS", result
        assert result["checkpoint"]["ref"] == "weekly-2026-10-28"
        assert self.gh.tags == {"weekly-2026-10-28": B}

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

    def test_a_refused_tag_never_carries_the_full_cadence_contract(self) -> None:
        """F40 (writer path): a competing ref refuses the tag; the contract resets too."""

        def complete_live(payload: dict[str, Any]) -> None:
            payload["weekly-scenarios/scenario-execution.json"].update(
                {
                    "recovery_verdict": "PASS",
                    "performance_verdict": "PASS",
                    "recovery_sha": B,
                    "performance_sha": B,
                }
            )

        self.gh.replace("weekly", complete_live)
        self.gh.tags[NAME] = A
        result = self.assess()
        assert result["checkpoint"]["state"] == "BLOCKED"
        assert "another SHA" in result["checkpoint"]["reason"]
        assert result["full_cadence_contract"] == "NOT_AUTHORIZED"
        assert self.gh.posts == []

    def test_lost_create_response_is_resolved_by_a_reread_not_a_retry(self) -> None:
        self.gh.post_fault = "lost-response"
        result = self.assess()
        assert result["checkpoint"]["state"] == "PASS", result
        # The ref exists, but the lost HTTP response cannot prove who created it.
        assert result["created"] is False
        assert len(self.gh.posts) == 1
        assert self.gh.tags == {NAME: B}

    def test_competing_observer_creates_same_ref_after_get(self) -> None:
        self.gh.post_fault = "raced-duplicate"
        result = self.assess()
        assert result["checkpoint"]["state"] == "PASS", result
        assert result["created"] is False
        assert len(self.gh.posts) == 1
        assert self.gh.tags == {NAME: B}
        assert "Tag created by this run: no" in summary(result)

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

    def test_only_a_pass_records_manifest_inputs(self) -> None:
        """#2100: no durable manifest is ever built from an unproven or partial decision."""
        empty: dict[str, object] = {
            "version": None,
            "backend": None,
            "model": None,
            "judge": None,
            "artifact_sha256": {},
            "source_completed_at": None,
        }
        self.gh.cadence[1]["steps"][1]["conclusion"] = "skipped"
        blocked = self.assess()
        assert blocked["checkpoint"]["state"] == "BLOCKED"
        assert {key: blocked[key] for key in empty} == empty
        self.setUp()
        assert {key: self.assess()[key] for key in empty} != empty

    def test_a_lane_that_records_no_version_still_tags_but_publishes_no_manifest(self) -> None:
        """The tag is the rollback point; the manifest is refused, not invented."""

        def strip(payload: dict[str, Any]) -> None:
            for value in payload.values():
                if isinstance(value, dict):
                    value.pop("version", None)
                    value.pop("model", None)

        self.gh.replace("weekly", strip)
        result = self.assess()
        assert result["checkpoint"]["state"] == "PASS"
        assert result["version"] is None
        assert result["model"] is None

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

    def test_probation_only_weekly_lane_never_creates_a_checkpoint(self) -> None:
        """#1283 D4/F1: a lane without a counted (active) case cannot authorize a tag."""

        def probation(payload: dict[str, Any]) -> None:
            live = payload["weekly-scenarios/scenario-execution.json"]
            for row in live["cases"]:
                row["counts"] = False
            # The lane's own D4 summary agrees: no counted case, so no rate to report.
            live.update(counted_cases=0, counted_passes=0, pass_rate=None, pass_rate_warning=False)

        self.gh.replace("weekly", probation)
        result = self.assess()
        assert result["checkpoint"]["state"] == "BLOCKED"
        assert "counted" in result["checkpoint"]["reason"]
        assert self.gh.posts == []
        assert self.gh.tags == {}

    def test_nightly_attempt_must_match_the_authenticated_run(self) -> None:
        """F2: the proof's Nightly attempt, not only its run ID, is re-authenticated."""
        stale = NIGHTLY_ATTEMPT - 1

        def audit(payload: dict[str, Any]) -> None:
            payload["audit.json"]["latest_proven_nightly"]["attempt"] = stale

        def receipts(payload: dict[str, Any]) -> None:
            for value in payload.values():
                if isinstance(value, dict) and "nightly_attempt" in value:
                    value["nightly_attempt"] = stale

        self.gh.replace("audit", audit)
        self.gh.replace("weekly", receipts)
        self.gh.replace("weekly_fake", receipts)
        result = self.assess()
        assert result["checkpoint"]["state"] == "BLOCKED"
        assert "attempt" in result["checkpoint"]["reason"]
        assert self.gh.posts == []

    def test_manifest_digest_binds_the_nightly_attempt(self) -> None:
        def digest(attempt: int) -> str:
            return _manifest(
                source_run_id=RUN_ID,
                source_attempt=ATTEMPT,
                source_sha=A,
                candidate=B,
                nightly_run_id=NIGHTLY_RUN_ID,
                nightly_attempt=attempt,
                artifacts={"weekly": "0" * 64},
            )

        assert digest(1) != digest(2)

    def test_manifest_digest_binds_coverage_manifest_sha256(self) -> None:
        def digest(cov_hash: str | None) -> str:
            return _manifest(
                source_run_id=RUN_ID,
                source_attempt=ATTEMPT,
                source_sha=A,
                candidate=B,
                nightly_run_id=NIGHTLY_RUN_ID,
                nightly_attempt=NIGHTLY_ATTEMPT,
                artifacts={"weekly": "0" * 64},
                coverage_manifest_sha256=cov_hash,
            )

        assert digest(None) != digest("c" * 64)
        assert digest("c" * 64) != digest("d" * 64)

    def test_advance_propagates_separated_coverage_states(self) -> None:
        result = self.assess()
        assert "coverage_manifest_sha256" in result
        assert "required_coverage_verdict" in result
        assert "recovery_verdict" in result
        assert "performance_verdict" in result
        assert "legacy_rollout_state" in result
        assert "full_cadence_contract" in result

    def test_nightly_must_still_be_green_for_the_candidate(self) -> None:
        for field, value in (("conclusion", "failure"), ("head_sha", A), ("head_branch", "dev")):
            with self.subTest(field=field):
                self.setUp()
                self.gh.nightly[field] = value
                assert self.assess()["checkpoint"]["state"] != "PASS"
                assert self.gh.posts == []

    def test_a_blocked_checkpoint_never_carries_the_full_cadence_contract(self) -> None:
        """F40: the contract copied from an OBSERVED_PASS proof dies with any refusal."""

        def complete_live(payload: dict[str, Any]) -> None:
            path = "weekly-scenarios/scenario-execution.json"
            payload[path].update(
                {
                    "recovery_verdict": "PASS",
                    "performance_verdict": "PASS",
                    "recovery_sha": B,
                    "performance_sha": B,
                }
            )

        self.gh.replace("weekly", complete_live)
        self.gh.nightly["conclusion"] = "failure"
        result = self.assess()
        assert result["checkpoint"]["state"] == "BLOCKED"
        assert result["full_cadence_contract"] == "NOT_AUTHORIZED"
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
                # F29: a receipt that never reached inspect still carries a rollout state
                # the weekly-checkpoint.yml fallback accepts.
                assert result["legacy_rollout_state"] == "NOT_PERMITTED"

    def test_failing_or_blocked_required_coverage_blocks_checkpoint(self) -> None:
        """F1: Failing or blocked required coverage refuses checkpoint creation."""
        for verdict in ("FAIL", "BLOCKED"):
            with self.subTest(verdict=verdict):

                def set_cov(payload: dict[str, Any], v: str = verdict) -> None:
                    for val in payload.values():
                        if isinstance(val, dict):
                            val["required_coverage_verdict"] = v

                self.setUp()
                self.gh.replace("weekly", set_cov)
                result = self.assess()
                assert result["checkpoint"]["state"] == "BLOCKED"
                assert "required coverage not verified" in result["checkpoint"]["reason"]
                assert self.gh.posts == []

    def test_missing_required_coverage_evidence_blocks_checkpoint(self) -> None:
        """F17: no required-coverage evidence at all is a fail-closed BLOCKED."""

        def drop_cov(payload: dict[str, Any]) -> None:
            for val in payload.values():
                if isinstance(val, dict):
                    val["required_coverage_verdict"] = None

        for job in ("weekly", "weekly_fake"):
            with self.subTest(job=job):
                self.setUp()
                self.gh.replace(job, drop_cov)
                result = self.assess()
                assert result["checkpoint"]["state"] == "BLOCKED"
                assert "required coverage not verified" in result["checkpoint"]["reason"]
                assert self.gh.posts == []

    def test_a_pass_without_the_manifest_digest_blocks_checkpoint(self) -> None:
        """F37: a PASS verdict must name the reviewed coverage manifest it was judged on."""

        def drop_digest(payload: dict[str, Any]) -> None:
            for val in payload.values():
                if isinstance(val, dict):
                    val["coverage_manifest_sha256"] = None

        self.gh.replace("weekly", drop_digest)
        result = self.assess()
        assert result["checkpoint"]["state"] == "BLOCKED"
        assert "coverage manifest digest" in result["checkpoint"]["reason"]
        assert self.gh.posts == []

    def test_a_skipped_receipt_keeps_its_shape_through_the_fallback(self) -> None:
        """F20: a real biweekly SKIPPED receipt must survive the workflow fallback as SKIPPED."""
        from tests.ci.test_ci_cadence_observer_fallback import fallback

        self.gh.run["created_at"] = "2026-11-03T15:00:00Z"
        result = self.assess()
        assert result["checkpoint"]["state"] == "SKIPPED"
        kept = fallback(
            "weekly-checkpoint.yml",
            result,
            outcome="success",
            run_id=RUN_ID,
            attempt=ATTEMPT,
            sha=A,
        )
        assert kept == result
        assert kept["checkpoint"]["state"] == "SKIPPED"
        assert kept["checkpoint"]["reason"] == NO_WEEKLY_CHECKPOINT

    def test_source_without_a_utc_creation_day_is_blocked(self) -> None:
        for value in (None, "2026-10-27T23:00:00+08:00", "yesterday", "2026-10-27"):
            with self.subTest(created_at=value):
                self.setUp()
                self.gh.run["created_at"] = value
                assert self.assess()["checkpoint"]["state"] == "BLOCKED"
                assert self.gh.posts == []

    def test_a_release_week_biweekly_run_skips_before_reading_evidence(self) -> None:
        for created in ("2026-11-03T15:00:00Z", "2026-11-03T19:58:00Z"):
            with self.subTest(created_at=created):
                self.setUp()
                self.gh.run["created_at"] = created
                result = self.assess()
                assert result["checkpoint"] == {
                    "state": "SKIPPED",
                    "reason": NO_WEEKLY_CHECKPOINT,
                    "ref": None,
                }
                assert result["created"] is False
                assert result["proof_manifest_sha256"] is None
                # No artifact is downloaded and no ref is written for a biweekly week.
                assert self.gh.downloads == []
                assert self.gh.posts == []
                assert self.gh.tags == {}
                text = summary(result)
                assert "SKIPPED" in text
                assert "Planned ref: none due" in text
                assert "Proven Nightly SHA: none due" in text
                assert "NOT_AUTHORIZED" in text

    def test_a_dispatch_inside_the_release_window_still_proves_its_weekly_run(self) -> None:
        """#1284 F6: the lane ran weekly for this dispatch, so the observer proves it too."""
        self.gh.run["created_at"] = "2026-11-03T16:00:00Z"
        self.gh.run["event"] = "workflow_dispatch"
        result = self.assess()
        assert result["checkpoint"]["state"] != "SKIPPED"
        assert result["proven_nightly_sha"] == B
        # The same instant from the scheduled run is the release week's lane: no tag due.
        self.setUp()
        self.gh.run["created_at"] = "2026-11-03T16:00:00Z"
        assert self.assess()["checkpoint"]["state"] == "SKIPPED"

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
        # Trusted observer code comes from the default branch tip, never the source run.
        assert "ci_env_fingerprint.py" in text
        assert "REF: ${{ github.sha }}" in text
        assert "github.event.workflow_run.head_sha }}" not in text.split("env:")[1]
        for guard in ("conclusion == 'success'", "head_branch == 'main'"):
            assert guard in text


class CheckpointFallbackTests(unittest.TestCase):
    """F3: even a failed trusted-script fetch must upload a redacted BLOCKED receipt."""

    @staticmethod
    def fallback(initial: dict[str, Any] | None, *, outcome: str) -> dict[str, Any]:
        text = WORKFLOW.read_text(encoding="utf-8")
        assert "VERIFY_OUTCOME: ${{ steps.checkpoint.outcome }}" in text
        assert "steps.fallback.outcome == 'success'" in text
        code = textwrap.dedent(
            text.split("python3 -I - <<'PY'\n", 1)[1].split("\n          PY", 1)[0]
        )
        with tempfile.TemporaryDirectory() as tmp:
            dest = Path(tmp) / "weekly-checkpoint-result" / "checkpoint.json"
            dest.parent.mkdir(parents=True)
            if initial is not None:
                dest.write_text(json.dumps(initial), encoding="utf-8")
            env = {
                **os.environ,
                "RUNNER_TEMP": tmp,
                "SOURCE_RUN_ID": str(RUN_ID),
                "SOURCE_ATTEMPT": str(ATTEMPT),
                "SOURCE_SHA": A,
                "VERIFY_OUTCOME": outcome,
            }
            subprocess.run([sys.executable, "-I", "-c", code], check=True, env=env)
            assert not list(dest.parent.glob(".checkpoint.json.*"))
            result = json.loads(dest.read_text(encoding="utf-8"))
            assert isinstance(result, dict)
            return result

    @staticmethod
    def passing() -> dict[str, Any]:
        return {
            "schema_version": 1,
            "mode": "create-only Weekly rollback checkpoint; no release authorization",
            "source_run_id": RUN_ID,
            "source_attempt": ATTEMPT,
            "source_sha": A,
            "proven_nightly_sha": B,
            "proven_nightly_attempt": NIGHTLY_ATTEMPT,
            "checkpoint": {"state": "PASS", "reason": "created once", "ref": NAME},
            "proof_manifest_sha256": "0" * 64,
            "environment_digest": "0" * 64,
            "version": "0.0.42",
            "backend": "openai-compat",
            "model": "openai/gpt-5.1",
            "judge": "none",
            "artifact_sha256": {"audit": "1" * 64, "weekly": "2" * 64, "weekly_fake": "3" * 64},
            "source_completed_at": "2026-10-27T19:30:00Z",
            "created": True,
            "biweekly_candidate": "NOT_AUTHORIZED",
            "stable_release": "NOT_AUTHORIZED",
            "rows_ran": ["linux"],
            "rows_blocked": [],
            "rows_not_configured": ["macos", "windows"],
            "rows_not_proven": [],
            "coverage_manifest_sha256": "4" * 64,
            "required_coverage_verdict": "PASS",
            "recovery_verdict": "BLOCKED",
            "performance_verdict": "NO_BASELINE",
            "legacy_rollout_state": "REPORT_ONLY",
            "full_cadence_contract": "NOT_AUTHORIZED",
        }

    def test_a_failed_script_still_uploads_a_blocked_receipt(self) -> None:
        result = self.fallback(None, outcome="failure")
        assert result["checkpoint"]["state"] == "BLOCKED"
        assert result["checkpoint"]["reason"] == (
            "checkpoint script or tree read failed; no trusted evidence"
        )
        assert result["checkpoint"]["ref"] is None
        assert result["created"] is False
        assert result["proven_nightly_sha"] is None
        assert result["environment_digest"] is None
        assert result["source_run_id"] == RUN_ID

    def test_only_a_well_shaped_pass_survives_a_successful_script(self) -> None:
        passing = self.passing()
        assert self.fallback(passing, outcome="success") == passing
        assert self.fallback(passing, outcome="failure")["checkpoint"]["state"] == "BLOCKED"

    @staticmethod
    def skipping() -> dict[str, Any]:
        return {
            "schema_version": 1,
            "mode": "create-only Weekly rollback checkpoint; no release authorization",
            "source_run_id": RUN_ID,
            "source_attempt": ATTEMPT,
            "source_sha": A,
            "proven_nightly_sha": None,
            "proven_nightly_attempt": None,
            "checkpoint": {"state": "SKIPPED", "reason": NO_WEEKLY_CHECKPOINT, "ref": None},
            "proof_manifest_sha256": None,
            "environment_digest": None,
            "version": None,
            "backend": None,
            "model": None,
            "judge": None,
            "artifact_sha256": {},
            "source_completed_at": None,
            "created": False,
            "biweekly_candidate": "NOT_AUTHORIZED",
            "stable_release": "NOT_AUTHORIZED",
            "rows_ran": [],
            "rows_blocked": [],
            "rows_not_configured": [],
            "rows_not_proven": [],
            "coverage_manifest_sha256": None,
            "required_coverage_verdict": None,
            "recovery_verdict": None,
            "performance_verdict": None,
            "legacy_rollout_state": "NOT_PERMITTED",
            "full_cadence_contract": "NOT_AUTHORIZED",
        }

    def test_real_advance_result_survives_fallback(self) -> None:
        """F7: real advance() result with separated coverage states survives fallback."""
        passing = self.passing()
        fallback_result = self.fallback(passing, outcome="success")
        assert fallback_result == passing

    def test_a_release_week_skip_survives_only_without_a_tag(self) -> None:
        skipping = self.skipping()
        assert self.fallback(skipping, outcome="success") == skipping
        for candidate in (
            {**skipping, "created": True},
            {**skipping, "checkpoint": {**skipping["checkpoint"], "ref": NAME}},
            {**skipping, "proof_manifest_sha256": "0" * 64},
            # F3: a skip never carries proven evidence either; no longer due is not "proven".
            {**skipping, "proven_nightly_sha": B, "proven_nightly_attempt": NIGHTLY_ATTEMPT},
            {**skipping, "checkpoint": {**skipping["checkpoint"], "state": "SKIPS"}},
        ):
            with self.subTest(candidate=candidate):
                assert (
                    self.fallback(candidate, outcome="success")["checkpoint"]["state"] == "BLOCKED"
                )

    def test_malformed_or_unauthorized_receipts_are_replaced(self) -> None:
        passing = self.passing()
        cases = (
            {**passing, "proven_nightly_attempt": None},
            {**passing, "stable_release": "AUTHORIZED"},
            {**passing, "created": "yes"},
            {**passing, "proof_manifest_sha256": "z" * 64},
            {**passing, "checkpoint": {**passing["checkpoint"], "ref": "weekly-2026-13-45"}},
            {**passing, "checkpoint": {**passing["checkpoint"], "reason": "x" * 257}},
            # #2100: a PASS without what a manifest pins publishes no manifest, so it is not
            # a trustworthy PASS either; and a non-PASS never carries them.
            {**passing, "version": None},
            {**passing, "backend": None},
            {**passing, "model": "gpt-5\n1"},
            {**passing, "judge": "x" * 121},
            {**passing, "artifact_sha256": {"weekly": "0" * 64}},
            {**passing, "artifact_sha256": {"weekly": "0" * 63, "audit": "1" * 64}},
            {**passing, "source_completed_at": "2026-10-27T19:30:00+08:00"},
            {**passing, "source_completed_at": None},
            {**passing, "checkpoint": {**passing["checkpoint"], "state": "BLOCKED"}},
            {key: value for key, value in passing.items() if key != "mode"},
        )
        for candidate in cases:
            with self.subTest(candidate=candidate):
                result = self.fallback(candidate, outcome="success")
                assert result["checkpoint"]["state"] == "BLOCKED"
                assert result["created"] is False
                assert set(result) == set(passing)


if __name__ == "__main__":
    unittest.main()
