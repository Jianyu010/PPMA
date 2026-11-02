"""Offline, no-network tests for the create-only biweekly candidate freeze (#1284)."""

from __future__ import annotations

import ast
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

from scripts.ci_cadence import candidate_manifest
from scripts.ci_cadence_candidate_freeze import RECEIPT, freeze, summary

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "biweekly-candidate.yml"
SCRIPTS = ROOT / "scripts"
A = "a" * 40  # the main tip the Cadence evidence run executed
B = "b" * 40  # the proven Nightly SHA the candidate freeze names
C = "c" * 40  # the annotated tag object the writer creates
REPO = "Jianyu010/PPMA"
RUN_ID = 91
ATTEMPT = 1
NIGHTLY_RUN_ID = 12
NIGHTLY_ATTEMPT = 2
RELEASE_WEEK = "2026-11-03"
NAME = f"biweekly-candidate-{RELEASE_WEEK}"
PINS = {
    "fixtures": "1" * 64,
    "scenarios": "2" * 64,
    "dependencies": "3" * 64,
    "backend": "4" * 64,
    "model": "5" * 64,
    "judge": "6" * 64,
    "test_spec_revision": "7" * 64,
}


def zipped(members: dict[str, object]) -> bytes:
    raw = io.BytesIO()
    with zipfile.ZipFile(raw, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, value in members.items():
            archive.writestr(path, json.dumps(value, sort_keys=True))
    return raw.getvalue()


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
    """One authenticated release-week Cadence run, its Nightly, its receipt and its writes."""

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
            "created_at": "2026-11-03T15:05:00Z",
            "updated_at": "2026-11-03T20:30:00Z",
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
            "updated_at": "2026-11-03T04:00:00Z",
        }
        self.receipt: dict[str, Any] = {
            "schema_version": 1,
            "candidate_sha": B,
            "source_nightly_run_id": NIGHTLY_RUN_ID,
            "source_nightly_attempt": NIGHTLY_ATTEMPT,
            "state": "OBSERVED_INPUTS",
            "reason": "redacted SHA and revisions recorded",
            "pins": dict(PINS),
            "manifest_sha256": "8" * 64,
            "selection": "NOT_FROZEN",
            "weekly_checkpoint": "NOT_AUTHORIZED",
            "latest_weekly_pass": "NOT_AUTHORIZED",
            "biweekly_candidate": "NOT_AUTHORIZED",
            "stable_release": "NOT_AUTHORIZED",
            "actions_provenance": "NOT_VERIFIED",
        }
        self.archive = zipped({RECEIPT: self.receipt})
        self.artifacts = [
            {
                "id": 7,
                "name": f"candidate-inputs-{RUN_ID}-{ATTEMPT}",
                "digest": "sha256:" + hashlib.sha256(self.archive).hexdigest(),
                "expired": False,
                "workflow_run": {"id": RUN_ID, "head_sha": A, "head_branch": "main"},
            }
        ]
        self.tags: dict[str, dict[str, str]] = {}
        self.objects: dict[str, dict[str, str]] = {}
        self.posts: list[tuple[str, dict[str, Any]]] = []
        self.reads = 0
        self.jobs = nightly_jobs()

    def _source_run(self) -> dict[str, Any]:
        self.reads += 1
        return deepcopy(self.run)

    def call(self, method: str, path: str, body: Any = None) -> Any:
        if method == "POST":
            assert isinstance(body, dict), body
            self.posts.append((path, deepcopy(body)))
            if path == "/git/tags":
                assert set(body) == {"tag", "message", "object", "type"}, body
                made = hashlib.sha1(str(body["message"]).encode()).hexdigest()
                self.objects[made] = {
                    "tag": body["tag"],
                    "message": body["message"],
                    "commit": body["object"],
                }
                self.tags[body["tag"]] = {"object": made, "message": body["message"]}
                return {"sha": made}
            assert path == "/git/refs", path
            name = str(body["ref"]).removeprefix("refs/tags/")
            if name in self.tags and "ref" in self.tags[name]:
                raise urllib.error.HTTPError(path, 422, "Reference already exists", Message(), None)
            self.tags[name]["ref"] = body["sha"]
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
            stored = self.tags.get(name)
            if stored is None or "ref" not in stored:
                raise urllib.error.HTTPError(path, 404, "Not Found", Message(), None)
            return {
                "ref": f"refs/tags/{name}",
                "object": {"type": "tag", "sha": stored["object"]},
            }
        if path.startswith("/git/tags/"):
            stored = self.objects.get(path.removeprefix("/git/tags/"))
            if stored is None:
                raise urllib.error.HTTPError(path, 404, "Not Found", Message(), None)
            return {
                "tag": stored["tag"],
                "object": {"type": "commit", "sha": stored["commit"]},
                "message": stored["message"],
            }
        raise AssertionError(f"unexpected GET {path}")

    def pages(self, path: str, key: str, limit: int) -> list[dict[str, Any]]:
        if key == "jobs" and path.startswith(f"/actions/runs/{NIGHTLY_RUN_ID}/attempts/"):
            return deepcopy(self.jobs)
        if key == "artifacts" and path == f"/actions/runs/{RUN_ID}/artifacts":
            return deepcopy(self.artifacts)
        raise AssertionError(f"unexpected pages {path}")

    def download(self, artifact_id: int) -> bytes:
        assert artifact_id == 7, artifact_id
        return self.archive

    def republish(self, mutate: Any) -> None:
        """Re-zip the receipt after an edit, keeping the listing's digest consistent."""
        mutate(self.receipt)
        self.archive = zipped({RECEIPT: self.receipt})
        self.artifacts[0]["digest"] = "sha256:" + hashlib.sha256(self.archive).hexdigest()

    def seed(self, name: str, sha: str, pins: dict[str, str], cutoff: str) -> None:
        """An existing candidate tag, written by an earlier freeze."""
        message = candidate_manifest(sha=sha, cutoff_at=cutoff, pins=pins)
        assert message is not None
        self.objects["d" * 40] = {"tag": name, "message": message + "\n", "commit": sha}
        self.tags[name] = {"object": "d" * 40, "message": message + "\n", "ref": "d" * 40}


class BiweeklyCandidateFreezeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gh = FakeGH()

    def assess(self, **overrides: Any) -> dict[str, Any]:
        options: dict[str, Any] = {
            "repo": REPO,
            "run_id": RUN_ID,
            "attempt": ATTEMPT,
            "source_sha": A,
            "policy_approved": True,
        }
        options.update(overrides)
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            return freeze(self.gh, self.gh.download, **options)

    def test_release_week_freezes_exactly_one_immutable_candidate(self) -> None:
        result = self.assess()
        assert result["candidate"]["state"] == "PASS", result
        assert result["candidate"]["ref"] == NAME
        assert result["candidate_sha"] == B
        assert result["release_friday"] == "2026-11-06"
        assert result["created"] is True
        assert result["created_ambiguous"] is False
        assert "yes (acknowledged)" in summary(result)
        assert result["stable_release"] == "NOT_AUTHORIZED"
        made = next(body for path, body in self.gh.posts if path == "/git/tags")
        assert made["tag"] == NAME
        assert self.gh.tags[NAME]["ref"] == self.gh.tags[NAME]["object"]
        assert len(result["manifest_sha256"] or "") == 64

    def test_the_tag_message_is_the_canonical_frozen_manifest(self) -> None:
        self.assess()
        message = self.gh.tags[NAME]["message"]
        assert message.endswith("\n")
        parsed = json.loads(message)
        assert set(parsed) == {"sha", "cutoff", "pins"}
        assert parsed["sha"] == B
        assert parsed["cutoff"] == "2026-11-03T15:05:00+00:00"
        assert parsed["pins"] == PINS
        assert candidate_manifest(sha=B, cutoff_at=parsed["cutoff"], pins=PINS) == message.rstrip(
            "\n"
        )

    def test_rerun_of_the_same_receipt_is_idempotent(self) -> None:
        self.assess()
        again = self.assess()
        assert again["candidate"]["state"] == "PASS", again
        assert again["created"] is False
        assert again["created_ambiguous"] is False
        assert "no (no ref creation attempted)" in summary(again)
        assert [path for path, _ in self.gh.posts] == ["/git/tags", "/git/refs"]
        assert self.gh.tags[NAME]["ref"] == self.gh.tags[NAME]["object"]

    def test_same_candidate_ref_race_is_idempotent_not_created_by_this_run(self) -> None:
        class SameCandidateRace(FakeGH):
            def call(self, method: str, path: str, body: Any = None) -> Any:
                if (method, path) == ("POST", "/git/refs"):
                    assert isinstance(body, dict)
                    self.posts.append((path, deepcopy(body)))
                    name = body["ref"].removeprefix("refs/tags/")
                    # Another observer published the identical annotated tag
                    # after our tag-object POST but before our ref POST.
                    self.tags[name]["ref"] = body["sha"]
                    raise urllib.error.HTTPError(
                        path, 422, "Reference already exists", Message(), None
                    )
                return super().call(method, path, body)

        self.gh = SameCandidateRace()
        result = self.assess()
        assert result["candidate"]["state"] == "PASS", result
        assert result["created"] is False
        assert result["created_ambiguous"] is False
        assert result["ref_posts_attempted"] == 1
        assert result["ref_posts_rejected_4xx"] == 1
        assert result["ref_posts_rejected_422"] == 1
        assert result["schema_version"] == 1
        assert "no (ref POST rejected HTTP 4xx)" in summary(result)
        assert [path for path, _ in self.gh.posts] == ["/git/tags", "/git/refs"]
        assert self.gh.tags[NAME]["ref"] == self.gh.tags[NAME]["object"]

    def test_lost_ref_reply_is_idempotent_not_acknowledged_creation(self) -> None:
        class LostRefReply(FakeGH):
            def call(self, method: str, path: str, body: Any = None) -> Any:
                if (method, path) == ("POST", "/git/refs"):
                    super().call(method, path, body)
                    raise urllib.error.URLError("ref was created but reply was lost")
                return super().call(method, path, body)

        self.gh = LostRefReply()
        result = self.assess()
        assert result["candidate"]["state"] == "PASS", result
        assert result["created"] is False
        assert result["created_ambiguous"] is True
        assert "unconfirmed" in summary(result)
        assert [path for path, _ in self.gh.posts] == ["/git/tags", "/git/refs"]
        assert self.gh.tags[NAME]["ref"] == self.gh.tags[NAME]["object"]

    def test_acknowledged_ref_post_stays_recorded_when_verification_fails(self) -> None:
        class PostWriteReadLost(FakeGH):
            def call(self, method: str, path: str, body: Any = None) -> Any:
                if (
                    (method, path) == ("GET", f"/git/ref/tags/{NAME}")
                    and NAME in self.tags
                    and "ref" in self.tags[NAME]
                ):
                    raise urllib.error.URLError("verification reply lost")
                return super().call(method, path, body)

        self.gh = PostWriteReadLost()
        result = self.assess()
        assert result["candidate"]["state"] == "BLOCKED", result
        assert result["created"] is True
        assert result["created_ambiguous"] is False
        assert result["ref_posts_acknowledged"] == 1
        assert result["attempted_candidate_ref"] == NAME
        assert result["candidate_sha"] == B
        assert result["release_friday"] == "2026-11-06"
        assert f"Attempted candidate ref: {NAME}" in summary(result)
        assert "yes (acknowledged)" in summary(result)
        assert self.gh.tags[NAME]["ref"] == self.gh.tags[NAME]["object"]

    def test_lost_ref_reply_and_failed_read_stay_ambiguous_when_blocked(self) -> None:
        class LostReplyAndReadLost(FakeGH):
            def call(self, method: str, path: str, body: Any = None) -> Any:
                if (method, path) == ("POST", "/git/refs"):
                    super().call(method, path, body)
                    raise urllib.error.URLError("ref write reply lost")
                if (
                    (method, path) == ("GET", f"/git/ref/tags/{NAME}")
                    and NAME in self.tags
                    and "ref" in self.tags[NAME]
                ):
                    raise urllib.error.URLError("verification reply lost")
                return super().call(method, path, body)

        self.gh = LostReplyAndReadLost()
        result = self.assess()
        assert result["candidate"]["state"] == "BLOCKED", result
        assert result["created"] is False
        assert result["created_ambiguous"] is True
        assert result["ref_posts_attempted"] == 1
        assert result["ref_posts_acknowledged"] == 0
        assert result["attempted_candidate_ref"] == NAME
        assert result["candidate_sha"] == B
        assert result["ref_posts_rejected_4xx"] == 0
        assert "unconfirmed" in summary(result)
        assert self.gh.tags[NAME]["ref"] == self.gh.tags[NAME]["object"]

    def test_rejected_ref_post_and_failed_read_are_not_lost_reply(self) -> None:
        class RejectedThenReadLost(FakeGH):
            def call(self, method: str, path: str, body: Any = None) -> Any:
                if (method, path) == ("POST", "/git/refs"):
                    assert isinstance(body, dict)
                    self.posts.append((path, deepcopy(body)))
                    name = body["ref"].removeprefix("refs/tags/")
                    self.tags[name]["ref"] = body["sha"]  # another writer won
                    raise urllib.error.HTTPError(
                        path, 422, "Reference already exists", Message(), None
                    )
                if (
                    (method, path) == ("GET", f"/git/ref/tags/{NAME}")
                    and NAME in self.tags
                    and "ref" in self.tags[NAME]
                ):
                    raise urllib.error.URLError("verification reply lost")
                return super().call(method, path, body)

        self.gh = RejectedThenReadLost()
        result = self.assess()
        assert result["candidate"]["state"] == "BLOCKED", result
        assert result["created"] is False
        assert result["created_ambiguous"] is False
        assert result["ref_posts_rejected_4xx"] == 1
        assert result["ref_posts_rejected_422"] == 1
        assert "no (ref POST rejected HTTP 4xx)" in summary(result)

    def test_definitive_ref_client_rejections_are_not_lost_replies(self) -> None:
        for status in (400, 401, 403, 404, 409, 412, 415):
            with self.subTest(status=status):

                class Rejected(FakeGH):
                    def call(
                        self,
                        method: str,
                        path: str,
                        body: Any = None,
                        *,
                        _status: int = status,
                    ) -> Any:
                        if (method, path) == ("POST", "/git/refs"):
                            assert isinstance(body, dict)
                            self.posts.append((path, deepcopy(body)))
                            raise urllib.error.HTTPError(
                                path, _status, "ref rejected", Message(), None
                            )
                        return super().call(method, path, body)

                self.gh = Rejected()
                result = self.assess()
                assert result["candidate"]["state"] == "BLOCKED", result
                assert result["created"] is False
                assert result["created_ambiguous"] is False
                assert result["ref_posts_attempted"] == 1
                assert result["ref_posts_rejected_4xx"] == 1
                assert result["ref_posts_rejected_422"] == 0
                assert result["attempted_candidate_ref"] == NAME
                assert "no (ref POST rejected HTTP 4xx)" in summary(result)

    def test_ref_timeout_or_rate_limit_is_ambiguous(self) -> None:
        for status in (408, 429):
            with self.subTest(status=status):

                class UnknownOutcome(FakeGH):
                    def call(
                        self,
                        method: str,
                        path: str,
                        body: Any = None,
                        *,
                        _status: int = status,
                    ) -> Any:
                        if (method, path) == ("POST", "/git/refs"):
                            assert isinstance(body, dict)
                            self.posts.append((path, deepcopy(body)))
                            raise urllib.error.HTTPError(
                                path, _status, "retryable outcome", Message(), None
                            )
                        return super().call(method, path, body)

                self.gh = UnknownOutcome()
                result = self.assess()
                assert result["candidate"]["state"] == "BLOCKED", result
                assert result["created"] is False
                assert result["created_ambiguous"] is True
                assert result["ref_posts_rejected_4xx"] == 0
                assert result["ref_posts_rejected_422"] == 0
                assert result["attempted_candidate_ref"] == NAME
                assert "unconfirmed" in summary(result)

    def test_a_weekly_tuesday_freezes_nothing(self) -> None:
        # 2026-10-27 is an interval week: the lane ran the Weekly tier.
        self.gh.run["created_at"] = "2026-10-27T15:00:00Z"
        result = self.assess()
        assert result["candidate"]["state"] == "SKIPPED", result
        assert self.gh.posts == []
        assert self.gh.tags == {}

    def test_scheduled_release_tuesday_delayed_exactly_36_hours_is_still_due(self) -> None:
        # The authenticated Tuesday at 15:00 UTC remains identifiable at the
        # inclusive boundary; do not reject a valid late runner as NOT_DUE.
        self.gh.run["created_at"] = "2026-11-05T03:00:00Z"
        result = self.assess()
        assert result["candidate"]["state"] == "PASS", result
        assert result["candidate"]["ref"] == NAME
        assert result["candidate_sha"] == B

    def test_scheduled_release_tuesday_outside_36_hours_is_blocked(self) -> None:
        # Beyond the bound the observer cannot prove which Tuesday was due.
        # A green source workflow must not mask the missing freeze as SKIPPED.
        self.gh.run["created_at"] = "2026-11-05T03:00:01Z"
        result = self.assess()
        assert result["candidate"]["state"] == "BLOCKED", result
        assert "outside authenticated Tuesday window" in result["candidate"]["reason"]
        assert result["candidate"]["ref"] is None
        assert result["created"] is False
        assert self.gh.posts == []
        assert self.gh.tags == {}

    def test_scheduled_weekly_tuesday_outside_36_hours_is_also_blocked(self) -> None:
        # Without an authenticated Tuesday, even the ordinary weekly skip
        # cannot be used as positive evidence of no release candidate due.
        self.gh.run["created_at"] = "2026-10-29T03:00:01Z"
        result = self.assess()
        assert result["candidate"]["state"] == "BLOCKED", result
        assert self.gh.posts == []

    def test_manual_dispatch_outside_window_is_still_a_benign_skip(self) -> None:
        self.gh.run["event"] = "workflow_dispatch"
        self.gh.run["created_at"] = "2026-11-05T03:00:01Z"
        result = self.assess()
        assert result["candidate"]["state"] == "SKIPPED", result
        assert self.gh.posts == []

    def test_a_dispatch_is_never_a_release_week(self) -> None:
        self.gh.run["event"] = "workflow_dispatch"
        result = self.assess()
        assert result["candidate"]["state"] == "SKIPPED", result
        assert self.gh.posts == []

    def test_without_the_literal_approval_nothing_is_read_or_written(self) -> None:
        result = self.assess(policy_approved=False)
        assert result["candidate"]["state"] == "BLOCKED", result
        assert self.gh.reads == 0
        assert self.gh.posts == []

    def test_a_superseded_source_attempt_is_refused(self) -> None:
        self.gh.run["run_attempt"] = ATTEMPT + 1
        result = self.assess()
        assert result["candidate"]["state"] == "BLOCKED", result
        assert self.gh.posts == []

    def test_a_receipt_for_another_sha_is_refused(self) -> None:
        self.gh.republish(lambda receipt: receipt.update(candidate_sha=A))
        result = self.assess()
        assert result["candidate"]["state"] == "BLOCKED", result
        assert self.gh.posts == []

    def test_an_incomplete_pin_set_is_refused(self) -> None:
        self.gh.republish(lambda receipt: receipt["pins"].pop("judge"))
        result = self.assess()
        assert result["candidate"]["state"] == "BLOCKED", result
        assert self.gh.posts == []

    def test_a_receipt_that_observed_nothing_is_refused(self) -> None:
        self.gh.republish(lambda receipt: receipt.update(state="BLOCKED"))
        result = self.assess()
        assert result["candidate"]["state"] == "BLOCKED", result
        assert self.gh.posts == []

    def test_release_week_not_due_receipt_is_blocked_not_skipped(self) -> None:
        # The authenticated scheduled run is biweekly; a NOT_DUE artifact is
        # contradictory, even if its digest and all other fields are valid.
        self.gh.republish(lambda receipt: receipt.update(state="NOT_DUE"))
        result = self.assess()
        assert result["candidate"]["state"] == "BLOCKED", result
        assert "contradicts scheduled tier" in result["candidate"]["reason"]
        assert result["candidate"]["ref"] is None
        assert result["created"] is False
        assert self.gh.posts == []

    def test_not_due_receipt_on_a_weekly_tuesday_is_a_benign_skip(self) -> None:
        self.gh.run["created_at"] = "2026-10-27T15:00:00Z"
        self.gh.republish(lambda receipt: receipt.update(state="NOT_DUE"))
        result = self.assess()
        assert result["candidate"]["state"] == "SKIPPED", result
        assert self.gh.posts == []

    def test_not_due_receipt_on_manual_dispatch_is_a_benign_skip(self) -> None:
        self.gh.run["event"] = "workflow_dispatch"
        self.gh.republish(lambda receipt: receipt.update(state="NOT_DUE"))
        result = self.assess()
        assert result["candidate"]["state"] == "SKIPPED", result
        assert self.gh.posts == []

    def test_a_nightly_without_its_live_proof_blocks_the_freeze(self) -> None:
        live = "Live model (synthetic inputs, real engine)"
        self.gh.jobs = [job for job in self.gh.jobs if job["name"] != live]
        result = self.assess()
        assert result["candidate"]["state"] == "BLOCKED", result
        assert self.gh.posts == []

    def test_a_missing_artifact_of_another_attempt_is_refused(self) -> None:
        self.gh.artifacts[0]["name"] = f"candidate-inputs-{RUN_ID}-{ATTEMPT + 1}"
        result = self.assess()
        assert result["candidate"]["state"] == "BLOCKED", result
        assert self.gh.posts == []

    def test_an_existing_candidate_for_the_same_bytes_is_left_alone(self) -> None:
        self.gh.seed(NAME, B, PINS, "2026-11-03T15:05:00+00:00")
        result = self.assess()
        assert result["candidate"]["state"] == "PASS", result
        assert result["created"] is False
        assert [path for path, _ in self.gh.posts] == []

    def test_an_existing_candidate_for_another_pin_set_is_never_replaced(self) -> None:
        changed = {**PINS, "model": "9" * 64}
        self.gh.seed(NAME, B, changed, "2026-11-03T15:05:00+00:00")
        result = self.assess()
        assert result["candidate"]["state"] == "BLOCKED", result
        assert [path for path, _ in self.gh.posts] == []

    def test_summary_never_names_a_release_as_authorized(self) -> None:
        text = summary(self.assess())
        assert "NOT_AUTHORIZED" in text
        assert "biweekly-candidate-2026-11-03" in text
        assert B in text


