"""Offline, zero-network trust-boundary regression tests for #1284 Actions receipts."""

from __future__ import annotations

import hashlib
import importlib.util
import io
import socket
import struct
import sys
import unittest
import warnings
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import yaml  # type: ignore[import-untyped]

from scripts import ci_cadence_actions
from scripts.ci_cadence_actions import artifact_from_actions, nightly_from_actions

_LZMA_ERROR: type[Exception] | None = None
try:
    from lzma import LZMAError
except ImportError:
    pass
else:
    _LZMA_ERROR = LZMAError

_ZLIB_ERROR: type[Exception] | None = None
try:
    from zlib import error as ZlibError
except ImportError:
    pass
else:
    _ZLIB_ERROR = ZlibError

A = "a" * 40
B = "b" * 40
RUN = 12
LIVE_DISPLAY_NAME = "Live model (synthetic inputs, real engine)"


def _assert_live_workflow_contract(source: str) -> None:
    """Read the actual YAML semantics, not the formatting of a job-name line."""
    parsed = yaml.safe_load(source)
    assert isinstance(parsed, dict)
    jobs = parsed.get("jobs")
    assert isinstance(jobs, dict)
    live = jobs.get("live")
    assert isinstance(live, dict)
    assert live.get("name") == ci_cadence_actions._REQUIRED_JOBS["live"]
    steps = live.get("steps")
    assert isinstance(steps, list)
    proof_name = ci_cadence_actions._PROOF_STEPS["live"]
    proof_steps = [step for step in steps if isinstance(step, dict) and step.get("id") == "live"]
    assert len(proof_steps) == 1
    assert proof_steps[0].get("name") == proof_name
    assert sum(isinstance(step, dict) and step.get("name") == proof_name for step in steps) == 1


def job(name: str, step: str | None = None, state: str = "success") -> dict[str, Any]:
    return {
        "name": name,
        "run_id": RUN,
        "run_attempt": 2,
        "status": "completed",
        "conclusion": "success",
        "steps": [{"name": step, "status": "completed", "conclusion": state}] if step else [],
    }


class FakeGitHub:
    def __init__(self) -> None:
        self.run: dict[str, Any] = {
            "id": RUN,
            "path": ".github/workflows/nightly.yml",
            "event": "workflow_dispatch",
            "head_branch": "main",
            "head_sha": A,
            "run_attempt": 2,
            "status": "completed",
            "conclusion": "success",
            "updated_at": "2026-10-25T07:57:55Z",
        }
        self.compare: dict[str, str] = {"status": "ahead"}
        self.jobs = [
            job("check / check"),
            job("soak", "Soak night (make soak)"),
            job(LIVE_DISPLAY_NAME, "Live tests (make live)"),
        ]
        self.artifacts: list[dict[str, Any]] = []
        self.fail = False

    def call(self, method: str, path: str) -> dict[str, Any]:
        if self.fail:
            raise OSError("offline API outage")
        assert method == "GET"
        return self.compare if path.startswith("/compare/") else self.run

    def pages(self, path: str, *, key: str, limit: int) -> list[dict[str, Any]]:
        if self.fail:
            raise OSError("offline API outage")
        if key == "jobs":
            assert path == "/actions/runs/12/attempts/2/jobs"
            return self.jobs
        assert key == "artifacts"
        return self.artifacts


def zipped(name: str = "summary.json") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as archive:
        archive.writestr(name, '{"state":"PASS","synthetic":true}')
    return buf.getvalue()


def zip_members(entries: list[tuple[str, bytes]]) -> bytes:
    """Create synthetic ZIPs, including ambiguous duplicate member names."""
    buf = io.BytesIO()
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", UserWarning)
        with zipfile.ZipFile(buf, "w") as archive:
            for name, content in entries:
                archive.writestr(name, content)
    return buf.getvalue()


class ActionsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.gh = FakeGitHub()

    def test_final_refresh_attempt_identity_is_strict_integer(self) -> None:
        run = dict(self.gh.run, run_attempt=1)
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network")):
            assert ci_cadence_actions._completed_nightly_identity(run, run_id=RUN, attempt=1, sha=A)
            for invalid in (True, 1.0, "1", None):
                with self.subTest(attempt=invalid):
                    run["run_attempt"] = invalid
                    assert not ci_cadence_actions._completed_nightly_identity(
                        run, run_id=RUN, attempt=1, sha=A
                    )

    def test_exact_green_nightly(self) -> None:
        assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "PASS"
        assert nightly_from_actions(self.gh, run_id=RUN, sha=A, attempt=2).state == "PASS"

    def test_live_display_name_tracks_nightly_workflow(self) -> None:
        """Actions reports the parsed job name and exact proof-step name."""
        workflow = Path(__file__).resolve().parents[2] / ".github/workflows/nightly.yml"
        _assert_live_workflow_contract(workflow.read_text(encoding="utf-8"))
        assert self.gh.jobs[2]["name"] == ci_cadence_actions._REQUIRED_JOBS["live"]
        assert self.gh.jobs[2]["steps"][0]["name"] == ci_cadence_actions._PROOF_STEPS["live"]

    def test_live_contract_accepts_equivalent_yaml_layouts(self) -> None:
        """Quotes, comments, reordering and CRLF must not break an unchanged contract."""
        base = (
            "jobs:\n  live:\n"
            f"    name: {LIVE_DISPLAY_NAME}\n"
            "    steps:\n      - id: live\n        name: Live tests (make live)\n"
        )
        quoted = base.replace(
            f"name: {LIVE_DISPLAY_NAME}", f'name: "{LIVE_DISPLAY_NAME}"  # note'
        )
        reordered = (
            "jobs:\n  live:\n    needs: soak\n"
            "    steps:\n      - name: 'Live tests (make live)'\n        id: live\n"
            f"    name: {LIVE_DISPLAY_NAME}\n"
        )
        for source in (base, quoted, reordered, base.replace("\n", "\r\n")):
            with self.subTest(source=source):
                _assert_live_workflow_contract(source)

    def test_live_contract_rejects_missing_renamed_or_duplicate_proof(self) -> None:
        """A changed proof step or display name must fail closed."""
        base = (
            "jobs:\n  live:\n"
            f"    name: {LIVE_DISPLAY_NAME}\n"
            "    steps:\n      - id: live\n        name: Live tests (make live)\n"
        )
        for source in (
            base.replace("id: live", "id: other"),
            base.replace("Live tests (make live)", "Renamed proof"),
            base.replace(LIVE_DISPLAY_NAME, "Renamed job"),
            base + "      - id: live\n        name: Live tests (make live)\n",
            base + "      - id: other\n        name: Live tests (make live)\n",
        ):
            with self.subTest(source=source), pytest.raises(AssertionError):
                _assert_live_workflow_contract(source)

    def test_legacy_live_job_id_is_not_an_accepted_display_name(self) -> None:
        """A renamed job must not silently pass under its old ID."""
        self.gh.jobs[2]["name"] = "live"
        assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "BLOCKED"

    def test_expected_attempt_must_be_the_latest_one(self) -> None:
        for attempt in (1, 3, True, 0, -1):
            with self.subTest(attempt=attempt):
                decision = nightly_from_actions(self.gh, run_id=RUN, sha=A, attempt=attempt)
                assert decision.state == "BLOCKED"

    def test_wrong_sha_and_workflow_refuse(self) -> None:
        assert nightly_from_actions(self.gh, run_id=RUN, sha=B).state == "STALE"
        self.gh.run["path"] = ".github/workflows/ci.yml"
        assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "BLOCKED"

    def test_pending_red_and_skipped_proof_never_pass(self) -> None:
        self.gh.run["status"] = "in_progress"
        assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "BLOCKED"
        self.gh.run.update(status="completed", conclusion="failure")
        assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "FAIL"
        self.gh.run["conclusion"] = "success"
        self.gh.jobs[1]["steps"][0]["conclusion"] = "skipped"
        assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "BLOCKED"

    def test_missing_duplicate_and_attempt_mismatch(self) -> None:
        self.gh.jobs.pop()
        assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "BLOCKED"
        self.gh.jobs.append(job(LIVE_DISPLAY_NAME, "Live tests (make live)"))
        self.gh.jobs.append(job(LIVE_DISPLAY_NAME, "Live tests (make live)"))
        assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "BLOCKED"
        self.gh.jobs.pop()
        self.gh.jobs[1]["run_attempt"] = 1
        assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "BLOCKED"

    def test_ancestry_and_identity(self) -> None:
        self.gh.compare["status"] = "diverged"
        assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "STALE"
        self.gh.compare["status"] = "ahead"
        self.gh.run["run_attempt"] = True
        assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "BLOCKED"
        assert nightly_from_actions(self.gh, run_id=True, sha=A).state == "BLOCKED"

    def test_rerun_race_refuses_old_success(self) -> None:
        original = self.gh.call
        count = 0

        def race(method: str, path: str) -> dict[str, Any]:
            nonlocal count
            result = original(method, path)
            if path == f"/actions/runs/{RUN}":
                count += 1
                if count == 2:
                    return {**result, "run_attempt": 3, "status": "in_progress"}
            return result

        with patch.object(self.gh, "call", side_effect=race):
            assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "BLOCKED"

    def test_nightly_final_identity_drift_blocks(self) -> None:
        """A green run/attempt with changed SHA, event or branch is not proof."""
        for key, value in (
            ("id", RUN + 1),
            ("head_sha", B),
            ("head_branch", "other"),
            ("event", "push"),
            ("path", ".github/workflows/ci.yml"),
        ):
            with self.subTest(field=key):
                self.gh = FakeGitHub()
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
                    if path == f"/actions/runs/{RUN}":
                        reads += 1
                        if reads == 2:
                            return {**response, _key: _value}
                    return response

                with (
                    patch.object(self.gh, "call", side_effect=changed),
                    patch.object(
                        socket.socket, "connect", side_effect=AssertionError("network forbidden")
                    ),
                ):
                    assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "BLOCKED"
                assert reads == 2

    def test_artifact_final_identity_drift_blocks(self) -> None:
        """A ZIP digest cannot outvote a changed server run identity."""
        for key, value in (
            ("id", RUN + 1),
            ("head_sha", B),
            ("head_branch", "other"),
            ("event", "push"),
            ("path", ".github/workflows/ci.yml"),
        ):
            with self.subTest(field=key):
                self.gh = FakeGitHub()
                blob = zipped()
                self.register_artifact(blob)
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
                    if path == f"/actions/runs/{RUN}":
                        reads += 1
                        if reads == 2:
                            return {**response, _key: _value}
                    return response

                with (
                    patch.object(self.gh, "call", side_effect=changed),
                    patch.object(
                        socket.socket, "connect", side_effect=AssertionError("network forbidden")
                    ),
                ):
                    assert self.assess_artifact(blob) == "BLOCKED"
                assert reads == 2

    def test_api_outage_fail_closed(self) -> None:
        self.gh.fail = True
        assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "BLOCKED"

    def assess_artifact(self, blob: bytes) -> str:
        return artifact_from_actions(
            self.gh,
            run_id=RUN,
            attempt=2,
            sha=A,
            name="soak-12-2",
            archive=blob,
        ).state

    def test_artifact_bytes_digest_and_provenance(self) -> None:
        blob = zipped()
        self.gh.artifacts = [
            {
                "id": 99,
                "name": "soak-12-2",
                "expired": False,
                "digest": "sha256:" + hashlib.sha256(blob).hexdigest(),
                "workflow_run": {"id": RUN, "head_sha": A, "head_branch": "main"},
            }
        ]
        assert self.assess_artifact(blob) == "PASS"
        assert self.assess_artifact(blob + b"x") == "BLOCKED"
        self.gh.artifacts[0]["workflow_run"]["head_sha"] = B
        assert self.assess_artifact(blob) == "BLOCKED"

    def test_missing_duplicate_expired_and_unsafe_zip(self) -> None:
        blob = zipped("../escape")
        item = {
            "id": 99,
            "name": "soak-12-2",
            "expired": False,
            "digest": "sha256:" + hashlib.sha256(blob).hexdigest(),
            "workflow_run": {"id": RUN, "head_sha": A, "head_branch": "main"},
        }
        assert self.assess_artifact(blob) == "BLOCKED"
        self.gh.artifacts = [item]
        assert self.assess_artifact(blob) == "BLOCKED"
        self.gh.artifacts.append(item.copy())
        assert self.assess_artifact(blob) == "BLOCKED"
        self.gh.artifacts.pop()
        self.gh.artifacts[0]["expired"] = True
        assert self.assess_artifact(blob) == "BLOCKED"

    def register_artifact(self, blob: bytes) -> None:
        """Only synthetic test bytes; metadata is intentionally mocked."""
        self.gh.artifacts = [
            {
                "id": 99,
                "name": "soak-12-2",
                "expired": False,
                "digest": "sha256:" + hashlib.sha256(blob).hexdigest(),
                "workflow_run": {"id": RUN, "head_sha": A, "head_branch": "main"},
            }
        ]

    def test_all_empty_and_malformed_zip_fail_closed(self) -> None:
        for blob in (zip_members([("summary.json", b"")]), b"not a ZIP"):
            with self.subTest(blob=blob[:12]):
                self.register_artifact(blob)
                assert self.assess_artifact(blob) == "BLOCKED"

    def test_windows_and_nonportable_member_paths_fail_closed(self) -> None:
        names = (
            r"C:\Windows\file",
            "C:relative",
            r"\\host\share\file",
            r"dir\..\escape",
            "summary.json:stream",
            "trailing.",
            "trailing ",
        )
        for name in names:
            with self.subTest(name=name):
                blob = zip_members([(name, b"evidence")])
                self.register_artifact(blob)
                assert self.assess_artifact(blob) == "BLOCKED"

    def test_duplicate_and_normalized_member_aliases_fail_closed(self) -> None:
        variants = (
            [("summary.json", b"first"), ("summary.json", b"second")],
            [(r"dir\summary.json", b"first"), ("dir/summary.json", b"second")],
            [("SUMMARY.json", b"first"), ("summary.json", b"second")],
        )
        for entries in variants:
            with self.subTest(entries=entries):
                blob = zip_members(entries)
                self.register_artifact(blob)
                assert self.assess_artifact(blob) == "BLOCKED"

    def test_zip_reader_errors_become_blocked_decisions(self) -> None:
        blob = zipped()
        self.register_artifact(blob)
        errors: list[Exception] = [
            NotImplementedError("compression"),
            RuntimeError("encrypted"),
            struct.error("malformed header"),
            EOFError("short read"),
        ]
        if _LZMA_ERROR is not None:
            errors.append(_LZMA_ERROR("corrupt ZIP_LZMA compressed bytes"))
        if _ZLIB_ERROR is not None:
            errors.append(_ZLIB_ERROR("bad compressed bytes"))
        for error in errors:
            with (
                self.subTest(error=type(error).__name__),
                patch.object(zipfile.ZipFile, "open", side_effect=error),
            ):
                assert self.assess_artifact(blob) == "BLOCKED"

    def test_valid_zip_lzma_member_still_passes(self) -> None:
        if _LZMA_ERROR is None:
            self.skipTest("optional _lzma extension is unavailable")
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_LZMA) as archive:
            archive.writestr("proof/summary.json", b'{"synthetic":true}')
        blob = buf.getvalue()
        self.register_artifact(blob)
        assert self.assess_artifact(blob) == "PASS"

    def test_import_without_optional_lzma_still_verifies_stored_zip(self) -> None:
        # Re-execute the actual source while simulating a CPython build without _lzma.
        spec = importlib.util.spec_from_file_location(
            "_cadence_without_lzma", ci_cadence_actions.__file__
        )
        assert spec is not None
        assert spec.loader is not None
        isolated = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"lzma": None}):
            spec.loader.exec_module(isolated)
        assert isolated._LZMA_ERRORS == ()
        blob = zipped()
        self.register_artifact(blob)
        assert (
            isolated.artifact_from_actions(
                self.gh, run_id=RUN, attempt=2, sha=A, name="soak-12-2", archive=blob
            ).state
            == "PASS"
        )
        with patch.object(zipfile.ZipFile, "open", side_effect=RuntimeError("lzma unavailable")):
            assert (
                isolated.artifact_from_actions(
                    self.gh, run_id=RUN, attempt=2, sha=A, name="soak-12-2", archive=blob
                ).state
                == "BLOCKED"
            )

    def test_import_without_optional_zlib_still_verifies_stored_zip(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "_cadence_without_zlib", ci_cadence_actions.__file__
        )
        assert spec is not None
        assert spec.loader is not None
        isolated = importlib.util.module_from_spec(spec)
        with patch.dict(sys.modules, {"zlib": None}):
            spec.loader.exec_module(isolated)
        assert isolated._ZLIB_ERRORS == ()
        blob = zipped()
        self.register_artifact(blob)
        assert (
            isolated.artifact_from_actions(
                self.gh, run_id=RUN, attempt=2, sha=A, name="soak-12-2", archive=blob
            ).state
            == "PASS"
        )
        with patch.object(zipfile.ZipFile, "open", side_effect=RuntimeError("zlib unavailable")):
            assert (
                isolated.artifact_from_actions(
                    self.gh, run_id=RUN, attempt=2, sha=A, name="soak-12-2", archive=blob
                ).state
                == "BLOCKED"
            )

    def test_safe_nonempty_nested_artifact_still_passes(self) -> None:
        blob = zip_members(
            [("proof/summary.json", b'{"synthetic":true}'), ("proof/run.log", b"ok")]
        )
        self.register_artifact(blob)
        assert self.assess_artifact(blob) == "PASS"

    def test_zero_network(self) -> None:
        with patch.object(socket.socket, "connect", side_effect=AssertionError("network touched")):
            assert nightly_from_actions(self.gh, run_id=RUN, sha=A).state == "PASS"


if __name__ == "__main__":
    unittest.main()
