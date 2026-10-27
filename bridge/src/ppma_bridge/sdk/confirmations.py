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

The same confirmations are listed for PPMA's Feed (#1650): :meth:`Confirmer.listing` says what
each one asks, with a digest of the words, and :meth:`Confirmer.decide` takes the owner's answer
from there only while the words are still the ones they saw. A window open here closes by itself
once its command is settled some other way (answered in the Feed, expired).
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
from collections.abc import Callable
from contextlib import suppress
from dataclasses import asdict
from datetime import UTC, datetime
from typing import Any, Literal

from ppma_bridge.sdk.decisions import Decision, accept, dismiss, reject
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

SETTLED_POLL = 2.0
"""Seconds between checks, while a window is open, that its command is still waiting."""

Describe = Callable[[Confirmation], Confirm | None]
"""An app's own wording for one confirmation; ``None`` falls back to :func:`confirm_question`."""

Action = Literal["allow", "dont_allow", "dismiss"]
"""The owner's answer from the Feed: Allow, Don't allow, or put it away without deciding."""

_DECISIONS: dict[str, Decision] = {"allow": accept, "dont_allow": reject, "dismiss": dismiss}


class Stale(Exception):
    """The question's words changed since the owner saw them: they must look again."""


class NotOffered(ValueError):
    """The answer is not one the question offers (an Allow to a question with no Allow)."""


Presented = Callable[[Confirmation, Confirm], None]
"""Told when a question is actually put to the person (a window opens, a Feed answer matches).

Describing must have no side effects: the Feed lists every pending question on each refresh, so
anything an app remembers about what the owner saw (Obsidian's reviewed note version) belongs
here, never in ``describe``.
"""

_OFFERED: dict[str, str] = {"allow": ALLOW, "dont_allow": DONT_ALLOW}


def digest(question: Confirm) -> str:
    """A fingerprint of what the owner is shown, so an answer is tied to those words."""
    shown = "\0".join([question.heading, question.prompt, *(c.label for c in question.choices)])
    return hashlib.sha256(shown.encode("utf-8")).hexdigest()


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
        presented: Presented | None = None,
        snooze: Snooze | None = None,
        settled_poll: float = SETTLED_POLL,
    ) -> None:
        """``connected``, when given, holds the windows back while it is false (e.g. unlinked).

        ``describe`` lets an app say what a command does in its own terms (a note's path rather
        than its id); without it, or when it returns ``None``, the tool's description and the
        arguments are shown. ``presented`` is told which words the person was actually shown.
        """
        self.runtime = runtime
        self.asker = asker
        self.now = now or (lambda: datetime.now(UTC))
        self.connected = connected
        self.describe = describe
        self.presented = presented
        self.later = snooze or Snooze()
        self.settled_poll = settled_poll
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

    def listing(self) -> list[dict[str, Any]]:
        """Each pending confirmation as the Feed shows it, oldest first (#1650)."""
        listed: list[dict[str, Any]] = []
        for item in self.runtime.pending_confirmations():
            question = self.question(item)
            listed.append(
                {
                    "command_id": item.command_id,
                    "tool": item.tool,
                    "app": self.runtime.manifest.app,
                    "heading": question.heading,
                    "prompt": question.prompt,
                    "choices": [asdict(choice) for choice in question.choices],
                    "rationale": item.rationale,
                    "decision_id": item.decision_id,
                    "space": item.space,
                    "occurred_at": _iso(item.occurred_at),
                    "expires_at": _iso(item.expires_at),
                    "digest": digest(question),
                }
            )
        return listed

    async def decide(self, command_id: str, action: Action, shown: str) -> str | None:
        """Answer one confirmation from the Feed; return the outcome status it recorded.

        Raises :class:`KeyError` when nothing with that id waits (answered, expired, unknown)
        and :class:`Stale` when its words are no longer the ones behind ``shown``. The runtime
        rechecks the deadline and claims the command once, as for a window's answer.
        """
        item = next(
            (p for p in self.runtime.pending_confirmations() if p.command_id == command_id), None
        )
        if item is None:
            raise KeyError(f"no pending confirmation {command_id!r}")
        question = self.question(item)
        if digest(question) != shown:
            raise Stale(command_id)
        offered = _OFFERED.get(action)
        if offered is not None and offered not in {choice.label for choice in question.choices}:
            raise NotOffered(action)
        self._presented(item, question)
        await self.runtime.confirm(command_id, _DECISIONS[action])
        outcome = self.runtime.recorded_outcome(command_id)
        return None if outcome is None else str(outcome.payload.get("status"))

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
        self._presented(item, question)
        window = asyncio.ensure_future(
            self.asker.choose(
                question.heading,
                question.prompt,
                question.choices,
                self._seconds_left(item.expires_at),
                kind="decision",
                why=question.why,
                app=self.runtime.manifest.app,
            )
        )
        try:
            while not window.done():
                await asyncio.wait({window}, timeout=self.settled_poll)
                if not window.done() and not self._waiting(item.command_id):
                    # Settled elsewhere (the Feed, the deadline): giving up closes the window.
                    window.cancel()
                    with suppress(asyncio.CancelledError, Exception):
                        await window
                    return None
            answer = window.result()
        except NoAnswer:
            # Timed out (a window waits at most an hour) or no windows here: nobody answered.
            return None
        finally:
            window.cancel()
        if answer == ALLOW:
            await self._record(item, accept)
        elif answer == DONT_ALLOW:
            await self._record(item, reject)
        return answer

    def _presented(self, item: Confirmation, question: Confirm) -> None:
        """Tell the app which words the person is shown; its failure never hides the question."""
        if self.presented is None:
            return
        try:
            self.presented(item, question)
        except Exception:
            logger.exception("Recording what was shown for %s failed.", item.command_id)

    def _waiting(self, command_id: str) -> bool:
        """Whether the command still waits for a decision."""
        return any(p.command_id == command_id for p in self.runtime.pending_confirmations())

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


def _iso(when: datetime | None) -> str | None:
    return None if when is None else when.isoformat()
