"""Offline race, retry and authorization tests for immutable #1284 refs."""

from __future__ import annotations

import hashlib
import socket
import unittest
import urllib.error
from email.message import Message
from typing import Any
from unittest.mock import patch

from scripts.ci_cadence import Decision, candidate_manifest
from scripts.ci_cadence_refs import create_biweekly_candidate, create_weekly_checkpoint

A = "a" * 40
B = "b" * 40
NAME = "weekly-2026-10-26"
PROOF = Decision("PASS", "synthetic verified weekly", A, NAME, "f" * 64)
CANDIDATE = "biweekly-candidate-2026-11-03"
CUTOFF = "2026-11-03T15:00:00Z"
COMPLETED = "2026-11-03T13:00:00Z"
NIGHT = Decision("PASS", "synthetic complete Nightly", A)


def candidate_pins(**changes: str) -> dict[str, str]:
    pins = {
        field: "d" * 64
        for field in (
            "fixtures",
            "scenarios",
            "dependencies",
            "backend",
            "model",
            "judge",
            "test_spec_revision",
        )
    }
    pins.update(changes)
    return pins


class FakeRefs:
    def __init__(self) -> None:
        self.ref: str | None = None
        self.calls: list[str] = []
        self.race_sha: str | None = None
        self.ambiguous = False
        self.bad_shape = False
        self.not_commit = False

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        self.calls.append(method)
        if method == "GET":
            assert path == f"/git/ref/tags/{NAME}"
            if self.ref is None:
                raise urllib.error.HTTPError(path, 404, "missing", Message(), None)
            return {
                "ref": f"refs/tags/{NAME}" if not self.bad_shape else "refs/tags/not-weekly",
                "object": {
                    "type": "tag" if self.not_commit else "commit",
                    "sha": self.ref,
                },
            }
        assert method == "POST"
        assert path == "/git/refs"
        assert body == {"ref": f"refs/tags/{NAME}", "sha": A}
        if self.race_sha is not None:
            self.ref = self.race_sha
        if self.ref is not None:
            raise urllib.error.HTTPError(path, 422, "already exists", Message(), None)
        self.ref = A
        if self.ambiguous:
            raise urllib.error.URLError("response lost after successful create")
        return {"ref": f"refs/tags/{NAME}"}


class CheckpointTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gh = FakeRefs()

    def apply(
        self, *, name: str = NAME, sha: str = A, proof: Decision = PROOF, approved: bool = True
    ) -> Decision:
        return create_weekly_checkpoint(
            self.gh,
            name=name,
            desired_sha=sha,
            proof=proof,
            policy_approved=approved,
        )

    def test_approval_is_required_before_even_reading_refs(self) -> None:
        assert self.apply(approved=False).state == "BLOCKED"
        assert self.gh.calls == []

    def test_create_once_then_idempotent_without_ever_moving(self) -> None:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network touched")):
            first = self.apply()
            second = self.apply()
        assert first.state == second.state == "PASS"
        assert self.gh.ref == A
        assert self.gh.calls.count("POST") == 1
        assert set(self.gh.calls) <= {"GET", "POST"}

    def test_existing_other_sha_is_blocked_without_write(self) -> None:
        self.gh.ref = B
        assert self.apply().state == "BLOCKED"
        assert self.gh.ref == B
        assert "POST" not in self.gh.calls

    def test_race_competing_writer_cannot_replace_ref(self) -> None:
        self.gh.race_sha = B
        assert self.apply().state == "BLOCKED"
        assert self.gh.ref == B
        assert self.gh.calls.count("POST") == 1

    def test_duplicate_same_sha_race_is_idempotent(self) -> None:
        self.gh.race_sha = A
        assert self.apply().state == "PASS"
        assert self.gh.calls.count("POST") == 1

    def test_lost_response_rechecks_without_double_post(self) -> None:
        self.gh.ambiguous = True
        assert self.apply().state == "PASS"
        assert self.gh.calls.count("POST") == 1

    def test_invalid_inputs_never_touch_server(self) -> None:
        variants = (
            ("weekly-2026-02-30", A, PROOF),
            ("weekly/2026-10-26", A, PROOF),
            ("weekly-2026-10-26/../../main", A, PROOF),
            (NAME, B, PROOF),
            (NAME, A, Decision("BLOCKED", "no proof", A, NAME, "f" * 64)),
            (NAME, A, Decision("PASS", "wrong ref", A, "weekly-2026-10-20", "f" * 64)),
            (NAME, A, Decision("PASS", "missing hash", A, NAME, None)),
        )
        for name, sha, proof in variants:
            with self.subTest(name=name, sha=sha, proof=proof.reason):
                assert self.apply(name=name, sha=sha, proof=proof).state == "BLOCKED"
        assert self.gh.calls == []

    def test_malformed_or_annotated_existing_tag_rejects(self) -> None:
        self.gh.ref = A
        self.gh.bad_shape = True
        assert self.apply().state == "BLOCKED"
        self.gh.bad_shape = False
        self.gh.not_commit = True
        assert self.apply().state == "BLOCKED"
        assert "POST" not in self.gh.calls

    def test_ambiguous_create_without_confirmation_remains_blocked(self) -> None:
        class NeverWrites(FakeRefs):
            def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
                if method == "POST":
                    self.calls.append(method)
                    raise urllib.error.URLError("not applied")
                return super().call(method, path, body)

        self.gh = NeverWrites()
        verdict = self.apply()
        assert verdict.state == "BLOCKED"
        assert self.gh.calls.count("POST") == 1
        # A receipt that only says "unconfirmed" cannot be repaired later; the transport
        # failure it names is the one fact a frozen artifact preserves (#2100).
        assert "URLError" in verdict.reason

    def test_refused_create_names_the_http_status(self) -> None:
        class Refuses(FakeRefs):
            def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
                if method == "POST":
                    self.calls.append(method)
                    raise urllib.error.HTTPError(path, 404, "Not Found", Message(), None)
                return super().call(method, path, body)

        self.gh = Refuses()
        verdict = self.apply()
        assert verdict.state == "BLOCKED"
        assert "HTTP 404" in verdict.reason
        assert self.gh.calls.count("POST") == 1
        assert self.gh.ref is None


