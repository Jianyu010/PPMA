"""Connect scanner snapshots to the App SDK with an atomic outbox/cursor transaction.

The SDK owns the command stream and the execution policy; this module adds only what is
Obsidian's: the scan loop that queues knowledge-change events, and the dialog loop that answers
asked writes (``dialogs.py``). An irreversible whole-note update is seeded above the cold-start
ceiling (ADR-0045), so without that loop an ``update_note`` would sit ``asking`` until its
deadline and never touch the note.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import Callable, Sequence
from datetime import UTC, datetime

from ppma_bridge.sdk import AppRuntime, accept, reject
from ppma_bridge.sdk.dialogs import (
    ALLOW,
    DONT_ALLOW,
    LATER,
    Asker,
    NoAnswer,
    NullAsker,
    Snooze,
    confirm_question,
)

from ppma_obsidian.scanner import Scanner, VaultState

logger = logging.getLogger(__name__)
_STATE_TABLE = "obsidian_vault_state"
CAUSE_TABLE = "obsidian_write_causes"
CONFIRM_INTERVAL = 2.0
"""Seconds between passes of the confirmation loop."""
MAX_DIALOG = 3600.0
"""Longest a write's confirmation waits: an hour, however far off the deadline."""


class Connector:
    """Own durable per-vault cursors and queue each change exactly once into the SDK outbox."""

    def __init__(
        self,
        runtime: AppRuntime,
        scanners: Sequence[Scanner],
        *,
        poll_seconds: float = 2.0,
        asker: Asker | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if poll_seconds <= 0:
            raise ValueError("poll interval must be positive")
        self.runtime = runtime
        self.scanners = {scanner.vault_id: scanner for scanner in scanners}
        if len(self.scanners) != len(scanners):
            raise ValueError("the same canonical vault was selected more than once")
        self.poll_seconds = poll_seconds
        self.asker: Asker = asker or NullAsker()
        self.clock: Callable[[], datetime] = clock or (lambda: datetime.now(UTC))
        self.seen: set[str] = set()
        self.later = Snooze()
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

    # ---------------------------------------------------------------- dialogs

    async def confirm_pending(self) -> None:
        """Show each asked write; Allow/Don't allow answers it, anything else asks again later.

        *Ask me later* waits ten minutes before the command is shown again. The person sees the
        exact args — including the whole replacement body — because that is what the write does.
        """
        pending = self.runtime.pending_confirmations()
        ids = {confirmation.command_id for confirmation in pending}
        self.seen &= ids  # forget answered ones
        self.later.keep(ids)
        for confirmation in pending:
            now = self.clock().timestamp()
            if confirmation.command_id in self.seen or not self.later.due(
                confirmation.command_id, now
            ):
                continue
            self.seen.add(confirmation.command_id)
            tool = self.runtime.manifest.tool(confirmation.tool)
            question = confirm_question(
                tool.description if tool is not None else confirmation.tool,
                confirmation.args,
                rationale=confirmation.rationale,
                decision_id=confirmation.decision_id,
                space=confirmation.space,
            )
            timeout = _seconds_left(confirmation.expires_at, self.clock(), MAX_DIALOG)
            try:
                answer = await self.asker.choose(
                    question.heading,
                    question.prompt,
                    question.choices,
                    timeout,
                    kind="decision",
                    why=question.why,
                    app=self.runtime.manifest.app,
                )
            except NoAnswer:
                # Timed out, or no dialogs here: nobody answered. Show it again on a later pass;
                # the SDK expires it at its deadline.
                self.seen.discard(confirmation.command_id)
                continue
            try:
                if answer == ALLOW:
                    await self.runtime.confirm(confirmation.command_id, accept)
                elif answer == DONT_ALLOW:
                    await self.runtime.confirm(confirmation.command_id, reject)
                else:
                    # Closed without a choice or put off: silence is not a refusal; ask again.
                    if answer == LATER:
                        self.later.later(confirmation.command_id, self.clock().timestamp())
                    self.seen.discard(confirmation.command_id)
            except KeyError:
                # It expired (or was answered elsewhere) while the dialog was open.
                logger.info("Confirmation %s was no longer pending.", confirmation.command_id)

    async def confirm_loop(self) -> None:
        """Show pending confirmations until cancelled."""
        while True:
            try:
                await self.confirm_pending()
            except Exception:
                logger.exception("Showing a confirmation failed; trying again shortly.")
            await asyncio.sleep(CONFIRM_INTERVAL)


def _seconds_left(expires_at: datetime | None, now: datetime, cap: float) -> float:
    """Seconds until a command's deadline, or ``cap`` when it has none; never below one second."""
    if expires_at is None:
        return cap
    return max(1.0, min((expires_at - now).total_seconds(), cap))
