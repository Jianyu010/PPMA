"""#1284 immutable Weekly refs: strict offline pointer-forwarding negatives."""

from __future__ import annotations

import socket
import unittest
import urllib.error
from email.message import Message
from typing import Any
from unittest.mock import patch

from scripts.ci_cadence import Decision
from scripts.ci_cadence_refs import advance_latest_weekly_pass

OLD = "a" * 40
NEW = "b" * 40
FUTURE = "c" * 40
TAG = "weekly-2026-10-27"
LATEST = "latest-weekly-pass"
PROOF = Decision("PASS", "complete authenticated weekly", NEW, TAG, "f" * 64)


class FakeGithub:
    def __init__(self) -> None:
        self.refs: dict[str, str] = {TAG: NEW, LATEST: OLD}
        self.calls: list[tuple[str, str]] = []
        self.on_main = True
        self.forward = True
        self.racing_tip: str | None = None
        self.lost_response = False

    def call(self, method: str, path: str, body: Any = None) -> dict[str, Any]:
        self.calls.append((method, path))
        if method == "GET" and path.startswith("/git/ref/tags/"):
            ref = path.removeprefix("/git/ref/tags/")
            if ref not in self.refs:
                raise urllib.error.HTTPError(path, 404, "missing", Message(), None)
            return {"ref": "refs/tags/" + ref, "object": {"type": "commit", "sha": self.refs[ref]}}
        if method == "GET" and path.startswith("/compare/"):
            if path == f"/compare/{NEW}...main?per_page=1":
                return {"status": "ahead" if self.on_main else "diverged"}
            if path == f"/compare/{OLD}...{NEW}?per_page=1":
                return {
                    "status": "ahead" if self.forward else "behind",
                    "ahead_by": 1 if self.forward else 0,
                }
            raise AssertionError("unexpected comparison: " + path)
        if method == "POST":
            assert path == "/git/refs"
            assert body == {"ref": "refs/tags/" + LATEST, "sha": NEW}
            if LATEST in self.refs:
                raise urllib.error.HTTPError(path, 422, "exists", Message(), None)
            self.refs[LATEST] = NEW
        elif method == "PATCH":
            assert path == "/git/refs/tags/" + LATEST
            assert body == {"sha": NEW, "force": False}
            if self.racing_tip is not None:
                self.refs[LATEST] = self.racing_tip
            if self.refs[LATEST] not in {OLD, NEW}:
                raise urllib.error.HTTPError(path, 422, "non-FF", Message(), None)
            self.refs[LATEST] = NEW
        else:
            raise AssertionError("unexpected GitHub method: " + method)
        if self.lost_response:
            raise urllib.error.URLError("write succeeded but response lost")
        return {}


class ForwardPointerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gh = FakeGithub()

    def apply(
        self, *, approved: bool = True, proof: Decision = PROOF, name: str = TAG, sha: str = NEW
    ) -> Decision:
        with patch.object(
            socket.socket, "connect", side_effect=AssertionError("real network attempted")
        ):
            return advance_latest_weekly_pass(
                self.gh,
                checkpoint_name=name,
                desired_sha=sha,
                proof=proof,
                policy_approved=approved,
            )

    def test_policy_off_cannot_even_read(self) -> None:
        assert self.apply(approved=False).state == "BLOCKED"
        assert self.gh.calls == []

    def test_forward_is_nonforced_and_idempotent(self) -> None:
        assert self.apply().state == "PASS"
        assert self.gh.refs[LATEST] == NEW
        assert self.apply().state == "PASS"
        assert [method for method, _ in self.gh.calls].count("PATCH") == 1
        assert "DELETE" not in [method for method, _ in self.gh.calls]

    def test_no_pointer_create_only_once(self) -> None:
        del self.gh.refs[LATEST]
        assert self.apply().state == "PASS"
        assert self.apply().state == "PASS"
        assert [method for method, _ in self.gh.calls].count("POST") == 1

    def test_missing_or_conflicting_immutable_checkpoint_blocks(self) -> None:
        for missing in (True, False):
            with self.subTest(missing=missing):
                self.gh = FakeGithub()
                if missing:
                    del self.gh.refs[TAG]
                else:
                    self.gh.refs[TAG] = OLD
                assert self.apply().state == "BLOCKED"
                assert not any(m in {"POST", "PATCH"} for m, _ in self.gh.calls)

    def test_out_of_order_or_divergent_never_writes(self) -> None:
        for on_main, forward in ((False, True), (True, False)):
            with self.subTest(on_main=on_main, forward=forward):
                self.gh = FakeGithub()
                self.gh.on_main = on_main
                self.gh.forward = forward
                assert self.apply().state == "BLOCKED"
                assert self.gh.refs[LATEST] == OLD
                assert not any(m in {"POST", "PATCH"} for m, _ in self.gh.calls)

    def test_concurrent_newer_tip_cannot_be_rewound(self) -> None:
        self.gh.racing_tip = FUTURE
        assert self.apply().state == "BLOCKED"
        assert self.gh.refs[LATEST] == FUTURE
        assert [m for m, _ in self.gh.calls].count("PATCH") == 1

    def test_lost_response_recheck_never_retries_write(self) -> None:
        self.gh.lost_response = True
        assert self.apply().state == "PASS"
        assert self.gh.refs[LATEST] == NEW
        assert [m for m, _ in self.gh.calls].count("PATCH") == 1

    def test_unproven_or_misnamed_cannot_touch_server(self) -> None:
        for name, sha, proof in (
            ("weekly/2026-10-27", NEW, PROOF),
            ("weekly-2026-02-30", NEW, PROOF),
            (TAG, OLD, PROOF),
            (TAG, NEW, Decision("BLOCKED", "fake", NEW, TAG, "f" * 64)),
            (TAG, NEW, Decision("PASS", "old", NEW, TAG, None)),
        ):
            with self.subTest(name=name, sha=sha):
                self.gh = FakeGithub()
                assert self.apply(name=name, sha=sha, proof=proof).state == "BLOCKED"
                assert self.gh.calls == []


if __name__ == "__main__":
    unittest.main()
