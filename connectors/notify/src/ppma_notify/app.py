"""The notify app on the App SDK: PPMA's notifications, questions and briefs on this Mac (#548).

:class:`NotifyApp` registers the three standard commands PPMA sends when no app can show them:

- ``ui.notify`` (standard): show it through the :class:`~ppma_bridge.sdk.dialogs.Asker` and report
  ``{"shown": true}``.
- ``ui.ask`` (question): a loop takes each new pending question once, shows it (options become
  buttons when there are at most three, a list when there are more, a free-text field when there
  are none), and answers with a ``UiAskResult``. A dialog the user closes is dismissed; one put
  off with *Ask me later* is shown again ten minutes later; one that times out (dialogs wait at
  most an hour) or cannot be shown stays pending and is shown again on a later pass, until the
  runtime records it as expired.
- ``ui.deliver_brief`` (standard): write the brief as markdown under ``<data dir>/briefs/`` and
  notify with its title and first line. Nothing leaves the machine.

One dialog is shown at a time, and a question is never on screen twice at once.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

from ppma_bridge.sdk import AppRuntime, Clock, Question, ToolCall
from ppma_bridge.sdk.dialogs import LATER, Asker, Choice, NoAnswer, Snooze, Why, severity_kind

from ppma_contracts.standard import (
    UI_ASK,
    UI_DELIVER_BRIEF,
    UI_NOTIFY,
    UiAskArgs,
    UiAskResult,
    UiDeliverBriefArgs,
    UiNotifyArgs,
)
from ppma_notify.manifest import APP

LOG = logging.getLogger("ppma_notify.app")

STEP_INTERVAL_S = 1.0
MAX_ASK_TIMEOUT_S = 3600.0
MAX_BUTTON_OPTIONS = 3
BRIEFS_DIR = "briefs"


async def _no_execution_handler(call: ToolCall) -> None:
    """``ui.ask`` needs no execution handler: the user's answer *is* the outcome."""
    return None


class NotifyApp:
    """Register and answer PPMA's ``ui.*`` commands for one runtime."""

    def __init__(
        self,
        runtime: AppRuntime,
        asker: Asker,
        data_dir: Path,
        clock: Clock,
    ) -> None:
        self._runtime = runtime
        self._asker = asker
        self._data_dir = data_dir
        self._clock = clock
        self._shown: set[str] = set()
        self._later = Snooze()
        self._dialog = asyncio.Lock()
        self._register()

    # ---------------------------------------------------------------- registration

    def _register(self) -> None:
        """Register ``ui.notify``, ``ui.ask`` and ``ui.deliver_brief`` on the runtime."""
        runtime = self._runtime

        @runtime.standard(UI_NOTIFY)
        async def _notify(call: ToolCall) -> dict[str, bool]:
            args = UiNotifyArgs.model_validate(call.args)
            await self._asker.notify(
                args.title, args.body, kind=severity_kind(args.severity), app=APP
            )
            return {"shown": True}

        runtime.question(UI_ASK)(_no_execution_handler)

        @runtime.standard(UI_DELIVER_BRIEF)
        async def _deliver_brief(call: ToolCall) -> dict[str, str]:
            args = UiDeliverBriefArgs.model_validate(call.args)
            name = self._save_brief(call.command_id, args.body_markdown)
            await self._asker.notify(args.title, _first_line(args.body_markdown), app=APP)
            return {"saved": name}

    # ---------------------------------------------------------------- ask loop

    async def run(self) -> None:
        """Poll for pending questions every :data:`STEP_INTERVAL_S` until cancelled."""
        while True:
            await asyncio.sleep(STEP_INTERVAL_S)
            try:
                await self.step()
            except asyncio.CancelledError:
                raise
            except Exception:
                LOG.exception("could not show a pending question; will retry")

    async def step(self) -> None:
        """Show each pending question once, one dialog at a time; expired ones are left alone."""
        async with self._dialog:
            pending = self._runtime.pending_questions()
            # Forget questions that are settled, so the set holds only what is still pending.
            ids = {question.command_id for question in pending}
            self._shown &= ids
            self._later.keep(ids)
            for question in pending:
                if question.command_id in self._shown:
                    continue
                if not self._later.due(question.command_id, self._clock.now().timestamp()):
                    continue
                if self._expired(question):
                    continue
                self._shown.add(question.command_id)
                try:
                    await self._show(question)
                except NoAnswer:
                    # Timed out or not showable: nobody answered. Leave it pending; a later pass
                    # shows it again until its deadline.
                    self._shown.discard(question.command_id)

    async def _show(self, question: Question) -> None:
        """Ask one question and turn the answer into the command's outcome."""
        args = UiAskArgs.model_validate(question.args)
        answer = await self._ask(args, self._timeout(question), question)
        if answer == LATER:
            # Put off: still pending; shown again once the snooze is over.
            self._later.later(question.command_id, self._clock.now().timestamp())
            self._shown.discard(question.command_id)
            return
        if answer is None:
            # Closed by the user: record it as dismissed (the runtime makes a late one expired).
            await self._runtime.dismiss_question(question.command_id)
            return
        result = _result(args, answer)
        await self._runtime.answer(question.command_id, result.model_dump(mode="json"))

    async def _ask(self, args: UiAskArgs, timeout_s: float, question: Question) -> str | None:
        """Show the question in the shape its options call for, with what PPMA based it on."""
        why = Why(
            space=question.space, decision_id=question.decision_id, rationale=question.rationale
        )
        if not args.options:
            return await self._asker.text(args.question, "", timeout_s, why=why, app=APP)
        choices = [Choice(option, f"Answers PPMA: {option}") for option in args.options]
        if len(args.options) <= MAX_BUTTON_OPTIONS:
            return await self._asker.choose(
                args.question, "", choices, timeout_s, kind="question", why=why, app=APP
            )
        return await self._asker.pick(args.question, "", choices, timeout_s, why=why, app=APP)

    # ---------------------------------------------------------------- helpers

    def _save_brief(self, command_id: str, body_markdown: str) -> str:
        """Write the brief markdown into ``<data dir>/briefs/`` and return its file name."""
        directory = self._data_dir / BRIEFS_DIR
        directory.mkdir(parents=True, exist_ok=True, mode=0o700)
        stamp = self._clock.now().strftime("%Y%m%dT%H%M%SZ")
        name = f"{stamp}-{command_id}.md"
        descriptor = os.open(directory / name, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as stream:
            stream.write(body_markdown)
        return name

    def _timeout(self, question: Question) -> float:
        """Seconds left to the question's deadline, capped at one hour."""
        if question.expires_at is None:
            return MAX_ASK_TIMEOUT_S
        remaining = (question.expires_at - self._clock.now()).total_seconds()
        return max(1.0, min(remaining, MAX_ASK_TIMEOUT_S))

    def _expired(self, question: Question) -> bool:
        """Whether the question's deadline has passed on the connector's clock."""
        return question.expires_at is not None and self._clock.now() >= question.expires_at


def _result(args: UiAskArgs, answer: str) -> UiAskResult:
    """Build the ``UiAskResult`` for ``answer``, naming its option index when there is one."""
    options = args.options or []
    index = options.index(answer) if answer in options else None
    return UiAskResult(answer=answer, option_index=index)


def _first_line(text: str) -> str:
    """The first non-empty line of ``text`` (the body of a brief notification)."""
    for line in text.splitlines():
        stripped = line.strip()
        if stripped:
            return stripped
    return text.strip()
