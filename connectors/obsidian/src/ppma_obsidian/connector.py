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
                self.states[vault_id] = VaultState.load(None if row is None else str(row[0]))
        # A move to a different PPMA installation must re-report the history to that install.
        # This callback commits its reset with AppRuntime's outbox/command isolation.
        runtime.on_new_install(self._reset_for_new_install)

    def _reset_for_new_install(self, conn: sqlite3.Connection) -> None:
        """Forget only this connector's cursors on a real PPMA install switch."""
        conn.execute(f"DELETE FROM {_STATE_TABLE}")
        self.states = {vault_id: VaultState() for vault_id in self.scanners}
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
                with self.runtime.transaction() as conn:
                    # A reset can happen while the filesystem scanner runs in a thread.
                    # Never commit an old-install snapshot into the new install's outbox.
                    row = conn.execute(
                        f"SELECT payload FROM {_STATE_TABLE} WHERE vault_id = ?",
                        (vault_id,),
                    ).fetchone()
                    saved = None if row is None else str(row[0])
                    if saved != (None if not previous.initialized and not previous.notes
                                  and not previous.pending and not previous.missing
                                  and previous.include_excerpts is None else previous.dump()):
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
                        (vault_id, result.state.dump()),
                    )
                self.states[vault_id] = result.state
                self.last_counts[vault_id] = {
                    "files": result.files,
                    "tracked_notes": len(result.state.notes),
                    "pending_files": len(result.state.pending),
                    "missing_files": len(result.state.missing),
                }
                queued += len(result.changes)
        except Exception as exc:
            self.last_error = type(exc).__name__
            raise
        self.last_success_at = datetime.now(UTC).isoformat()
        self.last_error = None
        return queued

    async def run(self) -> None:
        """Poll until cancelled; a scan error preserves the last cursor and retries next time."""
        while True:
            try:
                count = await self.sync_once()
                if count:
                    logger.info("queued %d Obsidian knowledge-change events", count)
            except Exception:
                logger.exception("Obsidian scan failed; the cursor is unchanged and will retry.")
            await asyncio.sleep(self.poll_seconds)
