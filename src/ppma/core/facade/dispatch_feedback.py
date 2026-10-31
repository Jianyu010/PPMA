"""Committed queue facts replace premature mission-start notices."""

from collections.abc import Sequence
from dataclasses import replace

from ppma.core.decisions import CommandDraft, DispatchRequest
from ppma.core.reply_language import HANS, HANT, select


def queued_commands(
    commands: Sequence[CommandDraft], request: DispatchRequest, running: str | None
) -> tuple[CommandDraft, ...]:
    """A notification alongside a held dispatch describes waiting, never execution.

    Only the dispatch's companion is rewritten: a notice bound to an entry the dispatch serves.
    An unbound notice, or one bound elsewhere, is the model's own message about something else
    and keeps the text the checks passed (#2165 review F6).

    The wording is the Core's, composed from the committed queue state alone. The mission goal
    is model text that rule 13 and rule 21 read before the queue was known, so writing it into
    the notice here would put content the owner's clearance and the health-copy backstop never
    saw before the user (#2165 review F5); the notice names the earlier dispatch instead, which
    is an identifier the Core issued, not content.

    Keep the existing command identity, calibration and effect scope. Questions and Core
    notices are independent obligations and must not be overwritten by queue feedback.
    """
    result = []
    for draft in commands:
        if (
            draft.core_notice
            or draft.type != "ui.notify"
            or not set(draft.about).intersection(request.sources)
        ):
            result.append(draft)
            continue
        language = select(str(draft.args.get("body", ""))).language
        if language == HANS:
            title = "任务已排队。尚未启动"
            body = (
                f"正在等待先前任务 {running or '(未知)'} 的执行状态确认或审核完成。"
                "本次任务尚未开始执行。没有新的交付物。"
            )
        elif language == HANT:
            title = "任務已排隊。尚未啟動"
            body = (
                f"正在等待先前任務 {running or '(未知)'} 的執行狀態確認或審核完成。"
                "本次任務尚未開始執行。沒有新的交付物。"
            )
        else:
            title = "Task queued; execution has not started"
            body = (
                "Waiting for execution confirmation or review of earlier task "
                f"{running or '(unknown)'}. "
                "This task has not started and has no new deliverables."
            )
        result.append(replace(draft, args={**draft.args, "title": title, "body": body}))
    return tuple(result)
