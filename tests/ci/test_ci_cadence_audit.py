"""No-network, fail-closed offline tests for the #1284 shadow evidence audit."""

from __future__ import annotations

import hashlib
import http.client
import io
import socket
import unittest
import urllib.request
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_cadence_actions import _REQUIRED_JOBS
from scripts.ci_cadence_audit import _PrivateRedirect, audit, summary

SHA = "a" * 40
# The audit authenticates a Nightly by the display name the Actions API reports, so this fixture
# must speak the same name; test_ci_cadence_actions.py ties that name back to nightly.yml (#1708).
LIVE_JOB = _REQUIRED_JOBS["live"]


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
                    (LIVE_JOB, "Live tests (make live)"),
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
        assert report["latest_observed"]["state"] == "PASS"
        assert report["latest_proven_nightly"]["sha"] == SHA
        assert self.gh.downloads == [100, 101]
        assert report["weekly_checkpoint"]["state"] == "BLOCKED"
        assert report["biweekly_candidate"]["state"] == "BLOCKED"
        assert report["stable_release"]["state"] == "BLOCKED"
        assert "Bearer" not in summary(report)

    def test_malformed_newest_run_cannot_be_hidden_by_older_green(self) -> None:
        """A malformed newest listing entry must never become an older PASS."""
        original_pages = self.gh.pages

        def malformed(path: str, key: str, limit: int) -> list[Any]:
            if key == "workflow_runs":
                return [None, self.gh.run]
            return original_pages(path, key=key, limit=limit)

        with (
            patch.object(self.gh, "pages", side_effect=malformed),
            patch.object(socket.socket, "connect", side_effect=AssertionError("network forbidden")),
        ):
            report = audit(self.gh, self.gh.download)
        assert report["latest_observed"]["state"] == "BLOCKED"
        assert report["latest_observed"]["reason"] == "invalid newest Nightly run record"
        assert report["latest_proven_nightly"]["state"] == "PASS"
        assert report["latest_proven_nightly"]["run_id"] == 12
        assert report["weekly_checkpoint"]["state"] == "BLOCKED"
        assert report["stable_release"]["state"] == "BLOCKED"

    def test_only_malformed_run_is_not_reported_as_no_run(self) -> None:
        original_pages = self.gh.pages

        def malformed(path: str, key: str, limit: int) -> list[Any]:
            if key == "workflow_runs":
                return [None]
            return original_pages(path, key=key, limit=limit)

        with patch.object(self.gh, "pages", side_effect=malformed):
            report = audit(self.gh, self.gh.download)
        assert report["latest_observed"]["state"] == "BLOCKED"
        assert report["latest_observed"]["reason"] == "invalid newest Nightly run record"
        assert report["latest_proven_nightly"]["state"] == "BLOCKED"
        assert self.gh.downloads == []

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
        incomplete = audit(self.gh, self.gh.download)
        assert incomplete["latest_proven_nightly"]["state"] == "BLOCKED"
        assert incomplete["latest_observed"]["state"] == "BLOCKED"
        assert "artifacts missing" in incomplete["latest_observed"]["reason"]
        assert "- Latest observed reason:" in summary(incomplete)
        assert "- Latest proven reason:" in summary(incomplete)
        self.gh.artifacts += [saved, saved]
        assert audit(self.gh, self.gh.download)["latest_proven_nightly"]["state"] == "BLOCKED"
        self.gh.artifacts.pop()
        self.gh.artifacts[0]["digest"] = "sha256:" + "0" * 64
        assert audit(self.gh, self.gh.download)["latest_proven_nightly"]["state"] == "BLOCKED"

    def test_summary_renders_each_stage_from_its_own_evidence(self) -> None:
        """A checkpoint or candidate the report carries must appear, with its SHA and tag."""
        report = audit(self.gh, self.gh.download)
        assert "- Weekly rollback checkpoint: BLOCKED — full Weekly lane not run" in summary(report)
        report["weekly_checkpoint"] = {
            "state": "PASS",
            "sha": SHA,
            "tag": "weekly-2026-10-27",
            "reason": "full Weekly suite PASS",
        }
        report["biweekly_candidate"] = {"state": "PASS", "sha": "b" * 40, "tag": "ppma-v0.2.0"}
        text = summary(report)
        assert (
            f"- Weekly rollback checkpoint: PASS (sha {SHA}, tag weekly-2026-10-27)"
            " — full Weekly suite PASS"
        ) in text
        assert f"- Tuesday candidate: PASS (sha {'b' * 40}, tag ppma-v0.2.0)" in text
        assert "- Friday stable release: BLOCKED — no release authorization" in text

    def test_summary_never_echoes_unexpected_fields_and_bounds_text(self) -> None:
        """Only a 40-hex SHA and a plain tag are printed; reason text stays one bounded line."""
        report = audit(self.gh, self.gh.download)
        report["stable_release"] = {
            "state": "PASS",
            "sha": "Authorization: Bearer SECRET",
            "tag": "bad tag`",
            "reason": "x" * 500 + "\n## injected",
        }
        text = summary(report)
        assert "SECRET" not in text
        assert "bad tag" not in text
        assert "## injected" not in text
        assert "Authorization" not in text
        assert max(len(line) for line in text.splitlines()) < 300

    def test_concurrent_rerun_does_not_preserve_old_green(self) -> None:
        original = self.gh.download

        def raced(identifier: int) -> bytes:
            blob = original(identifier)
            if identifier == 101:
                self.gh.retried = True
            return blob

        raced_report = audit(self.gh, raced)
        assert raced_report["latest_proven_nightly"]["state"] == "BLOCKED"
        assert raced_report["latest_observed"]["state"] == "BLOCKED"
        # artifact_from_actions itself rechecks the run after the ZIP download,
        # so this race fails during artifact proof, before audit's final refresh.
        assert "artifacts missing" in raced_report["latest_observed"]["reason"]

    def test_rerun_after_artifact_proof_blocks_final_refresh(self) -> None:
        """A rerun after the final ZIP check must still block the audit."""
        original_call = self.gh.call
        original_download = self.gh.download
        live_downloaded = False
        calls_after_live_download = 0

        def download(identifier: int) -> bytes:
            nonlocal live_downloaded
            blob = original_download(identifier)
            if identifier == 101:
                live_downloaded = True
            return blob

        def call(method: str, path: str) -> dict[str, Any]:
            nonlocal calls_after_live_download
            response = original_call(method, path)
            if live_downloaded and path == "/actions/runs/12":
                calls_after_live_download += 1
                if calls_after_live_download == 2:
                    self.gh.retried = True
            return response

        self.gh.call = call  # type: ignore[method-assign]  # per-test API fake
        report = audit(self.gh, download)
        assert calls_after_live_download == 3
        assert report["latest_proven_nightly"]["state"] == "BLOCKED"
        assert report["latest_observed"]["state"] == "BLOCKED"
        assert "rerun or state changed" in report["latest_observed"]["reason"]

    def test_final_audit_refresh_rejects_identity_drift(self) -> None:
        """An audit's last API refresh must still match the exact source run."""
        for key, value in (
            ("id", 13),
            ("head_sha", "b" * 40),
            ("head_branch", "develop"),
            ("event", "push"),
            ("path", ".github/workflows/ci.yml"),
        ):
            with self.subTest(field=key):
                self.gh = FakeGH()
                original = self.gh.call
                reads = 0

                def changed(
                    method: str,
                    path: str,
                    _original: Callable[[str, str], dict[str, Any]] = original,
                    _key: str = key,
                    _value: Any = value,
                ) -> dict[str, Any]:
                    nonlocal reads
                    response = _original(method, path)
                    if path == "/actions/runs/12":
                        reads += 1
                        if reads == 7:
                            return {**response, _key: _value}
                    return response

                with (
                    patch.object(self.gh, "call", side_effect=changed),
                    patch.object(
                        socket.socket, "connect", side_effect=AssertionError("network forbidden")
                    ),
                ):
                    report = audit(self.gh, self.gh.download)
                assert reads == 7
                assert report["latest_observed"]["state"] == "BLOCKED"
                assert report["latest_proven_nightly"]["state"] == "BLOCKED"
                assert report["stable_release"]["state"] == "BLOCKED"
                assert "rerun or state changed" in report["latest_observed"]["reason"]

    def test_api_and_download_outages_do_not_pass(self) -> None:
        def outage(_identifier: int) -> bytes:
            raise OSError("auth unavailable")

        result = audit(self.gh, outage)
        assert result["latest_proven_nightly"]["state"] == "BLOCKED"
        assert result["latest_observed"]["state"] == "BLOCKED"
        assert "OSError" in result["latest_observed"]["reason"]
        assert "auth unavailable" not in summary(result)
        assert "Nightly proof collection unavailable (OSError)" in summary(result)

    def two_runs(self) -> tuple[dict[str, Any], dict[str, Any]]:
        """Provide a second authenticated green run for fallback tests."""
        newest = self.gh.run
        older = {**newest, "id": 11, "head_sha": "b" * 40}
        original_call = self.gh.call
        original_pages = self.gh.pages
        older_artifacts = [
            {
                **item,
                "id": item["id"] + 100,
                "name": item["name"].replace("-12-", "-11-"),
                "workflow_run": {
                    "id": 11,
                    "head_sha": older["head_sha"],
                    "head_branch": "main",
                },
            }
            for item in self.gh.artifacts
        ]

        def call(method: str, path: str) -> dict[str, Any]:
            if path == "/actions/runs/11":
                return older
            return original_call(method, path)

        def pages(path: str, key: str, limit: int) -> list[dict[str, Any]]:
            if key == "workflow_runs":
                return [newest, older]
            if key == "artifacts" and path == "/actions/runs/11/artifacts":
                return older_artifacts
            if key == "jobs" and path == "/actions/runs/11/attempts/2/jobs":
                return [
                    {**job, "run_id": 11}
                    for job in original_pages(
                        "/actions/runs/12/attempts/2/jobs", key="jobs", limit=limit
                    )
                ]
            return original_pages(path, key=key, limit=limit)

        self.gh.call = call  # type: ignore[method-assign]  # per-test API fake
        self.gh.pages = pages  # type: ignore[method-assign]  # per-test API fake
        return newest, older

    def test_transient_newest_download_does_not_hide_older_proof(self) -> None:
        newest, older = self.two_runs()

        def download(identifier: int) -> bytes:
            if identifier == 100:
                raise OSError("synthetic 503")
            return self.gh.blob

        with patch.object(
            socket.socket, "connect", side_effect=AssertionError("network forbidden")
        ):
            report = audit(self.gh, download)
        assert report["latest_observed"]["run_id"] == newest["id"]
        assert report["latest_observed"]["state"] == "BLOCKED"
        assert "OSError" in report["latest_observed"]["reason"]
        assert "Latest observed reason:" in summary(report)
        assert report["latest_proven_nightly"]["state"] == "PASS"
        assert report["latest_proven_nightly"]["run_id"] == older["id"]
        assert report["weekly_checkpoint"]["state"] == "BLOCKED"

    def test_newest_http_exception_retains_observed_identity(self) -> None:
        newest, older = self.two_runs()
        original = self.gh.call

        def broken_call(method: str, path: str) -> dict[str, Any]:
            if path == "/actions/runs/12":
                raise http.client.IncompleteRead(b"partial", 2)
            return original(method, path)

        self.gh.call = broken_call  # type: ignore[method-assign]  # per-test API fake
        report = audit(self.gh, self.gh.download)
        assert report["latest_observed"]["state"] == "BLOCKED"
        assert report["latest_observed"]["run_id"] == newest["id"]
        assert "IncompleteRead" in report["latest_observed"]["reason"]
        assert report["latest_proven_nightly"]["run_id"] == older["id"]

    def test_expired_newest_artifact_skips_to_older_proof(self) -> None:
        _, older = self.two_runs()
        self.gh.artifacts[0]["expired"] = True
        report = audit(self.gh, self.gh.download)
        assert report["latest_proven_nightly"]["run_id"] == older["id"]
        assert report["latest_observed"]["state"] == "BLOCKED"
        assert "expired" in report["latest_observed"]["reason"]
        assert self.gh.downloads == [200, 201]

    def test_archive_exception_stays_redacted_and_falls_back(self) -> None:
        _, older = self.two_runs()

        def broken_archive(identifier: int) -> bytes:
            if identifier == 100:
                raise zipfile.BadZipFile("private artifact contents")
            return self.gh.blob

        report = audit(self.gh, broken_archive)
        assert report["latest_proven_nightly"]["run_id"] == older["id"]
        assert report["latest_observed"]["state"] == "BLOCKED"
        assert "private artifact contents" not in str(report)
        assert "private artifact contents" not in summary(report)

    def test_workflow_uses_trusted_import_root_and_no_token_argv(self) -> None:
        workflow = (
            Path(__file__).resolve().parents[2] / ".github" / "workflows" / "cadence-evidence.yml"
        ).read_text()
        assert 'cd "$RUNNER_TEMP/cadence"' in workflow
        assert "PYTHONSAFEPATH=1" in workflow
        assert "curl -fsSL --config -" in workflow
        assert '-H "Authorization: Bearer $GH_TOKEN"' not in workflow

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
        for location, expected in (
            ("/signed", "https://api.github.com/signed"),
            ("//cdn.example.test/signed", "https://cdn.example.test/signed"),
        ):
            redirected = redirect.redirect_request(request, None, 302, "Found", {}, location)
            assert redirected is not None
            assert redirected.full_url == expected
            assert redirected.get_header("Authorization") is None
        with pytest.raises(ValueError, match="insecure artifact redirect"):
            redirect.redirect_request(
                request, None, 302, "Found", {}, "http://unsafe.example.test/zip"
            )


if __name__ == "__main__":
    unittest.main()
