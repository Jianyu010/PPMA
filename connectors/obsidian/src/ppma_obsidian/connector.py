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
        self.states: dict[str, VaultState] = {}
        self.saved_payloads: dict[str, str | None] = {}
        self.last_attempt_at: str | None = None
        self.last_success_at: str | None = None
        self.last_error: str | None = None
        self.last_counts: dict[str, dict[str, int]] = {}
        with runtime.transaction() as conn:
            conn.execute(
                f"CREATE TABLE IF NOT EXISTS {_STATE_TABLE} "
                "(vault_id TEXT PRIMARY KEY, payload TEXT NOT NULL)"
            )
            for vault_id in self.scanners:
                row = conn.execute(
                    f"SELECT payload FROM {_STATE_TABLE} WHERE vault_id = ?", (vault_id,)
                ).fetchone()
                raw = None if row is None else str(row[0])
                self.saved_payloads[vault_id] = raw
                self.states[vault_id] = VaultState.load(raw)
        # A move to a different PPMA installation must re-report the history to that install.
        # This callback commits its reset with AppRuntime's outbox/command isolation.
        runtime.on_new_install(self._reset_for_new_install)

    def _reset_for_new_install(self, conn: sqlite3.Connection) -> None:
        """Forget only this connector's cursors on a real PPMA install switch."""
        conn.execute(f"DELETE FROM {_STATE_TABLE}")
        self.states = {vault_id: VaultState() for vault_id in self.scanners}
        self.saved_payloads = {vault_id: None for vault_id in self.scanners}
        self.last_counts.clear()
        self.last_success_at = None

    async def sync_once(self) -> int:
        """Poll each vault and commit its events and new cursor in the same SQLite transaction."""
        self.last_attempt_at = datetime.now(UTC).isoformat()
        queued = 0
        try:
            for vault_id, scanner in self.scanners.items():
                previous = self.states[vault_id]
                result = await asyncio.to_thread(scanner.observe, previous)
                # A reset during the threaded scan invalidates this snapshot.
                if self.states[vault_id] is not previous:
                    continue
                counts = {
                    "files": result.files,
                    "tracked_notes": len(result.state.notes),
                    "pending_files": len(result.state.pending),
                    "missing_files": len(result.state.missing),
                }
                if result.state == previous:
                    self.last_counts[vault_id] = counts
                    continue
                new_payload = await asyncio.to_thread(result.state.dump)
                with self.runtime.transaction() as conn:
                    if self.states[vault_id] is not previous:
                        continue
                    # A reset can happen while the filesystem scanner runs in a thread.
                    # Never commit an old-install snapshot into the new install's outbox.
                    row = conn.execute(
                        f"SELECT payload FROM {_STATE_TABLE} WHERE vault_id = ?",
                        (vault_id,),
                    ).fetchone()
                    saved = None if row is None else str(row[0])
                    expected = self.saved_payloads[vault_id]
                    if saved != expected:
                        continue
                    for change in result.changes:
                        self.runtime.queue_event(
                            conn,
                            change.type,
                            change.payload,
                            occurred_at=change.occurred_at,
                        )
                    conn.execute(
                        f"INSERT INTO {_STATE_TABLE} (vault_id, payload) VALUES (?, ?) "
                        "ON CONFLICT(vault_id) DO UPDATE SET payload = excluded.payload",
                        (vault_id, new_payload),
                    )
                self.states[vault_id] = result.state
                self.saved_payloads[vault_id] = new_payload
                self.last_counts[vault_id] = counts
                queued += len(result.changes)
        except Exception as exc:
            self.last_error = type(exc).__name__
            raise
        self.last_success_at = datetime.now(UTC).isoformat()
        self.last_error = None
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
