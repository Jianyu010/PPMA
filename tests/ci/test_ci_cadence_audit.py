"""No-network, fail-closed offline tests for the #1284 shadow evidence audit."""

from __future__ import annotations

import hashlib
import io
import socket
import unittest
import urllib.request
import zipfile
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_cadence_audit import _PrivateRedirect, audit, summary

SHA = "a" * 40


def archive() -> bytes:
    """One synthetic nonempty member, never a real model transcript."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as zipped:
        zipped.writestr("summary.json", b'{"synthetic":true}')
    return out.getvalue()


class FakeGH:
    def __init__(self) -> None:
        self.run: dict[str, Any] = {
            "id": 12,
            "path": ".github/workflows/nightly.yml",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_sha": SHA,
            "run_attempt": 2,
            "status": "completed",
            "conclusion": "success",
            "updated_at": "2026-10-25T12:00:00Z",
        }
        self.blob = archive()
        self.downloads: list[int] = []
        self.retried = False
        self.artifacts: list[dict[str, Any]] = [
            {
                "id": identifier,
                "name": f"{kind}-12-2",
                "expired": False,
                "digest": "sha256:" + hashlib.sha256(self.blob).hexdigest(),
                "workflow_run": {"id": 12, "head_sha": SHA, "head_branch": "main"},
            }
            for kind, identifier in (("soak", 100), ("live", 101))
        ]

    def call(self, method: str, path: str) -> dict[str, Any]:
        assert method == "GET", "an audit must never write GitHub refs or releases"
        if path.startswith("/compare/"):
            return {"status": "ahead"}
        if self.retried:
            return {**self.run, "run_attempt": 3, "status": "in_progress"}
        return self.run

    def pages(self, path: str, key: str, limit: int) -> list[dict[str, Any]]:
        if key == "workflow_runs":
            return [self.run]
        if key == "jobs":
            return [
                {
                    "name": name,
                    "run_id": 12,
                    "run_attempt": 2,
                    "status": "completed",
                    "conclusion": "success",
                    "steps": [{"name": step, "status": "completed", "conclusion": "success"}]
                    if step
                    else [],
                }
                for name, step in (
                    ("check / check", None),
                    ("soak", "Soak night (make soak)"),
                    ("live", "Live tests (make live)"),
                )
            ]
        assert key == "artifacts"
        return self.artifacts

    def download(self, identifier: int) -> bytes:
        self.downloads.append(identifier)
        return self.blob


class CadenceAuditTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gh = FakeGH()

    def test_green_nightly_does_not_authorize_weekly_or_release(self) -> None:
        with patch.object(
            socket.socket, "connect", side_effect=AssertionError("network forbidden")
        ):
            report = audit(self.gh, self.gh.download)
        assert report["latest_proven_nightly"]["state"] == "PASS"
        assert report["latest_proven_nightly"]["sha"] == SHA
        assert self.gh.downloads == [100, 101]
        assert report["weekly_checkpoint"]["state"] == "BLOCKED"
        assert report["biweekly_candidate"]["state"] == "BLOCKED"
        assert report["stable_release"]["state"] == "BLOCKED"
        assert "Bearer" not in summary(report)

    def test_red_and_skipped_nightly_refuse_proof(self) -> None:
        self.gh.run["conclusion"] = "failure"
        assert audit(self.gh, self.gh.download)["latest_proven_nightly"]["state"] == "BLOCKED"
        assert not self.gh.downloads
        self.gh.run["conclusion"] = "success"
        self.gh.run["status"] = "queued"
        assert audit(self.gh, self.gh.download)["latest_proven_nightly"]["state"] == "BLOCKED"

    def test_missing_duplicate_or_mismatched_zip_refuses(self) -> None:
        saved = self.gh.artifacts[1]
        self.gh.artifacts.pop()
        assert audit(self.gh, self.gh.download)["latest_proven_nightly"]["state"] == "BLOCKED"
        self.gh.artifacts += [saved, saved]
        assert audit(self.gh, self.gh.download)["latest_proven_nightly"]["state"] == "BLOCKED"
        self.gh.artifacts.pop()
        self.gh.artifacts[0]["digest"] = "sha256:" + "0" * 64
        assert audit(self.gh, self.gh.download)["latest_proven_nightly"]["state"] == "BLOCKED"

    def test_concurrent_rerun_does_not_preserve_old_green(self) -> None:
        original = self.gh.download

        def raced(identifier: int) -> bytes:
            blob = original(identifier)
            if identifier == 101:
                self.gh.retried = True
            return blob

        assert audit(self.gh, raced)["latest_proven_nightly"]["state"] == "BLOCKED"

    def test_api_and_download_outages_do_not_pass(self) -> None:
        def outage(_identifier: int) -> bytes:
            raise OSError("auth unavailable")

        result = audit(self.gh, outage)
        assert result["latest_proven_nightly"]["state"] == "BLOCKED"
        assert "auth unavailable" not in summary(result)

    def test_signed_redirect_never_forwards_bearer(self) -> None:
        request = urllib.request.Request(
            "https://api.github.com/repos/a/b/actions/artifacts/1/zip",
            headers={"Authorization": "Bearer fake-secret"},
        )
        redirect = _PrivateRedirect()
        next_request = redirect.redirect_request(
            request, None, 302, "Found", {}, "https://signed.example.test/zip"
        )
        assert next_request is not None
        assert next_request.get_header("Authorization") is None
        with pytest.raises(ValueError, match="insecure artifact redirect"):
            redirect.redirect_request(
                request, None, 302, "Found", {}, "http://unsafe.example.test/zip"
            )


if __name__ == "__main__":
    unittest.main()
