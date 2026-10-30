"""The upgrade test's checks (scripts/ci_upgrade.py, ADR-0021 Amendment 4 point 3, #527).

The end-to-end run installs two PPMA versions, so it runs in the release job, not here; these
are its pure decisions.
"""

from __future__ import annotations

import hashlib
import io
import json
import zipfile
from pathlib import Path
from typing import Any

import pytest

from scripts.ci_upgrade import (
    SETTLE_S,
    Result,
    Server,
    SpaceSnapshot,
    UpgradeError,
    database_sha256,
    event,
    kept_previous,
    missing,
    rollback_receipt,
    rollback_refusals,
    run,
    seeded_enough,
    snapshot,
    supersedes,
    ulid,
    version_key,
)


def _export(events: list[str], entries: list[str], files: int) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("manifest.json", json.dumps({"counts": {"files": files}}))
        archive.writestr(
            "ledger/events.jsonl",
            "".join(json.dumps({"message": {"id": e}}) + "\n" for e in events),
        )
        archive.writestr(
            "memory/entries.jsonl", "".join(json.dumps({"key": k}) + "\n" for k in entries)
        )
    return out.getvalue()


def test_snapshot_reads_the_identities_of_an_export() -> None:
    snap = snapshot(_export(["a", "b"], ["surface/entries/x"], 1))
    assert snap == SpaceSnapshot(frozenset({"a", "b"}), frozenset({"surface/entries/x"}), 1)


def test_an_export_without_entries_reads_as_none() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr("manifest.json", "{}")
    assert snapshot(out.getvalue()) == SpaceSnapshot(frozenset(), frozenset(), 0)


def test_missing_names_what_the_new_version_lost() -> None:
    before = SpaceSnapshot(frozenset({"a", "b"}), frozenset({"x"}), 1)
    grown = SpaceSnapshot(frozenset({"a", "b", "c"}), frozenset({"x", "y"}), 1)
    assert missing(before, grown) == []
    lost = SpaceSnapshot(frozenset({"a"}), frozenset(), 0)
    assert missing(before, lost) == ["1 of 2 events", "1 of 1 entries", "1 of 1 imported files"]


def test_a_thin_seed_proves_nothing() -> None:
    empty = SpaceSnapshot(frozenset(), frozenset(), 0)
    assert seeded_enough(empty, imported=True) == [
        "no events recorded",
        "the imported file is not held",
    ]
    assert seeded_enough(SpaceSnapshot(frozenset({"a"}), frozenset(), 0), imported=False) == []


def test_the_old_versions_copy_is_kept_beside_the_new_one() -> None:
    kept = {"current": "copy-2", "previous": {"copy": "copy-1", "ppma_version": "0.1.0"}}
    assert kept_previous(kept, "0.1.0", "0.2.0") == []
    assert kept_previous({"current": "copy-2", "previous": None}, "0.1.0", "0.2.0")
    assert kept_previous({"current": None}, "0.1.0", "0.1.0") == [
        "the backup directory has no current copy"
    ]
    assert kept_previous({"current": "copy-2", "previous": None}, "0.1.0", "0.1.0") == []


def test_the_first_release_skips_the_test() -> None:
    result = run("o/r", "t", None, "c" * 40, "0.1.0", api="http://unused.invalid")
    assert (result.ran, result.ok) == (False, True)
    assert result.evidence().startswith("Upgrade test: skipped.")


def test_evidence_lists_the_checks_and_folds_the_log() -> None:
    passed = Result(True, True, "Fine.", ["one", "two"]).evidence()
    assert passed == "Upgrade test: **passed**. Fine.\n- one\n- two"
    failed = Result(True, False, "Broke.", detail="log line").evidence()
    assert failed.startswith("Upgrade test: **failed**. Broke.")
    assert "<details><summary>Log</summary>" in failed
    assert "log line" in failed


def test_events_are_namespaced_app_events_with_ulids() -> None:
    message = event("me", "seeded", 0)
    assert message["kind"] == "event"
    assert message["type"] == "upgradecheck.seeded"
    assert len(message["id"]) == 26
    assert set(message["id"]) <= set("0123456789ABCDEFGHJKMNPQRSTVWXYZ")
    assert ulid() != ulid()


class _Answers(Server):
    """A ``Server`` whose every read answers one fixed 200 body, remembering its timeout."""

    def __init__(self, body: bytes) -> None:
        super().__init__(Path("/ppma"), Path("/data"), Path("/backup"), Path("/home"), Path("/log"))
        self._body = body
        self.timeouts: list[float] = []

    def call(
        self,
        method: str,
        path: str,
        body: bytes | None = None,
        ctype: str = "application/json",
        *,
        timeout: float = SETTLE_S + 30,
    ) -> tuple[int, bytes]:
        self.timeouts.append(timeout)
        return 200, self._body


def test_a_read_that_answers_an_object_is_returned() -> None:
    assert _Answers(b'{"state": "idle"}').get("/_local/status") == {"state": "idle"}


def test_a_read_passes_the_timeout_it_was_given() -> None:
    """A caller with little budget left bounds the read itself (#1908 F1)."""
    answers = _Answers(b'{"state": "idle"}')
    answers.get("/_local/status", timeout=2.5)
    assert answers.timeouts == [2.5]


def test_a_read_that_answers_no_object_is_an_upgrade_error() -> None:
    """A JSON ``null`` or array is a refused read, not a ``TypeError`` out of ``Server.get``.

    The install case's settle barrier polls this route, so a body it cannot use must reach the
    attempt as an error it records rather than a crash that loses its evidence (#1902 F1).
    """
    for body in (b"null", b"[]", b'"idle"', b"not json"):
        with pytest.raises(UpgradeError):
            _Answers(body).get("/_local/status")


