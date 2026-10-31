"""Committed queue facts replace premature mission-start notices."""

from collections.abc import Sequence
from dataclasses import replace

from ppma.core.decisions import CommandDraft, DispatchRequest
from ppma.core.reply_language import HANS, HANT, select


def queued_commands(
    commands: Sequence[CommandDraft], request: DispatchRequest, running: str | None
) -> tuple[CommandDraft, ...]:
    """A notification alongside a held dispatch describes waiting, never execution.

    Keep the existing command identity, calibration and effect scope. Questions and Core
    notices are independent obligations and must not be overwritten by queue feedback.
    """
    result = []
    for draft in commands:
        if (
            draft.core_notice
            or draft.type != "ui.notify"
            or (draft.about and not set(draft.about).intersection(request.sources))
        ):
            result.append(draft)
            continue
        language = select(str(draft.args.get("body", ""))).language
        if language == HANS:
            title = "任务已排队。尚未启动"
            body = (
                f"正在等待先前任务 {running or '(未知)'} 的执行状态确认或审核完成。"
                f"本次任务尚未开始执行。没有新的交付物。任务目标: {request.title}"
            )
        elif language == HANT:
            title = "任務已排隊。尚未啟動"
            body = (
                f"正在等待先前任務 {running or '(未知)'} 的執行狀態確認或審核完成。"
                f"本次任務尚未開始執行。沒有新的交付物。任務目標: {request.title}"
            )
        else:
            title = "Task queued; execution has not started"
            body = (
                "Waiting for execution confirmation or review of earlier task "
                f"{running or '(unknown)'}. "
                f"This task has not started and has no new deliverables. Task: {request.title}"
            )
        result.append(replace(draft, args={**draft.args, "title": title, "body": body}))
    return tuple(result)
