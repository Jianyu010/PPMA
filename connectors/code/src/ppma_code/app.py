"""The connector's runtime on the App SDK: sense changes, run the draft tools, ask the user.

``app.py`` owns what the SDK cannot: the polling loop that turns :class:`~ppma_code.sensor.Sensor`
changes into queued events, one import session on the first report, and the confirmation loop that
shows an asked command once and forwards the answer. It registers the three tools on the App SDK's
runtime, which owns policy, expiry, the outbox and the single ``command.outcome`` per command.
"""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import datetime
from typing import Any

from ppma_bridge.sdk import (
    AppRuntime,
    Clock,
    Confirmation,
    SystemClock,
    ToolCall,
    accept,
    reject,
)

from ppma_code.changes import Change
from ppma_code.dialogs import Asker, NoAnswer
from ppma_code.manifest import APP, MANIFEST
from ppma_code.sensor import Sensor
from ppma_code.tools import Tools
from ppma_contracts.standard import (
    IMPORT_FINISHED,
    IMPORT_STARTED,
    ImportFinishedPayload,
    ImportStartedPayload,
    UiNotifyArgs,
)

logger = logging.getLogger(__name__)

SENSOR_KEY = "sensor"
TOOLS_KEY = "tools"
FIRST_KEY = "first"
LINKED_KEY = "linked_to"
DIALOG_POLL = 2.0
"""Seconds between checks for a new pending confirmation."""
MAX_DIALOG_TIMEOUT = 3600.0
"""A confirmation dialog waits at most an hour, whatever the command's deadline says."""


class Rejected(Exception):
    """The connector refuses the command; the message says why plainly (#551 stopgap)."""


def _read(conn: Any, key: str) -> str | None:
    row = conn.execute("SELECT value FROM code_kv WHERE key = ?", (key,)).fetchone()
    return str(row[0]) if row is not None else None


def _write(conn: Any, key: str, value: str) -> None:
    conn.execute(
        "INSERT INTO code_kv (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, value),
    )


