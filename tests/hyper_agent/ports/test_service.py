"""Tests for ``service_class``: which kind of work a request is (#154)."""

import pytest

from ppma.hyper_agent.ports import (
    AnswerShape,
    AskRequest,
    JsonShape,
    OptionsShape,
    ServiceClass,
    TextShape,
    service_class,
)


def _request(task: str, shape: AnswerShape) -> AskRequest:
    return AskRequest(task=task, instructions="i", question="q", shape=shape)


def test_a_closed_option_set_is_system1() -> None:
    request = _request("ingest.gate", OptionsShape(("triage", "ignore")))
    assert service_class(request) is ServiceClass.SYSTEM1


def test_the_class_follows_the_shape_not_the_task_name() -> None:
    """Even a mission's question is System 1 when it offers a closed choice."""
    request = _request("mission.run", OptionsShape(("approve", "reject")))
    assert service_class(request) is ServiceClass.SYSTEM1


@pytest.mark.parametrize("shape", [JsonShape({"type": "object"}), TextShape()])
def test_open_work_is_system2(shape: AnswerShape) -> None:
    """A JSON document or free text is open work, however short the task looks."""
    assert service_class(_request("command.decide", shape)) is ServiceClass.SYSTEM2
