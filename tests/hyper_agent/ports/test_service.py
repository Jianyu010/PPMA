"""Tests for ``service_class``: which kind of work a request is (#154)."""

import pytest

from ppma.hyper_agent.ports import (
    AnswerShape,
    AskRequest,
    JsonShape,
    OptionsShape,
    ServiceClass,
    Task,
    TextShape,
    service_class,
)

_JSON = JsonShape({"type": "object"})


def _request(task: str, shape: AnswerShape) -> AskRequest:
    return AskRequest(task=task, instructions="i", question="q", shape=shape)


def test_a_closed_option_set_is_system1() -> None:
    request = _request(Task.COMMAND_EXIT_CHECK, OptionsShape(("keep_hour", "keep_day")))
    assert service_class(request) is ServiceClass.SYSTEM1


def test_the_class_follows_the_shape_not_the_task_name() -> None:
    """Even a mission's question is System 1 when it offers a closed choice."""
    request = _request(Task.MISSION_RUN, OptionsShape(("approve", "reject")))
    assert service_class(request) is ServiceClass.SYSTEM1


@pytest.mark.parametrize("shape", [_JSON, TextShape()])
def test_open_work_is_system2(shape: AnswerShape) -> None:
    """A JSON document or free text is open work, however short the task looks."""
    assert service_class(_request(Task.COMMAND_DECIDE, shape)) is ServiceClass.SYSTEM2


@pytest.mark.parametrize("task", [Task.INGEST_GATE, Task.INGEST_GATE.value])
def test_the_ingestors_gate_is_system1_in_its_own_json_shape(task: str) -> None:
    """The gate is System 1 by task: an event waits on its answer, whatever shape that has.

    Its answer names the categories the event touches, a reason and whether the early wake
    applies, which no closed option set can carry — so the gate keeps its JSON answer, and the
    task rather than the shape is what puts its ask ahead of open work (#154). Both spellings of
    the name classify alike: the Core passes the ``Task`` member, and a route key or a test may
    pass the value.
    """
    assert service_class(_request(task, _JSON)) is ServiceClass.SYSTEM1


@pytest.mark.parametrize("task", [Task.INGEST_EXTRACT, Task.INGEST_JURISDICTION])
def test_only_the_gate_is_named_and_the_work_it_starts_waits(task: str) -> None:
    """The ingest asks a gate verdict can set off are open work: one task listed, not a prefix."""
    assert service_class(_request(task, _JSON)) is ServiceClass.SYSTEM2