class CodeApp:
    """The connector's behaviour: one poll loop and one confirmation loop while linked."""

    def __init__(
        self,
        runtime: AppRuntime,
        sensor: Sensor,
        tools: Tools | None,
        asker: Asker,
        clock: Clock | None = None,
        *,
        poll_seconds: float = 60.0,
    ) -> None:
        self.runtime = runtime
        self.sensor = sensor
        self.tools = tools
        self.asker = asker
        self.clock = clock or SystemClock()
        self.poll_seconds = poll_seconds
        self._shown: set[str] = set()
        self._load()
        runtime.tool(f"{APP}.draft_review_comment")(self.draft_review_comment)
        runtime.tool(f"{APP}.discard_draft_review")(self.discard_draft_review)
        runtime.tool(f"{APP}.pr_status")(self.pr_status)
        runtime.standard("ui.notify")(self.notify)

    # ---------------------------------------------------------------- durable state

    def _load(self) -> None:
        """Restore the sensor, the own-review memory and the import flag from ``code_kv``."""
        with self.runtime.transaction() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS code_kv (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
            )
            stored_first = _read(conn, FIRST_KEY)
            self.first = stored_first != "false"
            self.linked_to = _read(conn, LINKED_KEY)
            raw = _read(conn, SENSOR_KEY)
            if raw is not None:
                self.sensor.load(json.loads(raw))
            tools_raw = _read(conn, TOOLS_KEY)
            if tools_raw is not None and self.tools is not None:
                self.tools.load(json.loads(tools_raw))

    # ---------------------------------------------------------------- tools

    async def draft_review_comment(self, call: ToolCall) -> Any:
        return await self._run_tool(call)

    async def discard_draft_review(self, call: ToolCall) -> Any:
        return await self._run_tool(call)

    async def pr_status(self, call: ToolCall) -> Any:
        return await self._run_tool(call)

    async def _run_tool(self, call: ToolCall) -> Any:
        if self.tools is None:
            raise Rejected("No GitHub token is set; run `ppma-code --set-token`.")
        name = call.tool.removeprefix(f"{APP}.")
        status, result = await self.tools.run(name, call.args)
        if status == "rejected":
            # TODO(#551): rejected once the SDK supports it
            raise Rejected(str(result))
        if name in {"draft_review_comment", "discard_draft_review"}:
            with self.runtime.transaction() as conn:
                _write(conn, TOOLS_KEY, json.dumps(self.tools.dump()))
        return result

    async def notify(self, call: ToolCall) -> dict[str, bool]:
        args = UiNotifyArgs.model_validate(call.args)
        await self.asker.notify(args.title, args.body, subtitle=args.severity)
        return {"shown": True}

    # ---------------------------------------------------------------- sensing

    def _note_install(self, pairing: Any) -> None:
        """Re-import history when a different PPMA install links this connector."""
        connection = getattr(pairing, "connection", None)
        url = getattr(connection, "ppma_url", None)
        if not isinstance(url, str) or url == self.linked_to:
            return
        self.linked_to = url
        self.first = True
        with self.runtime.transaction() as conn:
            _write(conn, LINKED_KEY, url)
            _write(conn, FIRST_KEY, "true")

    async def poll_if_linked(self, pairing: Any) -> int:
        """Poll only while the pairing's client is connected; return the changes reported."""
        client = getattr(pairing, "client", None)
        if client is None or not getattr(client, "stream_connected", False):
            return 0
        self._note_install(pairing)
        return await self.poll_once()

    async def poll_once(self) -> int:
        """Observe once and commit every change with its sensor state in one transaction.

        A ``GitHubError`` from ``observe`` escapes before any transaction opens, so the previous
        state stands and nothing is queued: the next poll tries again.
        """
        first = self.first
        now = self.clock.now()
        changes, adopt = await self.sensor.observe(first)
        before = self.sensor.dump()
        try:
            self._commit(first, now, changes, adopt)
        except BaseException:
            # The transaction rolled back, so nothing was queued: put the sensor back where the
            # saved state is, or the next poll would start after changes PPMA never received.
            self.sensor.load(before)
            raise
        self.first = False
        return len(changes)

    def _commit(
        self, first: bool, now: datetime, changes: list[Change], adopt: Callable[[], None]
    ) -> None:
        """Queue the changes (one import session when ``first``) and save the sensor state."""
        with self.runtime.transaction() as conn:
            session = self.runtime.new_id(now) if first else None
            if session is not None:
                started = ImportStartedPayload(
                    import_id=session, source="Git and GitHub history", expected=len(changes)
                )
                self.runtime.queue_event(
                    conn,
                    IMPORT_STARTED,
                    started.model_dump(mode="json"),
                    occurred_at=now,
                    correlation_id=session,
                )
            for change in changes:
                self.runtime.queue_event(
                    conn,
                    change.type,
                    change.payload,
                    occurred_at=change.occurred_at,
                    correlation_id=session,
                )
            if session is not None:
                finished = ImportFinishedPayload(import_id=session, count=len(changes))
                self.runtime.queue_event(
                    conn,
                    IMPORT_FINISHED,
                    finished.model_dump(mode="json"),
                    occurred_at=now,
                    correlation_id=session,
                )
            adopt()
            _write(conn, SENSOR_KEY, json.dumps(self.sensor.dump()))
            _write(conn, FIRST_KEY, "false")

    async def poll_loop(self, pairing: Any) -> None:
        """Poll on the world clock until cancelled; a failure never loses the saved state."""
        while True:
            try:
                await self.poll_if_linked(pairing)
            except Exception:
                logger.exception("Poll failed; keeping state and trying again next time.")
            await asyncio.sleep(self.poll_seconds)

    # ---------------------------------------------------------------- dialogs

    async def confirm_if_linked(self, pairing: Any) -> int:
        """Show pending confirmations only while the pairing's client is connected."""
        client = getattr(pairing, "client", None)
        if client is None or not getattr(client, "stream_connected", False):
            return 0
        return await self.confirm_pending()

    async def confirm_pending(self) -> int:
        """Show each asked command not on screen yet; return how many dialogs were shown.

        Only a decision (Allow or Don't allow) settles a command. A dialog closed without a
        choice, timed out, not showable or failing in any other way leaves it asked, and it is
        shown again on a later pass until the SDK expires it. Ids no longer pending are forgotten.
        """
        pending = self.runtime.pending_confirmations()
        self._shown &= {item.command_id for item in pending}
        shown = 0
        for item in pending:
            if item.command_id in self._shown:
                continue
            self._shown.add(item.command_id)
            shown += 1
            try:
                decided = await self._ask(item)
            except KeyError:
                # It expired (or was answered elsewhere) while the dialog was open.
                logger.info("Confirmation %s was no longer pending.", item.command_id)
                continue
            except Exception:
                logger.exception("Asking about %s failed; asking again later.", item.command_id)
                decided = False
            if not decided:
                self._shown.discard(item.command_id)
        return shown

    async def _ask(self, pending: Confirmation) -> bool:
        """Show one confirmation; ``True`` when the person decided and the runtime has it."""
        tool = MANIFEST.tool(pending.tool)
        description = tool.description if tool is not None else pending.tool
        title = f"PPMA wants to: {description}"
        lines = [f"{key}: {value}" for key, value in pending.args.items()]
        if pending.rationale:
            lines.append(f"Reason: {pending.rationale}")
        try:
            answer = await self.asker.choose(
                title,
                "\n".join(lines),
                ["Allow", "Don't allow"],
                self._seconds_left(pending.expires_at),
            )
        except NoAnswer:
            # Timed out (a dialog waits at most an hour) or no dialogs here: nobody answered.
            return False
        if answer == "Allow":
            await self.runtime.confirm(pending.command_id, accept)
            return True
        if answer == "Don't allow":
            await self.runtime.confirm(pending.command_id, reject)
            return True
        return False  # closed without a choice: silence is not a refusal

    def _seconds_left(self, expires_at: datetime | None) -> float:
        if expires_at is None:
            return MAX_DIALOG_TIMEOUT
        remaining = (expires_at - self.clock.now()).total_seconds()
        return min(MAX_DIALOG_TIMEOUT, max(1.0, remaining))

    async def dialogs_loop(self, pairing: Any) -> None:
        """Check for pending confirmations every couple of seconds until cancelled."""
        while True:
            try:
                await self.confirm_if_linked(pairing)
            except Exception:
                logger.exception("Confirmation dialog failed; trying again next time.")
            await asyncio.sleep(DIALOG_POLL)