def imports(module: str, seen: set[str] | None = None) -> set[str]:
    """Every sibling ``scripts`` module ``module`` imports, transitively."""
    seen = set() if seen is None else seen
    if module in seen:
        return seen
    seen.add(module)
    tree = ast.parse((SCRIPTS / f"{module}.py").read_text(encoding="utf-8"))
    # Only module-level imports decide whether the fetched package can be imported at all;
    # a function-local import is resolved when that branch runs, not when the job starts.
    for node in tree.body:
        if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            parts = node.module.split(".")
            if parts[0] == "scripts" and len(parts) == 2:
                imports(parts[1], seen)
    return seen


def workflow_text() -> str:
    return WORKFLOW.read_text(encoding="utf-8")


def test_the_workflow_observes_only_a_completed_cadence_run() -> None:
    text = workflow_text()
    assert "workflow_run:" in text
    assert 'workflows: ["Cadence evidence (report-only)"]' in text
    assert "types: [completed]" in text
    for trigger in ("pull_request:", "push:", "schedule:", "workflow_dispatch:"):
        assert trigger not in text, trigger


def test_the_workflow_fetches_every_module_the_writer_imports() -> None:
    text = workflow_text()
    fetched = set()
    for module in imports("ci_cadence_candidate_freeze"):
        name = f"{module}.py"
        assert name in text, f"{name} is imported but never fetched"
        fetched.add(name)
    assert "ci_gate.py" in fetched


def test_the_workflow_grants_contents_write_only_to_the_freeze_job() -> None:
    text = workflow_text()
    top, _, job = text.partition("jobs:")
    assert "contents: read" in top
    assert "contents: write" not in top
    assert "contents: write" in job
