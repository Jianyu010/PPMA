"""Offline race, retry and authorization tests for immutable #1284 refs."""

from __future__ import annotations

import socket
import unittest
import urllib.error
from email.message import Message
from typing import Any
from unittest.mock import patch

from scripts.ci_cadence import Decision
from scripts.ci_cadence_refs import create_weekly_checkpoint

A = "a" * 40
B = "b" * 40
NAME = "weekly-2026-10-26"
PROOF = Decision("PASS", "synthetic verified weekly", A, NAME, "f" * 64)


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
        assert self.apply().state == "BLOCKED"
        assert self.gh.calls.count("POST") == 1


if __name__ == "__main__":
    unittest.main()
