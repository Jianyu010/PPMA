"""A disk-full COMMIT rolls back whole, leaves no partial state and recovers after space returns.

The biweekly disk-failure rehearsal (#2055, `repeated-outage-diskfull-shutdown`'s disk half):
``_sync_commit`` runs under ``BEGIN IMMEDIATE`` with a failure-path ``ROLLBACK`` under
``BaseException``, so a COMMIT that fails like a full disk must leave the space version
unbumped, the half-written keys absent and the connection back out of transaction — and a
later commit on a healthy connection must succeed against the same file. The physical row
(a real full disk on a target host) stays BLOCKED; this pins the rollback contract at the
checked-in storage seam.
"""

from __future__ import annotations

import asyncio
import json
import os
import sqlite3
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.storage.adapters.sqlite import SqliteStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange

FIXED_TIME = datetime(2026, 10, 11, 12, 0, 0, tzinfo=UTC)


class _DiskFullConnection(sqlite3.Connection):
    """A connection whose COMMIT fails like a disk that ran out of space once armed.

    Arming happens after the store's schema phase (whose own COMMIT must succeed for the
    constructor to return), so the failure lands on the case's unit of work exactly.
    """

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.armed = False

    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        if self.armed and sql.strip().upper() == "COMMIT":
            raise sqlite3.OperationalError("database or disk is full")
        return super().execute(sql, parameters)


def _provenance() -> CommitProvenance:
    return CommitProvenance(
        actor="epistemic.commit",
        trigger="msg:test",
        decision_id=None,
        basis=("msg:1",),
        at=FIXED_TIME,
    )


def _write_observation(tmp_path: Path, **facts: Any) -> None:
    """Export the probe results for the scenarios in-suite adapter (missions_run)."""
    target = os.environ.get("PPMA_MISSIONS_OBSERVATION")
    if target:
        path = Path(target)
        existing: dict[str, Any] = {}
        if path.exists():
            existing = json.loads(path.read_text(encoding="utf-8"))
        existing.update(facts)
        path.write_text(json.dumps(existing, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    else:
        (tmp_path / "disk-full-observation.json").write_text(
            json.dumps(facts, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )


def test_disk_full_commit_rolls_back_and_recovers(tmp_path: Path) -> None:
    """A full-disk COMMIT is all-or-nothing: rolled back, unbumped, and recoverable."""
    path = str(tmp_path / "ppma.db")

    async def seed() -> int:
        store = SqliteStateStore(path)
        result = await store.commit(
            "me",
            [StateChange(key="memory/about_me/s1", value={"text": "before the full disk"})],
            _provenance(),
        )
        version = result.version
        await store.close()
        return version

    baseline_version = asyncio.run(seed())

    async def full_disk_commit() -> None:
        conn = sqlite3.connect(
            path, check_same_thread=False, isolation_level=None, factory=_DiskFullConnection
        )
        store = SqliteStateStore(connection=conn)
        conn.armed = True
        try:
            with pytest.raises(sqlite3.OperationalError, match="database or disk is full"):
                await store.commit(
                    "me",
                    [
                        StateChange(key="memory/about_me/s2", value={"text": "half-written"}),
                        StateChange(key="memory/about_me/s3", value={"text": "also half-written"}),
                    ],
                    _provenance(),
                )
            assert conn.in_transaction is False, (
                "a failed COMMIT must not leave a stuck transaction"
            )
        finally:
            await store.close()

    asyncio.run(full_disk_commit())

    async def verify_and_recover() -> None:
        store = SqliteStateStore(path)
        try:
            record = await store.get("me", "memory/about_me/s1")
            assert record is not None
            assert record.value == {"text": "before the full disk"}
            assert await store.get("me", "memory/about_me/s2") is None
            assert await store.get("me", "memory/about_me/s3") is None
            assert await store.version("me") == baseline_version
            recovered = await store.commit(
                "me",
                [StateChange(key="memory/about_me/s4", value={"text": "after space returned"})],
                _provenance(),
            )
            assert recovered.version == baseline_version + 1
        finally:
            await store.close()

    asyncio.run(verify_and_recover())
    _write_observation(
        tmp_path,
        disk_full_commit_raised=True,
        disk_full_no_partial_state=True,
        disk_full_recovered_after_space=True,
    )