class FakeCandidateRefs:
    """A GitHub stub that stores annotated tag objects and their exact ref names."""

    def __init__(self) -> None:
        self.objects: dict[str, dict[str, str]] = {}
        self.refs: dict[str, str] = {}
        self.calls: list[tuple[str, str]] = []
        self.lost_ref_response = False
        self.racer: tuple[str, str] | None = None
        self.lightweight: str | None = None
        self.broken_message: str | None = None

    def _object(self, commit: str, message: str) -> str:
        sha = hashlib.sha1(f"{commit}\0{message}".encode()).hexdigest()
        self.objects[sha] = {"commit": commit, "message": message}
        return sha

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        self.calls.append((method, path))
        if method == "GET" and path == f"/git/ref/tags/{CANDIDATE}":
            if self.lightweight is not None:
                return {
                    "ref": f"refs/tags/{CANDIDATE}",
                    "object": {"type": "commit", "sha": self.lightweight},
                }
            stored = self.refs.get(f"refs/tags/{CANDIDATE}")
            if stored is None:
                raise urllib.error.HTTPError(path, 404, "missing", Message(), None)
            return {
                "ref": f"refs/tags/{CANDIDATE}",
                "object": {"type": "tag", "sha": stored},
            }
        if method == "GET" and path.startswith("/git/tags/"):
            tag_object = self.objects.get(path.rsplit("/", 1)[1])
            if tag_object is None:
                raise urllib.error.HTTPError(path, 404, "missing", Message(), None)
            return {
                "tag": CANDIDATE,
                "object": {"type": "commit", "sha": tag_object["commit"]},
                "message": self.broken_message or tag_object["message"],
            }
        if method == "POST" and path == "/git/tags":
            assert body["tag"] == CANDIDATE
            return {"sha": self._object(body["object"], body["message"])}
        assert (method, path) == ("POST", "/git/refs")
        ref = body["ref"]
        if self.racer is not None:
            self.refs[ref] = self._object(*self.racer)
        if ref in self.refs:
            raise urllib.error.HTTPError(path, 422, "already exists", Message(), None)
        self.refs[ref] = body["sha"]
        if self.lost_ref_response:
            # The create landed but its response never reached us.
            raise urllib.error.URLError("response lost after successful create")
        return {"ref": ref}

    def posts(self, path: str) -> int:
        return self.calls.count(("POST", path))


class CandidateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gh = FakeCandidateRefs()

    def apply(self, **changes: Any) -> Decision:
        args: dict[str, Any] = {
            "name": CANDIDATE,
            "desired_sha": A,
            "pins": candidate_pins(),
            "cutoff_at": CUTOFF,
            "nightly_completed_at": COMPLETED,
            "night": NIGHT,
            "policy_approved": True,
        }
        args.update(changes)
        return create_biweekly_candidate(self.gh, **args)

    def test_approval_is_required_before_even_reading_refs(self) -> None:
        approvals: tuple[object, ...] = (False, None, 0, 1, "true", [], {})
        for value in approvals:
            with self.subTest(policy=value):
                assert self.apply(policy_approved=value).state == "BLOCKED"
        assert self.gh.calls == []

    def test_create_once_then_idempotent_without_ever_moving(self) -> None:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            first = self.apply()
            second = self.apply()
        assert first.state == second.state == "PASS"
        assert self.gh.posts("/git/tags") == 1
        assert self.gh.posts("/git/refs") == 1
        assert set(self.gh.refs) == {f"refs/tags/{CANDIDATE}"}

    def test_frozen_inputs_are_readable_from_the_ref_alone(self) -> None:
        assert self.apply().state == "PASS"
        stored = self.gh.objects[self.gh.refs[f"refs/tags/{CANDIDATE}"]]
        assert stored["commit"] == A
        assert stored["message"].rstrip("\n") == candidate_manifest(
            sha=A, cutoff_at=CUTOFF, pins=candidate_pins()
        )

    def test_conflicting_call_writes_nothing(self) -> None:
        assert self.apply().state == "PASS"
        for change in (
            {"desired_sha": B, "night": Decision("PASS", "synthetic", B)},
            {"pins": candidate_pins(fixtures="e" * 64)},
            {"cutoff_at": "2026-11-03T16:00:00Z"},
        ):
            with self.subTest(change=sorted(change)):
                assert self.apply(**change).state == "BLOCKED"
        assert self.gh.posts("/git/refs") == 1

    def test_later_main_merges_cannot_repoint_the_candidate(self) -> None:
        assert self.apply().state == "PASS"
        before = dict(self.gh.refs)
        later = "c" * 40
        assert self.apply(desired_sha=later, night=Decision("PASS", "synthetic", later)).state == (
            "BLOCKED"
        )
        assert self.gh.refs == before

    def test_race_competing_writer_cannot_replace_the_ref(self) -> None:
        self.gh.racer = (B, "a racer's candidate\n")
        assert self.apply().state == "BLOCKED"
        assert self.gh.objects[self.gh.refs[f"refs/tags/{CANDIDATE}"]]["commit"] == B
        assert self.gh.posts("/git/refs") == 1

    def test_duplicate_same_candidate_race_is_idempotent(self) -> None:
        message = candidate_manifest(sha=A, cutoff_at=CUTOFF, pins=candidate_pins())
        assert message is not None
        self.gh.racer = (A, message + "\n")
        assert self.apply().state == "PASS"
        assert self.gh.posts("/git/refs") == 1

    def test_lost_response_rechecks_without_double_post(self) -> None:
        self.gh.lost_ref_response = True
        assert self.apply().state == "PASS"
        assert self.gh.posts("/git/refs") == 1

    def test_lightweight_tag_cannot_prove_the_pins(self) -> None:
        self.gh.lightweight = A
        assert self.apply().state == "BLOCKED"
        assert self.gh.posts("/git/tags") == 0

    def test_non_canonical_tag_message_is_not_a_frozen_candidate(self) -> None:
        assert self.apply().state == "PASS"
        message = candidate_manifest(sha=A, cutoff_at=CUTOFF, pins=candidate_pins())
        assert message is not None
        self.gh.broken_message = message.replace('{"backend"', '{ "backend"')
        assert self.apply().state == "BLOCKED"
        assert self.gh.posts("/git/refs") == 1

    def test_invalid_inputs_never_touch_server(self) -> None:
        variants: tuple[dict[str, Any], ...] = (
            {"name": "biweekly-candidate-2026-02-30"},
            {"name": "biweekly-candidate/2026-11-03"},
            {"name": "weekly-2026-11-03"},
            {"desired_sha": "not-a-sha"},
            {"night": Decision("BLOCKED", "red Nightly", A)},
            {"night": Decision("PASS", "another SHA", B)},
            {"pins": {"fixtures": "d" * 64}},
            {"pins": None},
            {"cutoff_at": "2026-11-03T15:00:00+08:00"},
            {"nightly_completed_at": "2026-11-03T13:00:00+08:00"},
            {"nightly_completed_at": "not-a-time"},
        )
        for variant in variants:
            with self.subTest(variant=sorted(variant)):
                assert self.apply(**variant).state == "BLOCKED"
        assert self.gh.calls == []

    def test_late_nightly_is_stale_before_any_read(self) -> None:
        assert self.apply(nightly_completed_at="2026-11-04T13:00:00Z").state == "STALE"
        assert self.gh.calls == []

    def test_tag_object_without_a_ref_is_unconfirmed(self) -> None:
        class DropsRef(FakeCandidateRefs):
            def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
                if (method, path) == ("POST", "/git/refs"):
                    self.calls.append((method, path))
                    raise urllib.error.URLError("not applied")
                return super().call(method, path, body)

        self.gh = DropsRef()
        assert self.apply().state == "BLOCKED"
        assert self.gh.refs == {}
        assert self.gh.posts("/git/refs") == 1


if __name__ == "__main__":
    unittest.main()