# ---------------------------------------------------------------- rollback drill (#2049)

MANIFEST = {
    "format": 1,
    "ppma_version": "0.4.0",
    "schema": 2,
    "created_at": "2026-10-29T18:00:00+00:00",
    "spaces": ["me", "upgrade"],
    "fingerprint": "v1:e3",
    "database": {"path": "ppma.sqlite", "sha256": "ab" * 32},
    "files": {},
}


def _refusals(
    manifest: dict[str, Any] | None, sha: str | None = "ab" * 32, schema: int = 2
) -> list[str]:
    return rollback_refusals(
        manifest, database_sha256=sha, rollback_version="0.4.0", max_schema=schema
    )


def test_a_matching_checkpoint_rollback_is_not_refused() -> None:
    assert _refusals(MANIFEST) == []


def test_a_corrupt_checkpoint_is_refused() -> None:
    assert _refusals(None) == ["the checkpoint copy has no readable manifest.json"]
    broken = {**MANIFEST, "database": {"path": "ppma.sqlite", "sha256": "cd" * 32}}
    assert _refusals(broken) == ["the checkpoint database does not match its manifest's digest"]
    assert _refusals(MANIFEST, sha=None) == ["the checkpoint copy has no database file"]
    assert _refusals({"format": "soon"}) == ["the checkpoint manifest names no backup format"]
    assert _refusals({"format": 1}) == ["the checkpoint manifest names no storage schema"]


def test_a_newer_or_foreign_checkpoint_is_refused() -> None:
    """Never open a newer incompatible database in an old binary; a checkpoint a different
    PPMA made is a candidate mismatch, not a recovery point."""
    newer_format = {**MANIFEST, "format": 2}
    assert _refusals(newer_format) == ["backup format 2 is newer than this PPMA reads (1)"]
    newer_schema = {**MANIFEST, "schema": 3}
    assert _refusals(newer_schema) == [
        "storage schema 3 is newer than the rollback binary reads (2)"
    ]
    foreign = {**MANIFEST, "ppma_version": "0.5.0.dev1"}
    assert _refusals(foreign) == [
        "the checkpoint was made by PPMA '0.5.0.dev1', not the rollback binary's 0.4.0"
    ]
    undated = {key: value for key, value in MANIFEST.items() if key != "created_at"}
    assert _refusals(undated) == ["the checkpoint manifest names no recovery point (created_at)"]


def test_the_receipt_names_the_recovery_point_rows_and_limits() -> None:
    receipt = rollback_receipt(
        rollback_version="0.4.0",
        checkpoint="copy-1",
        manifest=MANIFEST,
        platform="linux",
        backend="openai-compat",
        agent="openai",
        model="pinned-model",
    )
    assert receipt["rollback_version"] == "0.4.0"
    assert receipt["checkpoint"] == "copy-1"
    assert receipt["recovery_point"] == "2026-10-29T18:00:00+00:00"
    assert receipt["schema"] == 2
    assert receipt["database_sha256"] == "ab" * 32
    assert receipt["supported_rows"] == [
        {
            "platform": "linux",
            "backend": "openai-compat",
            "agent": "openai",
            "model": "pinned-model",
        }
    ]
    assert "untested platforms" in receipt["not_promised"]
    assert any("ppma restore" in step for step in receipt["recovery_instructions"])
    rendered = Result(True, True, "Fine.", rollback=receipt).evidence()
    assert "Rollback receipt:" in rendered
    assert '"recovery_point": "2026-10-29T18:00:00+00:00"' in rendered


def test_version_ordering_marks_the_candidate_and_its_dev_builds() -> None:
    assert version_key("0.5.0.dev1") < version_key("0.5.0")
    assert version_key("0.4.0") < version_key("0.4.1")
    assert supersedes("0.5.0", "0.4.0")
    assert supersedes("0.5.0.dev3", "0.4.0")
    assert not supersedes("0.4.0", "0.4.0")
    assert not supersedes("0.4.0", "0.5.0.dev1")
    assert not supersedes("0.5.0.dev1", "0.5.0")


def test_snapshot_and_missing_cover_credentials_work_and_commands() -> None:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        archive.writestr(
            "manifest.json", json.dumps({"counts": {"files": 0}, "left_out": {"credentials": 1}})
        )
        archive.writestr("commands.jsonl", json.dumps({"key": "commands/c1"}) + "\n")
        archive.writestr(
            "state/other.jsonl",
            json.dumps({"key": "surface/work/c1", "value": {"status": "open"}}) + "\n",
        )
    snap = snapshot(out.getvalue())
    assert snap.commands == frozenset({"commands/c1"})
    assert snap.open_work == frozenset({"surface/work/c1"})
    assert snap.credentials == 1
    lost = SpaceSnapshot(frozenset(), frozenset(), 0)
    assert missing(snap, lost) == [
        "1 of 1 commands",
        "1 of 1 open work items",
        "1 of 1 credentials",
    ]
    assert seeded_enough(snap, imported=False, full=True) == ["no events recorded"]


def test_database_hash_uses_the_safe_manifest_path(tmp_path: Path) -> None:
    database = tmp_path / "other.sqlite"
    database.write_bytes(b"database")
    manifest = {"database": {"path": database.name}}
    assert database_sha256(tmp_path, manifest) == hashlib.sha256(b"database").hexdigest()
    assert database_sha256(tmp_path, {"database": {"path": "../other.sqlite"}}) is None
