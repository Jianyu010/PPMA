"""The connector's runtime on the App SDK: sense changes, run the draft tools, ask the user.

``app.py`` owns what the SDK cannot: the polling loop that turns :class:`~ppma_code.sensor.Sensor`
changes into queued events, one import session on the first report, and the confirmation loop that
shows an asked command once and forwards the answer. :meth:`CodeApp.set_repos` changes the
watched repositories while it runs (#663). After each poll it reports who holds each open item
(``app.holder``, ADR-0039), with PPMA's claim command as ``causation_id`` on the holds its claims
made. It registers the tools on the App SDK's runtime, which owns policy, expiry, the outbox and
the single ``command.outcome`` per command; a domain refusal raises the SDK's ``Refused``, which
the runtime reports as ``rejected``. With a :class:`~ppma_code.settle.Settler`, live changes are
held per item until it is quiet and go out as one report each (#1147); the history import is
never held. The SDK's reset-on-other-PPMA hook makes the next report a
history import again when the connector is linked to another PPMA install (#554).
"""

import asyncio
import json
import logging
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from ppma_bridge.sdk import (
    AppRuntime,
    Clock,
    Confirmation,
    ImportItem,
    Refused,
    SystemClock,
    ToolCall,
    accept,
    reject,
)
from ppma_bridge.sdk.dialogs import (
    ALLOW,
    DONT_ALLOW,
    LATER,
    Asker,
    NoAnswer,
    Snooze,
    confirm_question,
    severity_kind,
)

from ppma_code.changes import Change
from ppma_code.manifest import APP, MANIFEST
from ppma_code.sensor import Sensor
from ppma_code.settle import Settler
from ppma_code.tools import Tools
from ppma_contracts.standard import UiNotifyArgs

logger = logging.getLogger(__name__)

