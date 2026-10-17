"""The upgrade test's checks (scripts/ci_upgrade.py, ADR-0021 Amendment 4 point 3, #527).

The end-to-end run installs two PPMA versions, so it runs in the release job, not here; these
are its pure decisions.
"""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

from scripts.ci_upgrade import (
    Result,
    SpaceSnapshot,
    event,
    kept_previous,
    missing,
    run,
    seeded_enough,
    set_version as give_candidate_version,
    snapshot,
    ulid,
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


def test_upgrade_candidate_versions_project_and_lock_together(tmp_path: Path) -> None:
    source = tmp_path / "candidate"
    source.mkdir()
    (source / "pyproject.toml").write_text(
        '[project]\nname = "ppma"\nversion = "0.0.0"\n', encoding="utf-8"
    )
    (source / "uv.lock").write_text(
        '[[package]]\nname = "ppma"\nversion = "0.0.0"\n', encoding="utf-8"
    )
    give_candidate_version(source, "0.1.0")
    assert 'version = "0.1.0"' in (source / "pyproject.toml").read_text()
    assert 'version = "0.1.0"' in (source / "uv.lock").read_text()
