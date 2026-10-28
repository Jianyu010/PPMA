"""The shared file's layout version: an older file is upgraded, a newer one refused (#157 B4).

The version lives in the file (``PRAGMA user_version``) and in a backup's manifest, so a build
that does not know the System-2 budget obligations can neither open a file a newer PPMA wrote nor
take its backup. Until this check existed the layout was only a constant, so a file full of
promised money read as an ordinary old database.
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime
from pathlib import Path

import pytest

from ppma.storage.adapters._sqlite_common import SCHEMA_VERSION, StorageSchemaError
from ppma.storage.adapters.monetary_budget import SqliteMonetaryBudget
from ppma.storage.adapters.sqlite import SqliteStateStore

AT = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)

V1_LAYOUT = """
CREATE TABLE events (
    space TEXT NOT NULL,
    seq INTEGER NOT NULL,
    message_id TEXT NOT NULL,
    message_json TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (space, seq),
    UNIQUE (space, message_id)
);
CREATE TABLE state (
    space TEXT NOT NULL,
    key TEXT NOT NULL,
    value_json TEXT NOT NULL,
    version INTEGER NOT NULL,
    updated_at TEXT NOT NULL,
    provenance_json TEXT NOT NULL,
    PRIMARY KEY (space, key)
);
CREATE TABLE space_versions (
    space TEXT PRIMARY KEY,
    version INTEGER NOT NULL
)
"""


def _legacy_file(path: Path) -> None:
    """A file as a build before the stamp left it: the first layout, no version recorded."""
    connection = sqlite3.connect(path)
    try:
        connection.executescript(V1_LAYOUT)
        connection.execute(
            "INSERT INTO space_versions VALUES ('owner', 3)",
        )
        connection.execute(
            "INSERT INTO state VALUES ('owner', 'about_me', ?, 3, ?, ?)",
            (
                '{"kept":true}',
                AT.isoformat(),
                '{"actor":"epistemic.commit","trigger":"msg:test","decision_id":null,'
                '"basis":[],"at":"2026-10-28T12:00:00+00:00"}',
            ),
        )
        connection.commit()
    finally:
        connection.close()


def _version(path: Path) -> int:
    connection = sqlite3.connect(path)
    try:
        return int(connection.execute("PRAGMA user_version").fetchone()[0])
    finally:
        connection.close()


def _set_version(path: Path, version: int) -> None:
    connection = sqlite3.connect(path)
    try:
        connection.execute(f"PRAGMA user_version = {version}")
        connection.commit()
    finally:
        connection.close()


def _journal_mode(path: Path) -> str:
    connection = sqlite3.connect(path)
    try:
        return str(connection.execute("PRAGMA journal_mode").fetchone()[0])
    finally:
        connection.close()


def _tables(path: Path) -> set[str]:
    connection = sqlite3.connect(path)
    try:
        return {
            str(row[0])
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
        }
    finally:
        connection.close()


@pytest.mark.anyio
async def test_a_file_from_an_older_build_is_upgraded_in_place(tmp_path: Path) -> None:
    path = tmp_path / "ppma.sqlite"
    _legacy_file(path)
    assert _version(path) == 0, "a file written before the stamp reads as unversioned"

    async with SqliteStateStore(path) as state:
        assert await state.version("owner") == 3, "the rows an older build wrote are still read"
        record = await state.get("owner", "about_me")
        assert record is not None
        assert record.value == {"kept": True}

    assert _version(path) == SCHEMA_VERSION, "opening the file recorded this build's layout"


@pytest.mark.anyio
async def test_a_legacy_file_keeps_its_obligations_through_the_upgrade(tmp_path: Path) -> None:
    """The build before this stamp wrote obligations into a file that claimed no version."""
    path = tmp_path / "ppma.sqlite"
    async with SqliteMonetaryBudget(path) as ledger:
        await ledger.reserve(
            "owner-space",
            "dispatch-1",
            "sent-unknown",
            at=AT,
            daily_ceiling=100,
            dispatch_ceiling=100,
            amount=60,
        )
        await ledger.mark_unknown("sent-unknown")
    _set_version(path, 0)

    async with SqliteMonetaryBudget(path) as ledger:
        reservation = await ledger.get("sent-unknown")
        assert reservation is not None
        assert reservation.status == "unknown", "an upgrade refunds nothing"
        daily = await ledger.daily("owner-space", at=AT)
        assert daily is not None
        assert daily.unknown == 60, "the promised money still holds its ceiling"

    assert _version(path) == SCHEMA_VERSION


def test_a_file_from_a_newer_build_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "ppma.sqlite"
    _legacy_file(path)
    _set_version(path, SCHEMA_VERSION + 1)

    with pytest.raises(StorageSchemaError, match=f"schema {SCHEMA_VERSION + 1}"):
        SqliteStateStore(path)

    assert _version(path) == SCHEMA_VERSION + 1, "a refused open changes nothing"


def test_a_refused_open_does_not_switch_the_journal_mode(tmp_path: Path) -> None:
    """F1: the WAL switch persists in the file, so the refusal must come before it.

    ``PRAGMA journal_mode = WAL`` rewrites the header. A refused open that ran it first would
    leave a newer build's file in a journal mode that build never chose.
    """
    path = tmp_path / "ppma.sqlite"
    _legacy_file(path)
    _set_version(path, SCHEMA_VERSION + 1)
    assert _journal_mode(path) == "delete"

    with pytest.raises(StorageSchemaError):
        SqliteStateStore(path)

    assert _journal_mode(path) == "delete", "a refused open leaves a newer file as it was"


def test_the_budget_ledger_refuses_a_newer_file_before_creating_anything(
    tmp_path: Path,
) -> None:
    path = tmp_path / "ppma.sqlite"
    _legacy_file(path)
    _set_version(path, SCHEMA_VERSION + 1)

    with pytest.raises(StorageSchemaError, match=f"this PPMA reads up to {SCHEMA_VERSION}"):
        SqliteMonetaryBudget(path)

    assert "budget_reservations" not in _tables(path), (
        "no budget table is created over a layout this build cannot read"
    )
    assert _version(path) == SCHEMA_VERSION + 1