SENSOR_KEY = "sensor"
TOOLS_KEY = "tools"
FIRST_KEY = "first"
SETTLE_KEY = "settle"
DIALOG_POLL = 2.0
"""Seconds between checks for a new pending confirmation."""
MAX_DIALOG_TIMEOUT = 3600.0
"""A confirmation dialog waits at most an hour, whatever the command's deadline says."""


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
        settler: Settler | None = None,
    ) -> None:
        self.runtime = runtime
        self.sensor = sensor
        self.tools = tools
        self.asker = asker
        self.clock = clock or SystemClock()
        self.poll_seconds = poll_seconds
        self.settler = settler
        """Holds live changes per item until it is quiet (#1147); ``None`` reports each at once."""
        self._shown: set[str] = set()
        self._later = Snooze()
        self._generation = 0
        """Bumped by every repository edit; a poll that overlapped one is dropped and redone."""
        self._pending_reset = False
        """Set by the reset hook; the next poll takes the reset into memory only if the
        install switch committed, by re-reading the saved state (#630)."""
        self._load()
        self._save_repos()
        runtime.tool(f"{APP}.draft_review_comment")(self.draft_review_comment)
        runtime.tool(f"{APP}.discard_draft_review")(self.discard_draft_review)
        runtime.tool(f"{APP}.pr_status")(self.pr_status)
        runtime.tool(f"{APP}.issue_status")(self.issue_status)
        runtime.tool(f"{APP}.search_repositories")(self.search_repositories)
        runtime.tool(f"{APP}.list_repository_files")(self.list_repository_files)
        runtime.tool(f"{APP}.read_repository_file")(self.read_repository_file)
        runtime.tool(f"{APP}.claim_issue")(self.claim_issue)
        runtime.tool(f"{APP}.release_claim")(self.release_claim)
        if tools is not None:
            sensor.claims = lambda: tools.claims
            sensor.acting = tools.acting_login
        runtime.on_new_install(self._reset_sensing)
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
            raw = _read(conn, SENSOR_KEY)
            if raw is not None:
                self.sensor.load(json.loads(raw))
            tools_raw = _read(conn, TOOLS_KEY)
            if tools_raw is not None and self.tools is not None:
                self.tools.load(json.loads(tools_raw))
            self._load_settler(_read(conn, SETTLE_KEY))

    def _load_settler(self, raw: str | None) -> None:
        if self.settler is not None:
            self.settler.load(json.loads(raw) if raw is not None else {})

    def _reset_sensing(self, conn: Any) -> None:
        """Linked to another PPMA install: its memory has none of this history (#554).

        Runs inside the SDK's install-switch transaction, which also drops the old install's
        commands, outcomes and pending events. The import flag and the sensor's saved state
        both reset — the tracked repositories stay — so the next poll reports history again.
        The reset is written to the transaction and flagged pending; memory follows only at
        the start of the next poll, by re-reading the saved state, so a switch that rolls
        back after the hook (the SDK still writes the linked-install row) leaves memory and
        the database as they were instead of re-importing history to the old install (#630).
        The generation bump makes a poll that is mid-observe discard its result instead of
        committing it over the reset.
        """
        self._generation += 1
        reset = {"roots": self.sensor.dump().get("roots")}
        _write(conn, FIRST_KEY, "true")
        _write(conn, SENSOR_KEY, json.dumps(reset))
        _write(conn, SETTLE_KEY, "{}")  # the new install hears the history import instead
        self._pending_reset = True

    def _adopt_pending_reset(self) -> None:
        """Take a pending install-switch reset into memory once the switch settled (#630)."""
        if self._pending_reset:
            self._reload_saved_state()
            self._pending_reset = False  # only once the read succeeded (review F4)

    def _reload_saved_state(self) -> None:
        """Re-read the saved sensing state: the store is the truth once a change settled.

        Whether an install switch's transaction committed or rolled back is visible only in
        the database, so memory re-reads the saved state: the reset when it committed, the
        previous state when it rolled back. A poll that overlapped a switch or a repository
        edit also lands here — its own result is discarded, and the sensor must not keep the
        cursors and items of the world it read before the change (#630).
        """
        with self.runtime.transaction() as conn:
            self.first = _read(conn, FIRST_KEY) != "false"
            raw = _read(conn, SENSOR_KEY)
            held = _read(conn, SETTLE_KEY)
        if raw is not None:
            self.sensor.load(json.loads(raw))
        self._load_settler(held)

    def _save_repos(self, repos: list[Path] | None = None) -> None:
        """Track ``repos`` (the sensor's own by default) and save its state."""
        self.sensor.track(self.sensor.repos if repos is None else repos, from_now=not self.first)
        with self.runtime.transaction() as conn:
            _write(conn, SENSOR_KEY, json.dumps(self.sensor.dump()))

    def set_repos(self, repos: list[Path]) -> None:
        """Watch ``repos`` from the next poll on; a new one is sensed from now, not its history.

        Before the first report a new one joins the history import instead. A poll still in
        flight when this runs commits nothing (its cursors predate the change) and is redone.
        """
        self._generation += 1
        # A committed install-switch reset reaches memory first, or the save below would write
        # the old cursors over it and track new roots as if history were already sent (F3).
        self._adopt_pending_reset()
        self._save_repos(repos)

    # ---------------------------------------------------------------- tools

    async def draft_review_comment(self, call: ToolCall) -> Any:
        return await self._run_tool(call)

    async def discard_draft_review(self, call: ToolCall) -> Any:
        return await self._run_tool(call)

    async def pr_status(self, call: ToolCall) -> Any:
        return await self._run_tool(call)

    async def issue_status(self, call: ToolCall) -> Any:
        return await self._run_tool(call)

    async def search_repositories(self, call: ToolCall) -> Any:
        return await self._run_tool(call)

    async def list_repository_files(self, call: ToolCall) -> Any:
        return await self._run_tool(call)

    async def read_repository_file(self, call: ToolCall) -> Any:
        return await self._run_tool(call)

    async def claim_issue(self, call: ToolCall) -> Any:
        return await self._run_tool(call)

    async def release_claim(self, call: ToolCall) -> Any:
        return await self._run_tool(call)

    async def _run_tool(self, call: ToolCall) -> Any:
        if self.tools is None:
            raise Refused("No GitHub token is set; run `ppma-code --set-token`.")
        name = call.tool.removeprefix(f"{APP}.")
        status, result = await self.tools.run(name, call.args, call.command_id)
        if status == "rejected":
            raise Refused(str(result))
        if name in {"draft_review_comment", "discard_draft_review", "claim_issue", "release_claim"}:
            with self.runtime.transaction() as conn:
                _write(conn, TOOLS_KEY, json.dumps(self.tools.dump()))
        return result

    async def notify(self, call: ToolCall) -> dict[str, bool]:
        args = UiNotifyArgs.model_validate(call.args)
        await self.asker.notify(
            args.title,
            args.body,
            kind=severity_kind(args.severity),
            app=APP,
            ref=call.command_id,  # the feed lists this command too: shown once (#738)
        )
        return {"shown": True}

    # ---------------------------------------------------------------- sensing

    async def poll_if_linked(self, pairing: Any) -> int:
        """Poll only while the pairing's client is connected; return the changes reported."""
        client = getattr(pairing, "client", None)
        if client is None or not getattr(client, "stream_connected", False):
            return 0
        return await self.poll_once()

    async def poll_once(self) -> int:
        """Observe once and commit every change with its sensor state in one transaction.

        A ``GitHubError`` from ``observe`` escapes before any transaction opens, so the previous
        state stands and nothing is queued: the next poll tries again.
        """
        self._adopt_pending_reset()
        first = self.first
        now = self.clock.now()
        generation = self._generation
        changes, adopt = await self.sensor.observe(first)
        if generation != self._generation:
            logger.info(
                "The repositories or the linked install changed during the poll; "
                "polling again next time."
            )
            # Unlike the ``_commit`` failure path below, the sensor never adopted this poll's
            # result — but it may still hold the pre-change world (a reset that has since
            # committed left the store, not memory, holding the new state), so reload it.
            self._reload_saved_state()
            return 0
        before = self.sensor.dump()
        held = self.settler.dump() if self.settler is not None else None
        try:
            reported, holders = self._commit(first, now, changes, adopt)
        except BaseException:
            # The transaction rolled back, so nothing was queued: put the sensor back where the
            # saved state is, or the next poll would start after changes PPMA never received.
            self.sensor.load(before)
            if self.settler is not None and held is not None:
                self.settler.load(held)
            raise
        self.first = False
        return reported + holders

    def _commit(
        self, first: bool, now: datetime, changes: list[Change], adopt: Callable[[], None]
    ) -> tuple[int, int]:
        """Queue the changes (one import session when ``first``; else the settled reports, when
        settling), then the holder changes as plain events, and save the sensor and settling
        state; return how many reports and holder changes were queued."""
        with self.runtime.transaction() as conn:
            if first:
                items = [
                    ImportItem(
                        type=change.type, payload=change.payload, occurred_at=change.occurred_at
                    )
                    for change in changes
                ]
                self.runtime.queue_import(
                    conn, "Git and GitHub history", items, import_id=self.runtime.new_id(now)
                )
            else:
                if self.settler is not None:
                    self.settler.add(changes, now)
                    changes = [folded.report for folded in self.settler.due(now)]
                for change in changes:
                    self.runtime.queue_event(
                        conn, change.type, change.payload, occurred_at=change.occurred_at
                    )
            adopt()
            holders = self.sensor.report_holders(now)
            for change in holders:
                self.runtime.queue_event(
                    conn,
                    change.type,
                    change.payload,
                    occurred_at=change.occurred_at,
                    causation_id=change.causation_id,
                )
            _write(conn, SENSOR_KEY, json.dumps(self.sensor.dump()))
            if self.settler is not None:
                _write(conn, SETTLE_KEY, json.dumps(self.settler.dump()))
            _write(conn, FIRST_KEY, "false")
        return len(changes), len(holders)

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
        shown again on a later pass until the SDK expires it; *Ask me later* waits ten minutes
        first. Ids no longer pending are forgotten.
        """
        pending = self.runtime.pending_confirmations()
        ids = {item.command_id for item in pending}
        self._shown &= ids
        self._later.keep(ids)
        now = self.clock.now().timestamp()
        shown = 0
        for item in pending:
            if item.command_id in self._shown or not self._later.due(item.command_id, now):
                continue
            self._shown.add(item.command_id)
            shown += 1
            try:
                answer = await self._ask(item)
            except KeyError:
                # It expired (or was answered elsewhere) while the dialog was open.
                logger.info("Confirmation %s was no longer pending.", item.command_id)
                continue
            except Exception:
                logger.exception("Asking about %s failed; asking again later.", item.command_id)
                answer = None
            if answer == LATER:
                self._later.later(item.command_id, self.clock.now().timestamp())
            if answer not in (ALLOW, DONT_ALLOW):
                self._shown.discard(item.command_id)
        return shown

    async def _ask(self, pending: Confirmation) -> str | None:
        """Show one confirmation; the decision once the runtime has it, else what was answered."""
        tool = MANIFEST.tool(pending.tool)
        question = confirm_question(
            tool.description if tool is not None else pending.tool,
            pending.args,
            rationale=pending.rationale,
            decision_id=pending.decision_id,
            space=pending.space,
        )
        try:
            answer = await self.asker.choose(
                question.heading,
                question.prompt,
                question.choices,
                self._seconds_left(pending.expires_at),
                kind="decision",
                why=question.why,
                app=APP,
            )
        except NoAnswer:
            # Timed out (a dialog waits at most an hour) or no dialogs here: nobody answered.
            return None
        if answer == ALLOW:
            await self.runtime.confirm(pending.command_id, accept)
        elif answer == DONT_ALLOW:
            await self.runtime.confirm(pending.command_id, reject)
        return answer  # closed without a choice: silence is not a refusal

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
