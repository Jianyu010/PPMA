"""The one loop that shows an app's asked commands to the person and answers them (#1607).

When a command's calibrated confidence is below its tool's threshold, the runtime parks it
``asking`` (``AppRuntime.pending_confirmations``). Someone has to show it: before #1607 each
connector copied this loop, and the ones that did not (obsidian, the bridge-hosted gcal) left
their asked commands waiting until they expired. :class:`Confirmer` is that loop, once: every
connector, standalone or hosted by the bridge, runs it.

It shows each pending confirmation through an :class:`~ppma_bridge.sdk.dialogs.Asker`, one at a
time. Only a decision settles a command: *Allow* confirms it (the runtime rechecks its deadline
and runs it once), *Don't allow* rejects it. A window closed without a choice, timed out, not
showable here or failing in any other way leaves it asked, and it is shown again on a later pass
until the runtime expires it; *Ask me later* waits ten minutes first. Expiry, at-most-once
execution and restart recovery stay the runtime's: this loop only asks.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from datetime import UTC, datetime

from ppma_bridge.sdk.decisions import Decision, accept, reject
from ppma_bridge.sdk.dialogs import (
    ALLOW,
    DONT_ALLOW,
    LATER,
    Asker,
    Confirm,
    NoAnswer,
    Snooze,
    confirm_question,
)
from ppma_bridge.sdk.runtime import AppRuntime, Confirmation

logger = logging.getLogger("ppma_bridge.sdk.confirmations")

CONFIRM_INTERVAL = 2.0
"""Seconds between passes over the pending confirmations."""

MAX_DIALOG = 3600.0
"""Longest one window waits for an answer: an hour, however far off the command's deadline."""

Describe = Callable[[Confirmation], Confirm | None]
"""An app's own wording for one confirmation; ``None`` falls back to :func:`confirm_question`."""


class _Settled(Exception):
    """The runtime no longer lists this confirmation: it expired, or was answered elsewhere."""


class Confirmer:
    """Show an app's pending confirmations and answer them from the person's decision."""

    def __init__(
        self,
        runtime: AppRuntime,
        asker: Asker,
        *,
        now: Callable[[], datetime] | None = None,
        connected: Callable[[], bool] | None = None,
        describe: Describe | None = None,
        snooze: Snooze | None = None,
    ) -> None:
        """``connected``, when given, holds the windows back while it is false (e.g. unlinked).

        ``describe`` lets an app say what a command does in its own terms (a note's path rather
        than its id); without it, or when it returns ``None``, the tool's description and the
        arguments are shown.
        """
        self.runtime = runtime
        self.asker = asker
        self.now = now or (lambda: datetime.now(UTC))
        self.connected = connected
        self.describe = describe
        self.later = snooze or Snooze()
        self.shown: set[str] = set()
        """Ids on screen, or settled by this loop and not yet gone from the pending list."""

    async def confirm_pending(self) -> int:
        """Show each pending confirmation not on screen yet; return how many were shown."""
        if self.connected is not None and not self.connected():
            return 0
        pending = self.runtime.pending_confirmations()
        ids = {item.command_id for item in pending}
        self.shown &= ids  # forget settled ones
        self.later.keep(ids)
        shown = 0
        for item in pending:
            if item.command_id in self.shown or not self.later.due(
                item.command_id, self.now().timestamp()
            ):
                continue
            self.shown.add(item.command_id)
            shown += 1
            try:
                answer = await self._ask(item)
            except _Settled:
                # It expired, or was answered elsewhere, while the window was open.
                logger.info("Confirmation %s was no longer pending.", item.command_id)
                continue
            except Exception:
                logger.exception("Asking about %s failed; asking again later.", item.command_id)
                answer = None
            if answer == LATER:
                self.later.later(item.command_id, self.now().timestamp())
            if answer not in (ALLOW, DONT_ALLOW):
                self.shown.discard(item.command_id)  # silence is not a refusal: ask again
        return shown

    async def run(self, interval: float = CONFIRM_INTERVAL) -> None:
        """Show pending confirmations until cancelled."""
        while True:
            try:
                await self.confirm_pending()
            except Exception:
                logger.exception("Showing a confirmation failed; trying again shortly.")
            await asyncio.sleep(interval)

    def question(self, item: Confirmation) -> Confirm:
        """How ``item`` is put to the person: the app's own wording, else the generic one."""
        if self.describe is not None:
            try:
                described = self.describe(item)
            except Exception:
                logger.exception("Describing %s failed; showing its arguments.", item.command_id)
                described = None
            if described is not None:
                return described
        tool = self.runtime.manifest.tool(item.tool)
        return confirm_question(
            tool.description if tool is not None else item.tool,
            item.args,
            rationale=item.rationale,
            decision_id=item.decision_id,
            space=item.space,
        )

    async def _ask(self, item: Confirmation) -> str | None:
        """Show one confirmation; record a decision with the runtime; return the answer."""
        question = self.question(item)
        try:
            answer = await self.asker.choose(
                question.heading,
                question.prompt,
                question.choices,
                self._seconds_left(item.expires_at),
                kind="decision",
                why=question.why,
                app=self.runtime.manifest.app,
            )
        except NoAnswer:
            # Timed out (a window waits at most an hour) or no windows here: nobody answered.
            return None
        if answer == ALLOW:
            await self._record(item, accept)
        elif answer == DONT_ALLOW:
            await self._record(item, reject)
        return answer

    async def _record(self, item: Confirmation, decision: Decision) -> None:
        """Tell the runtime how the person decided; a command settled meanwhile raises."""
        try:
            await self.runtime.confirm(item.command_id, decision)
        except KeyError as exc:
            # Only the runtime's "no longer pending" is a settled command: a KeyError from the
            # asker above is a failure to ask, and must be asked again rather than silenced.
            raise _Settled from exc

    def _seconds_left(self, expires_at: datetime | None) -> float:
        """Seconds until the command's deadline, capped at an hour, never below one."""
        if expires_at is None:
            return MAX_DIALOG
        return max(1.0, min((expires_at - self.now()).total_seconds(), MAX_DIALOG))
