"""Connect scanner snapshots to the App SDK with an atomic outbox/cursor transaction."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Sequence
from datetime import UTC, datetime

from ppma_bridge.sdk import AppRuntime

from ppma_obsidian.scanner import Scanner, VaultState

logger = logging.getLogger(__name__)
_STATE_TABLE = "obsidian_vault_state"
CAUSE_TABLE = "obsidian_write_causes"


class Connector:
    """Own durable per-vault cursors and queue each change exactly once into the SDK outbox."""

    def __init__(
        self,
        runtime: AppRuntime,
        scanners: Sequence[Scanner],
        *,
        poll_seconds: float = 2.0,
    ) -> None:
        if poll_seconds <= 0:
            raise ValueError("poll interval must be positive")
        self.runtime = runtime
        self.scanners = {scanner.vault_id: scanner for scanner in scanners}
        if len(self.scanners) != len(scanners):
            raise ValueError("the same canonical vault was selected more than once")
        self.poll_seconds = poll_seconds
        self.lock = asyncio.Lock()
        self.states: dict[str, VaultState] = {}
        self.saved_payloads: dict[str, str | None] = {}
        self.last_attempt_at: str | None = None
        self.last_success_at: str | None = None
        self.last_error: str | None = None
        # The last error per vault, so one vault cannot hide another's health (#1000 F20).
        self.last_errors: dict[str, str] = {}
        self.last_counts: dict[str, dict[str, int]] = {}
        self.vault_failures: dict[str, int] = {}
        with runtime.transaction() as conn:
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {_STATE_TABLE} "
                "(vault_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {CAUSE_TABLE} ("
                "vault_id TEXT NOT NULL, path TEXT NOT NULL, content_hash TEXT NOT NULL, "
                "command_id TEXT NOT NULL, PRIMARY KEY (vault_id, path, content_hash))"
            )
            for vault_id in self.scanners:
                self._load_state(conn, vault_id)
        # A move to a different PPMA installation must re-report the history to that install.
        # This callback commits its reset with AppRuntime's outbox/command isolation.
        runtime.on_new_install(self._reset_for_new_install)

    def _load_state(self, conn: sqlite3.Connection, vault_id: str) -> None:
        """Adopt the saved cursor of one vault (an empty state when it was never scanned)."""
        row = conn.execute(
            f"SELECT payload FROM {_STATE_TABLE} WHERE vault_id = ?", (vault_id,)
        ).fetchone()
        raw = None if row is None else str(row[0])
        self.saved_payloads[vault_id] = raw
        self.states[vault_id] = VaultState.load(raw)

    async def add_scanner(self, scanner: Scanner) -> bool:
        """Start scanning one more selected vault from the next poll on (#1702).

        Taken under the scan lock, so no poll and no write handler sees a half-added vault. A
        vault selected before resumes its saved cursor: its notes are not observed again. Returns
        ``False`` when the canonical vault is already scanned.
        """
        async with self.lock:
            if scanner.vault_id in self.scanners:
                return False
            with self.runtime.transaction() as conn:
                self._load_state(conn, scanner.vault_id)
            self.scanners[scanner.vault_id] = scanner
            return True

    async def remove_scanner(self, vault_id: str) -> bool:
        """Stop scanning one vault: no further event comes from it (#1702).

        Its saved cursor stays in the connector's store, so selecting the vault again continues
        from where it left off. Returns ``False`` when no such vault was scanned.
        """
        async with self.lock:
            if self.scanners.pop(vault_id, None) is None:
                return False
            self.states.pop(vault_id, None)
            self.saved_payloads.pop(vault_id, None)
            self.last_counts.pop(vault_id, None)
            self.last_errors.pop(vault_id, None)
            self.vault_failures.pop(vault_id, None)
            self.last_error = next(iter(self.last_errors.values()), None)
            return True

    def _reset_for_new_install(self, conn: sqlite3.Connection) -> None:
        """Forget only this connector's cursors on a real PPMA install switch."""
        conn.execute(f"DELETE FROM {_STATE_TABLE}")
        conn.execute(f"DELETE FROM {CAUSE_TABLE}")
        self.states = {vault_id: VaultState() for vault_id in self.scanners}
        self.saved_payloads = {vault_id: None for vault_id in self.scanners}
        self.last_counts.clear()
        self.last_errors.clear()
        self.vault_failures.clear()
        self.last_success_at = None

    async def _sync_vault(self, vault_id: str, scanner: Scanner) -> int:
        """Scan one vault and queue its events with the matching cursor in one transaction."""
        previous = self.states[vault_id]
        result = await asyncio.to_thread(scanner.observe, previous)
        # A reset during the threaded scan invalidates this snapshot.
        if self.states[vault_id] is not previous:
            return 0
        counts = {
            "files": result.files,
            "tracked_notes": len(result.state.notes),
            "pending_files": len(result.state.pending),
            "missing_files": len(result.state.missing),
        }
        if result.state == previous:
            self.last_counts[vault_id] = counts
            return 0
        new_payload = await asyncio.to_thread(result.state.dump)
        with self.runtime.transaction() as conn:
            if self.states[vault_id] is not previous:
                return 0
            # A reset can happen while the filesystem scanner runs in a thread.
            # Never commit an old-install snapshot into the new install's outbox.
            row = conn.execute(
                f"SELECT payload FROM {_STATE_TABLE} WHERE vault_id = ?",
                (vault_id,),
            ).fetchone()
            saved = None if row is None else str(row[0])
            expected = self.saved_payloads[vault_id]
            if saved != expected:
                return 0
            for change in result.changes:
                path = change.payload.get("path")
                note = result.state.notes.get(str(path)) if path is not None else None
                cause: str | None = None
                if note is not None:
                    row = conn.execute(
                        f"SELECT command_id FROM {CAUSE_TABLE} "
                        "WHERE vault_id = ? AND path = ? AND content_hash = ?",
                        (vault_id, note.path, note.content_hash),
                    ).fetchone()
                    if row is not None:
                        cause = str(row[0])
                        conn.execute(
                            f"DELETE FROM {CAUSE_TABLE} "
                            "WHERE vault_id = ? AND path = ? AND content_hash = ?",
                            (vault_id, note.path, note.content_hash),
                        )
                self.runtime.queue_event(
                    conn,
                    change.type,
                    change.payload,
                    occurred_at=change.occurred_at,
                    causation_id=cause,
                )
            # A write whose note event never arrives — an identical-content update, a rename, a
            # crash-recovered write — would otherwise keep its row forever and could later
            # attach its command to an unrelated change (#1521 F4).
            for (path,) in conn.execute(
                f"SELECT DISTINCT path FROM {CAUSE_TABLE} WHERE vault_id = ?",
                (vault_id,),
            ).fetchall():
                # A path still settling has not emitted the change that will carry its
                # command yet, so its row must survive this scan.
                if str(path) in result.state.pending:
                    continue
                # Any other row is unconsumed: this scan emitted every change it will emit.
                conn.execute(
                    f"DELETE FROM {CAUSE_TABLE} WHERE vault_id = ? AND path = ?",
                    (vault_id, path),
                )
            conn.execute(
                f"INSERT INTO {_STATE_TABLE} (vault_id, payload) VALUES (?, ?) "
                "ON CONFLICT(vault_id) DO UPDATE SET payload = excluded.payload",
                (vault_id, new_payload),
            )
        self.states[vault_id] = result.state
        self.saved_payloads[vault_id] = new_payload
        self.last_counts[vault_id] = counts
        return len(result.changes)

    async def sync_once(self) -> int:
        """Poll each vault and commit its events and new cursor in the same SQLite transaction."""
        async with self.lock:
            return await self._sync_once()

    async def _sync_once(self) -> int:
        """Run one serialized scan while no write handler can change a selected vault."""
        self.last_attempt_at = datetime.now(UTC).isoformat()
        queued = 0
        failure: Exception | None = None
        failed = 0
        for vault_id, scanner in self.scanners.items():
            try:
                queued += await self._sync_vault(vault_id, scanner)
            except Exception as exc:
                # One failing vault must neither stop the others nor back off their
                # polling; only a pass in which nothing worked reaches run()'s backoff
                # (#1000 review F20).
                failed += 1
                self.last_errors[vault_id] = type(exc).__name__
                failures = self.vault_failures.get(vault_id, 0) + 1
                self.vault_failures[vault_id] = failures
                if failures == 1 or failures & (failures - 1) == 0:
                    logger.exception(
                        "Obsidian vault %s scan failed (%s attempts)", vault_id, failures
                    )
                if failure is None:
                    failure = exc
                continue
            self.last_errors.pop(vault_id, None)
            self.vault_failures.pop(vault_id, None)
        self.last_error = next(iter(self.last_errors.values()), None)
        if failure is not None and failed == len(self.scanners):
            raise failure
        if not self.last_errors:
            self.last_success_at = datetime.now(UTC).isoformat()
        return queued

    async def run(self) -> None:
        """Poll until cancelled; repeated errors back off and log only at sparse intervals."""
        failures = 0
        while True:
            delay = self.poll_seconds
            try:
                count = await self.sync_once()
                failures = 0
                if count:
                    logger.info("queued %d Obsidian knowledge-change events", count)
            except Exception:
                failures += 1
                delay = min(self.poll_seconds * (2 ** min(failures, 5)), 60.0)
                if failures == 1 or failures & (failures - 1) == 0:
                    logger.exception(
                        "Obsidian scan failed (%s attempts); next attempt in %.1fs",
                        failures,
                        delay,
                    )
            await asyncio.sleep(delay)
