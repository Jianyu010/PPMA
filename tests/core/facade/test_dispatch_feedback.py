"""Queued mission feedback reports committed execution state instead of proposed starts."""

from dataclasses import replace

import pytest

from ppma.core.decisions import CommandDraft, DispatchRequest
from ppma.core.facade.dispatch_feedback import queued_commands
from ppma.hyper_agent.ports.harness import Budget


def _notice(body: str, about: tuple[str, ...] = ("task",)) -> CommandDraft:
    return CommandDraft(
        target="inbox",
        type="ui.notify",
        args={"title": "Starting", "body": body},
        confidence=0.5,
        calibrated=True,
        about=about,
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
        sources=("task",),
    )
    (queued,) = queued_commands((notice,), request, "old-dispatch")
    assert "old-dispatch" in queued.args["body"]
    assert queued.args["body"] != body
    assert any(word in queued.args["title"] for word in ("尚未启动", "尚未啟動", "not started"))
    assert queued.confidence == notice.confidence
    assert queued.calibrated == notice.calibrated


def test_queue_feedback_never_interpolates_the_mission_goal_into_the_notice() -> None:
    """The notice's text went through rule 13 and rule 21 before the queue was known: the
    mission goal must not be written into it afterwards (#2165 review F5)."""
    goal = "Summarise the AFib readings from my watch"
    request = DispatchRequest(
        title=goal[:60],
        goal=goal,
        completion_criteria=(),
        context=(),
        budget=Budget(max_wall_seconds=600),
        sources=("task",),
    )
    (queued,) = queued_commands((_notice("I am starting it now."),), request, "old")
    text = " ".join(str(value) for value in queued.args.values())
    assert "AFib" not in text
    assert goal[:60] not in text
    # What the Core says here is its own wording about committed queue state.
    assert "old" in text


def test_an_unbound_notice_is_not_rewritten_as_a_dispatch_companion() -> None:
    """A notice bound to nothing is not about this dispatch: its text is the model's own and
    stays as validated (#2165 review F6)."""
    unbound = _notice("Setting a reminder for 18:00", about=())
    request = DispatchRequest(
        title="Slides",
        goal="Generate slides",
        completion_criteria=(),
        context=(),
        budget=Budget(max_wall_seconds=600),
        sources=("task",),
    )
    (kept,) = queued_commands((unbound,), request, "old")
    assert kept == unbound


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
