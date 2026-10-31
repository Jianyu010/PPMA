"""Zero-network cross-run Actions metrics provenance and import tests (#1287)."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import patch

import pytest

from scripts import ci_regression_actions as actions
from scripts.ci_regression_actions import collect
from scripts.ci_regression_metrics import (
    MetricsError,
    _digest,
    _envelope,
    _history_lock,
    _identity,
    _write_once,
    compare,
    extract,
    ingest,
)

SHA = "a" * 40
HASH = "b" * 64


def synthetic_run(number: int, *, sha: str = SHA) -> dict[str, Any]:
    """Synthetic contract fixture, explicitly not a real scenario observation."""
    return {
        "schema_version": 1,
        "run_id": f"actions-{number}-1",
        "sha": sha,
        "started_at": f"2026-10-{number:02}T10:00:00Z",
        "finished_at": f"2026-10-{number:02}T11:00:00Z",
        "platform": "linux",
        "backend": "fake",
        "agent": "fake",
        "model": "fixture-model",
        "judge": {"model": None, "rubric_version": None},
        "environment": {
            "id": "synthetic-linux-profile",
            "os_version": "linux-test",
            "architecture": "x86_64",
            "runner_class": "fake-runner",
        },
        "cost_model": None,
        "verdict": "PASS",
        "scenarios": [
            {
                "id": "core-confidence",
                "verdict": "PASS",
                "cases": [
                    {
                        "id": "respond-once",
                        "case_hash": HASH,
                        "status": "active",
                        "verdict": "PASS",
                        "attempts": [
                            {
                                "repeat": repeat,
                                "verdict": "PASS",
                                "metrics": {
                                    "model_calls": 1,
                                    "input_tokens": 100,
                                    "output_tokens": 20,
                                    "wall_seconds": 1.5,
                                },
                            }
                            for repeat in (1, 2, 3)
                        ],
                    }
                ],
            }
        ],
    }


def zip_members(members: dict[str, bytes]) -> bytes:
    """Create an in-memory synthetic Actions artifact."""
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, payload in members.items():
            archive.writestr(name, payload)
    return buffer.getvalue()


def record_member(number: int) -> tuple[str, bytes]:
    """Produce a canonical portable record with its identity-derived filename."""
    record = extract(synthetic_run(number), SHA)[0]
    return (
        f"records/{_identity(record)}.json",
        json.dumps(_envelope(record), sort_keys=True).encode(),
    )


class FakeGitHub:
    """Only authenticated run and artifact API responses; no real network."""

    def __init__(self, number: int, archive: bytes) -> None:
        self.run: dict[str, Any] = {
            "id": number,
            "head_sha": SHA,
            "head_branch": "main",
            "path": ".github/workflows/nightly.yml",
            "event": "workflow_dispatch",
            "status": "completed",
            "conclusion": "success",
            "run_attempt": 1,
        }
        self.items: list[dict[str, Any]] = [
            {
                "id": 500 + number,
                "name": f"regression-metrics-{number}-1",
                "expired": False,
                "digest": "sha256:" + hashlib.sha256(archive).hexdigest(),
                "workflow_run": {"id": number, "head_sha": SHA, "head_branch": "main"},
            }
        ]
        self.calls = 0
        self.rerun = False
        self.rerun_after_call = 1
        self.ancestry = "ahead"

    def call(self, method: str, path: str) -> dict[str, Any]:
        assert method == "GET"
        if path == f"/compare/{SHA}...main?per_page=1":
            return {"status": self.ancestry}
        assert path == f"/actions/runs/{self.run['id']}"
        self.calls += 1
        answer = deepcopy(self.run)
        if self.rerun and self.calls > self.rerun_after_call:
            answer["run_attempt"] = 2
        return answer

    def pages(self, path: str, *, key: str, limit: int) -> list[dict[str, Any]]:
        assert path == f"/actions/runs/{self.run['id']}/artifacts"
        assert key == "artifacts"
        assert limit > 0
        return deepcopy(self.items)


class TestActionsMetricsImport(unittest.TestCase):
    """All evidence is synthetic, and the network boundary is a fake object."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.history = Path(temp.name) / "portable-history"

    def _fixture(self, number: int = 1) -> tuple[FakeGitHub, bytes]:
        name, payload = record_member(number)
        archive = zip_members({name: payload})
        return FakeGitHub(number, archive), archive

    def _collect(self, number: int, gh: FakeGitHub, archive: bytes) -> dict[str, Any]:
        return collect(
            gh,
            lambda artifact_id: archive,
            run_id=number,
            expected_sha=SHA,
            history=self.history,
        )

    def test_authenticated_two_runner_import_is_deduplicated_and_redacted(self) -> None:
        gh, archive = self._fixture()
        first = self._collect(1, gh, archive)
        second = self._collect(1, FakeGitHub(1, archive), archive)
        assert (first["inserted"], second["duplicate"]) == (1, 1)
        files = list((self.history / "records").glob("*.json"))
        assert len(files) == 1
        assert "prompt" not in files[0].read_text()
        assert first["mode"] == "advisory"

    def test_five_distinct_authenticated_runs_feed_comparable_baseline(self) -> None:
        for number in range(1, 6):
            gh, archive = self._fixture(number)
            assert self._collect(number, gh, archive)["inserted"] == 1
        candidate = extract(synthetic_run(6), SHA)[0]
        report = compare(self.history, candidate)
        assert report["baseline_count"] == 5
        assert report["metrics"]["input_tokens"]["baseline"]["median"] == 100
        assert report["policy"].startswith("ADVISORY")

    def test_wrong_sha_workflow_or_expired_artifact_never_writes(self) -> None:
        for mutation in ("sha", "workflow", "expired", "digest", "origin", "ancestry"):
            with self.subTest(mutation=mutation):
                gh, archive = self._fixture()
                if mutation == "sha":
                    gh.run["head_sha"] = "c" * 40
                elif mutation == "workflow":
                    gh.run["path"] = ".github/workflows/untrusted.yml"
                elif mutation == "expired":
                    gh.items[0]["expired"] = True
                elif mutation == "digest":
                    gh.items[0]["digest"] = "sha256:" + "0" * 64
                elif mutation == "origin":
                    gh.items[0]["workflow_run"]["head_sha"] = "c" * 40
                else:
                    gh.ancestry = "behind"
                with pytest.raises(MetricsError):
                    self._collect(1, gh, archive)
                assert not (self.history / "records").exists()

    def test_rerun_attempt_race_blocks_before_publishing(self) -> None:
        gh, archive = self._fixture()
        gh.rerun = True
        with pytest.raises(MetricsError, match="raced"):
            self._collect(1, gh, archive)
        assert not (self.history / "records").exists()

    def test_missing_or_ambiguous_artifact_is_blocked(self) -> None:
        for duplicate in (False, True):
            gh, archive = self._fixture()
            gh.items = gh.items + gh.items if duplicate else []
            with pytest.raises(MetricsError):
                self._collect(1, gh, archive)
        assert not (self.history / "records").exists()

    def test_zip_traversal_and_private_member_fail_before_any_write(self) -> None:
        name, payload = record_member(1)
        for malicious in ("../secret.json", "records/../private.json", "prompt.txt"):
            with self.subTest(malicious=malicious):
                archive = zip_members({name: payload, malicious: b"private"})
                with pytest.raises(MetricsError):
                    self._collect(1, FakeGitHub(1, archive), archive)
        assert not (self.history / "records").exists()

    def test_rehashed_forged_record_is_not_accepted_as_provenance(self) -> None:
        name, payload = record_member(1)
        envelope = json.loads(payload)
        envelope["record"]["samples"]["input_tokens"] = [900, 900, 900]
        envelope["digest"] = _digest(envelope["record"])
        archive = zip_members({name: json.dumps(envelope).encode()})
        with pytest.raises(MetricsError):
            self._collect(1, FakeGitHub(1, archive), archive)
        assert not (self.history / "records").exists()

    def test_actions_run_id_must_bind_every_record(self) -> None:
        record = extract(synthetic_run(1), SHA)[0]
        record["run_id"] = "unrelated-run"
        archive = zip_members(
            {f"records/{_identity(record)}.json": json.dumps(_envelope(record)).encode()}
        )
        with pytest.raises(MetricsError, match="not bound"):
            self._collect(1, FakeGitHub(1, archive), archive)
        assert not (self.history / "records").exists()

    def test_private_record_fields_cannot_be_published(self) -> None:
        name, payload = record_member(1)
        envelope = json.loads(payload)
        envelope["record"]["private_user_prompt"] = "private"
        envelope["digest"] = _digest(envelope["record"])
        archive = zip_members({name: json.dumps(envelope).encode()})
        with pytest.raises(MetricsError):
            self._collect(1, FakeGitHub(1, archive), archive)
        assert not (self.history / "records").exists()

    def test_second_record_io_failure_rolls_back_only_new_records(self) -> None:
        run = synthetic_run(1)
        other = deepcopy(run["scenarios"][0]["cases"][0])
        other["id"] = "respond-twice"
        run["scenarios"][0]["cases"].append(other)
        records = extract(run, SHA)
        members = {
            f"records/{_identity(record)}.json": json.dumps(_envelope(record)).encode()
            for record in records
        }
        archive = zip_members(members)
        gh = FakeGitHub(1, archive)
        original = _write_once
        count = 0

        def fail_second(path: Path, data: dict[str, Any]) -> bool:
            nonlocal count
            count += 1
            if count == 2:
                raise OSError("synthetic disk failure")
            return original(path, data)

        with (
            patch.object(actions, "_write_once", side_effect=fail_second),
            pytest.raises(MetricsError, match="unavailable"),
        ):
            self._collect(1, gh, archive)
        assert not list((self.history / "records").glob("*.json"))

    def test_rerun_after_publication_rolls_back_batch(self) -> None:
        gh, archive = self._fixture()
        gh.rerun = True
        gh.rerun_after_call = 2  # Initial run and preflight pass, post-publish fails.
        with pytest.raises(MetricsError, match="raced"):
            self._collect(1, gh, archive)
        assert gh.calls == 3
        assert not list((self.history / "records").glob("*.json"))

    def test_concurrent_import_cannot_pass_a_record_that_is_rolled_back(self) -> None:
        gh, archive = self._fixture()
        entered = Event()
        release = Event()
        second_started = Event()
        second_wrote = Event()
        original = _write_once
        first_call = True

        def fail_first_after_publish(path: Path, data: dict[str, Any]) -> bool:
            nonlocal first_call
            if first_call:
                first_call = False
                original(path, data)
                entered.set()
                assert release.wait(5), "synthetic first importer was not released"
                raise OSError("synthetic post-publish failure")
            second_wrote.set()
            return original(path, data)

        def second_import() -> dict[str, Any]:
            second_started.set()
            return self._collect(1, FakeGitHub(1, archive), archive)

        with (
            patch.object(actions, "_write_once", side_effect=fail_first_after_publish),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            first = pool.submit(self._collect, 1, gh, archive)
            assert entered.wait(5)
            second = pool.submit(second_import)
            try:
                assert second_started.wait(5)
                # The second importer must not reach a write or duplicate check
                # while the first has an uncommitted, rollback-eligible record.
                assert not second_wrote.wait(0.15)
            finally:
                release.set()
            with pytest.raises(MetricsError, match="unavailable"):
                first.result(timeout=5)
            result = second.result(timeout=5)

        assert second_wrote.is_set()
        assert result["inserted"] == 1
        assert result["duplicate"] == 0
        assert len(list((self.history / "records").glob("*.json"))) == 1
        assert not (self.history / ".import-incomplete").exists()

    def test_failed_unlink_continues_rollback_and_quarantines_baseline(self) -> None:
        run = synthetic_run(1)
        other = deepcopy(run["scenarios"][0]["cases"][0])
        other["id"] = "respond-twice"
        run["scenarios"][0]["cases"].append(other)
        records = extract(run, SHA)
        archive = zip_members(
            {
                f"records/{_identity(record)}.json": json.dumps(_envelope(record)).encode()
                for record in records
            }
        )
        gh = FakeGitHub(1, archive)
        gh.rerun = True
        gh.rerun_after_call = 2
        original_unlink = Path.unlink
        failures = 0

        def fail_one_record_unlink(path: Path, missing_ok: bool = False) -> None:
            nonlocal failures
            if path.parent == self.history / "records" and failures == 0:
                failures += 1
                raise OSError("synthetic permission error")
            original_unlink(path, missing_ok=missing_ok)

        with (
            patch.object(Path, "unlink", new=fail_one_record_unlink),
            pytest.raises(MetricsError, match="rollback incomplete") as error,
        ):
            self._collect(1, gh, archive)
        assert isinstance(error.value.__cause__, MetricsError)
        assert failures == 1
        assert len(list((self.history / "records").glob("*.json"))) == 1
        assert (self.history / ".import-incomplete").exists()
        assert not (self.history / ".import-lock").exists()
        with pytest.raises(MetricsError, match="incomplete import"):
            compare(self.history, extract(synthetic_run(2), SHA)[0])

    def test_existing_quarantine_marker_blocks_a_new_import(self) -> None:
        gh, archive = self._fixture()
        self.history.mkdir()
        (self.history / ".import-incomplete").touch()
        with pytest.raises(MetricsError, match="incomplete metric history import"):
            self._collect(1, gh, archive)
        assert not (self.history / "records").exists()

    def test_reader_waits_for_rollback_before_loading_baseline(self) -> None:
        gh, archive = self._fixture()
        gh.rerun = True
        gh.rerun_after_call = 2
        published = Event()
        release = Event()
        reader_finished = Event()
        original = _write_once

        def pause_after_publish(path: Path, data: dict[str, Any]) -> bool:
            inserted = original(path, data)
            published.set()
            assert release.wait(5), "synthetic writer was not released"
            return inserted

        def read_baseline() -> dict[str, Any]:
            try:
                return compare(self.history, extract(synthetic_run(2), SHA)[0])
            finally:
                reader_finished.set()

        with (
            patch.object(actions, "_write_once", side_effect=pause_after_publish),
            ThreadPoolExecutor(max_workers=2) as pool,
        ):
            writer = pool.submit(self._collect, 1, gh, archive)
            assert published.wait(5)
            reader = pool.submit(read_baseline)
            try:
                assert not reader_finished.wait(0.15)
            finally:
                release.set()
            with pytest.raises(MetricsError, match="raced"):
                writer.result(timeout=5)
            report = reader.result(timeout=5)

        assert report["baseline_count"] == 0
        assert not list((self.history / "records").glob("*.json"))
        assert not (self.history / ".import-incomplete").exists()

    def test_failed_publish_never_deletes_foreign_conflicting_record(self) -> None:
        gh, archive = self._fixture()
        original = _write_once

        def foreign_writer(path: Path, data: dict[str, Any]) -> bool:
            foreign = deepcopy(data)
            foreign["record"]["samples"]["input_tokens"] = [200.0] * 3
            foreign["record"]["medians"]["input_tokens"] = 200.0
            foreign["digest"] = _digest(foreign["record"])
            original(path, foreign)
            raise OSError("synthetic foreign writer collision")

        with (
            patch.object(actions, "_write_once", side_effect=foreign_writer),
            pytest.raises(MetricsError, match="unavailable"),
        ):
            self._collect(1, gh, archive)

        files = list((self.history / "records").glob("*.json"))
        assert len(files) == 1
        assert json.loads(files[0].read_text())["record"]["medians"]["input_tokens"] == 200
        assert not (self.history / ".import-incomplete").exists()

    def test_already_missing_rollback_record_is_not_quarantined(self) -> None:
        gh, archive = self._fixture()
        gh.rerun = True
        gh.rerun_after_call = 2
        original = _write_once

        def vanish_after_publish(path: Path, data: dict[str, Any]) -> bool:
            inserted = original(path, data)
            path.unlink()
            return inserted

        with (
            patch.object(actions, "_write_once", side_effect=vanish_after_publish),
            pytest.raises(MetricsError, match="raced"),
        ):
            self._collect(1, gh, archive)

        assert not (self.history / ".import-incomplete").exists()
        assert not list((self.history / "records").glob("*.json"))
        assert compare(self.history, extract(synthetic_run(2), SHA)[0])["state"] == "NO_BASELINE"

    def test_missing_cli_credentials_is_bounded_blocked_not_traceback(self) -> None:
        argv = [
            "ci_regression_actions.py",
            "--run-id",
            "1",
            "--expected-sha",
            SHA,
            "--history",
            str(self.history),
        ]
        stderr = io.StringIO()
        with (
            patch.dict(os.environ, {}, clear=True),
            patch.object(sys, "argv", argv),
            patch.object(sys, "stderr", stderr),
            pytest.raises(SystemExit) as error,
        ):
            actions.main()
        assert error.value.code == 1
        assert stderr.getvalue().startswith("BLOCKED: GITHUB_REPOSITORY")
        assert "Traceback" not in stderr.getvalue()

    def test_cli_surfaces_lock_cleanup_note_without_traceback(self) -> None:
        # Reproduce the actual nested cause: collect wraps an OSError that
        # received the release diagnostic from the history context manager.
        with (
            patch.object(Path, "rmdir", side_effect=PermissionError("synthetic release")),
            pytest.raises(PermissionError) as original,
            _history_lock(self.history),
        ):
            raise PermissionError("synthetic marker write")
        failure = MetricsError("authenticated artifact rejected")
        failure.__cause__ = original.value
        stderr = io.StringIO()
        with (
            patch.dict(
                os.environ,
                {"GITHUB_REPOSITORY": "synthetic/repo", "GITHUB_TOKEN": "fake-token"},
            ),
            patch.object(
                sys,
                "argv",
                [
                    "ci_regression_actions.py",
                    "--run-id",
                    "1",
                    "--expected-sha",
                    SHA,
                    "--history",
                    str(self.history),
                ],
            ),
            patch.object(sys, "stderr", stderr),
            patch.object(actions, "collect", side_effect=failure),
            pytest.raises(SystemExit) as caught,
        ):
            actions.main()
        assert caught.value.code == 1
        output = stderr.getvalue()
        assert "BLOCKED: authenticated artifact rejected" in output
        assert "metric history lock release failed" in output
        assert "inspect the lock before retrying" in output
        assert "Traceback" not in output


class TestTrustedMetricLanes(unittest.TestCase):
    """#1287: the Weekly lane is retrievable, but only when the caller names it."""

    def setUp(self) -> None:
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.history = Path(temp.name) / "portable-history"
        name, payload = record_member(1)
        self.archive = zip_members({name: payload})

    def test_the_weekly_lane_is_refused_until_the_caller_names_it(self) -> None:
        gh = FakeGitHub(1, self.archive)
        gh.run["path"] = ".github/workflows/cadence-evidence.yml"
        with pytest.raises(MetricsError):
            collect(
                gh,
                lambda artifact_id: self.archive,
                run_id=1,
                expected_sha=SHA,
                history=self.history,
            )
        accepted = collect(
            gh,
            lambda artifact_id: self.archive,
            run_id=1,
            expected_sha=SHA,
            history=self.history,
            workflow=".github/workflows/cadence-evidence.yml",
        )
        assert accepted["inserted"] == 1

    def test_an_arbitrary_workflow_path_is_never_trusted(self) -> None:
        gh = FakeGitHub(1, self.archive)
        gh.run["path"] = ".github/workflows/other.yml"
        with pytest.raises(MetricsError):
            collect(
                gh,
                lambda artifact_id: self.archive,
                run_id=1,
                expected_sha=SHA,
                history=self.history,
                workflow=".github/workflows/other.yml",
            )

    def test_two_authenticated_lanes_cannot_share_a_history(self) -> None:
        weekly = FakeGitHub(1, self.archive)
        weekly.run["path"] = ".github/workflows/cadence-evidence.yml"
        first = collect(
            weekly,
            lambda artifact_id: self.archive,
            run_id=1,
            expected_sha=SHA,
            history=self.history,
            workflow=".github/workflows/cadence-evidence.yml",
        )
        assert first["workflow"] == ".github/workflows/cadence-evidence.yml"
        assert first["inserted"] == 1
        assert json.loads((self.history / ".actions-workflow.json").read_text()) == {
            "workflow": ".github/workflows/cadence-evidence.yml"
        }

        name, payload = record_member(2)
        nightly_archive = zip_members({name: payload})
        nightly = FakeGitHub(2, nightly_archive)
        with pytest.raises(MetricsError, match="workflow mismatch"):
            collect(
                nightly,
                lambda artifact_id: nightly_archive,
                run_id=2,
                expected_sha=SHA,
                history=self.history,
            )
        assert len(list((self.history / "records").glob("*.json"))) == 1
        repeated_weekly = FakeGitHub(1, self.archive)
        repeated_weekly.run["path"] = ".github/workflows/cadence-evidence.yml"
        assert (
            collect(
                repeated_weekly,
                lambda artifact_id: self.archive,
                run_id=1,
                expected_sha=SHA,
                history=self.history,
                workflow=".github/workflows/cadence-evidence.yml",
            )["duplicate"]
            == 1
        )

    def test_unmarked_legacy_history_cannot_be_silently_adopted(self) -> None:
        name, payload = record_member(1)
        self.history.joinpath(name).parent.mkdir(parents=True)
        self.history.joinpath(name).write_bytes(payload)
        with pytest.raises(MetricsError, match="unmarked metric history"):
            collect(
                FakeGitHub(1, self.archive),
                lambda artifact_id: self.archive,
                run_id=1,
                expected_sha=SHA,
                history=self.history,
            )
        assert not (self.history / ".actions-workflow.json").exists()

    def test_tampered_or_symlinked_lane_marker_is_refused(self) -> None:
        self.history.mkdir()
        marker = self.history / ".actions-workflow.json"
        marker.write_text('{"workflow":".github/workflows/untrusted.yml"}')
        with pytest.raises(MetricsError, match="workflow mismatch"):
            collect(
                FakeGitHub(1, self.archive),
                lambda artifact_id: self.archive,
                run_id=1,
                expected_sha=SHA,
                history=self.history,
            )
        marker.unlink()
        try:
            marker.symlink_to(self.history / "elsewhere")
        except (OSError, NotImplementedError):
            return  # Filesystem cannot create symlinks; mismatch was tested.
        with pytest.raises(MetricsError, match="unsafe metric history"):
            collect(
                FakeGitHub(1, self.archive),
                lambda artifact_id: self.archive,
                run_id=1,
                expected_sha=SHA,
                history=self.history,
            )

    def test_failed_actions_rerun_leaves_no_lane_marker(self) -> None:
        gh = FakeGitHub(1, self.archive)
        gh.rerun = True
        gh.rerun_after_call = 2
        with pytest.raises(MetricsError, match="raced"):
            collect(
                gh,
                lambda artifact_id: self.archive,
                run_id=1,
                expected_sha=SHA,
                history=self.history,
            )
        assert not (self.history / ".actions-workflow.json").exists()
        assert not list((self.history / "records").glob("*.json"))

    def test_offline_ingest_cannot_poison_an_authenticated_lane(self) -> None:
        collect(
            FakeGitHub(1, self.archive),
            lambda artifact_id: self.archive,
            run_id=1,
            expected_sha=SHA,
            history=self.history,
        )
        run_file = self.history.parent / "offline-run.json"
        run_file.write_text(json.dumps(synthetic_run(2)))
        with pytest.raises(MetricsError, match="offline ingest cannot modify"):
            ingest(self.history, run_file, SHA)
        assert len(list((self.history / "records").glob("*.json"))) == 1

    def test_lane_marker_publish_failure_rolls_back_all_records(self) -> None:
        original = _write_once

        def fail_after_marker_link(path: Path, data: dict[str, Any]) -> bool:
            result = original(path, data)
            if path.name == ".actions-workflow.json":
                raise OSError("synthetic marker fsync failure")
            return result

        with (
            patch.object(actions, "_write_once", side_effect=fail_after_marker_link),
            pytest.raises(MetricsError, match="unavailable"),
        ):
            collect(
                FakeGitHub(1, self.archive),
                lambda artifact_id: self.archive,
                run_id=1,
                expected_sha=SHA,
                history=self.history,
            )
        assert not list((self.history / "records").glob("*.json"))
        assert not (self.history / ".actions-workflow.json").exists()
        assert not (self.history / ".import-incomplete").exists()
