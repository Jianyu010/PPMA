"""Queued mission feedback reports committed execution state instead of proposed starts."""

from dataclasses import replace

import pytest

from ppma.core.decisions import CommandDraft, DispatchRequest
from ppma.core.facade.dispatch_feedback import queued_commands
from ppma.hyper_agent.ports.harness import Budget


def _notice(body: str) -> CommandDraft:
    return CommandDraft(
        target="inbox",
        type="ui.notify",
        args={"title": "Starting", "body": body},
        confidence=0.5,
        calibrated=True,
        rationale="a mission was proposed",
    )


@pytest.mark.parametrize(
    "body", ["I am retrying the slides now.", "我再派一次幻灯片任务。", "我再派一次簡報任務。"]
)
def test_a_queued_retry_names_its_blocker_and_does_not_claim_to_have_started(body: str) -> None:
    notice = _notice(body)
    request = DispatchRequest(
        title="PPMA slides",
        goal="Generate slides",
        completion_criteria=("pptx exists",),
        context=(),
        budget=Budget(max_wall_seconds=600),
    )
    (queued,) = queued_commands((notice,), request, "old-dispatch")
    assert "old-dispatch" in queued.args["body"]
    assert "PPMA slides" in queued.args["body"]
    assert queued.args["body"] != body
    assert any(word in queued.args["title"] for word in ("尚未启动", "尚未啟動", "not started"))
    assert queued.confidence == notice.confidence
    assert queued.calibrated == notice.calibrated


def test_queued_feedback_preserves_questions_external_commands_and_core_notices() -> None:
    notice = _notice("I am starting.")
    commands = (
        replace(notice, core_notice=True),
        replace(notice, type="ui.ask"),
        replace(notice, target="code", type="code.write"),
    )
    request = DispatchRequest(
        title="Slides",
        goal="Generate slides",
        completion_criteria=(),
        context=(),
        budget=Budget(max_wall_seconds=600),
    )
    assert queued_commands(commands, request, "old") == commands


def test_queue_feedback_preserves_an_unrelated_notice_and_corrects_an_app_companion() -> None:
    unrelated = replace(_notice("An unrelated reminder"), about=("other",))
    companion = replace(_notice("Starting the task"), target="notes", about=("task",))
    request = DispatchRequest(
        title="Slides",
        goal="Generate slides",
        completion_criteria=(),
        context=(),
        budget=Budget(max_wall_seconds=600),
        sources=("task",),
    )
    kept, queued = queued_commands((unrelated, companion), request, "old")
    assert kept == unrelated
    assert queued.target == "notes"
    assert queued.about == ("task",)
    assert "not started" in queued.args["title"]
