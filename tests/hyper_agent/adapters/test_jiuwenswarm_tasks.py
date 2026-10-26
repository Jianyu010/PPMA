"""Offline checks of the JiuwenSwarm task lookup and cancel requests (#807)."""

from typing import Any

import pytest

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_tasks import (
    TASK_STATES,
    TERMINAL_STATES,
    build_cancel_task,
    build_get_task,
    build_list_tasks,
    task_in,
    tasks_in,
)
from ppma.hyper_agent.ports.errors import PermanentInferenceError

SECRET = "NEVER_REPORT_THIS_SENTINEL"
REQUEST = "r1"
CONTEXT = "c1"


def _task(
    task_id: str = "t1", state: str = "TASK_STATE_WORKING", *, context: str = CONTEXT
) -> dict[str, Any]:
    return {"id": task_id, "contextId": context, "status": {"state": state}}


def _list_reply(tasks: list[Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": REQUEST, "result": {"tasks": tasks}}


def test_a_listing_names_the_context_and_asks_for_no_text() -> None:
    """The scope is a privacy boundary, not a hint: one store holds every caller's tasks."""
    request = build_list_tasks(REQUEST, CONTEXT)
    assert request["method"] == "ListTasks"
    assert request["id"] == REQUEST
    assert request["jsonrpc"] == "2.0"
    assert request["params"] == {
        "tenant": "",
        "contextId": CONTEXT,
        "pageSize": 1,
        "historyLength": 0,
        "includeArtifacts": False,
    }


def test_an_unscoped_listing_is_refused_before_it_is_sent() -> None:
    with pytest.raises(ValueError, match="context"):
        build_list_tasks(REQUEST, "")


@pytest.mark.parametrize("page_size", [0, 51, -1, True, "1"])
def test_a_page_size_outside_the_bound_is_refused(page_size: Any) -> None:
    with pytest.raises(ValueError, match="page size"):
        build_list_tasks(REQUEST, CONTEXT, page_size=page_size)


def test_lookups_and_cancels_name_the_task() -> None:
    assert build_get_task(REQUEST, "t1")["params"] == {
        "tenant": "",
        "id": "t1",
        "historyLength": 0,
    }
    assert build_cancel_task(REQUEST, "t1")["params"] == {"tenant": "", "id": "t1"}
    assert build_get_task(REQUEST, "t1")["method"] == "GetTask"
    assert build_cancel_task(REQUEST, "t1")["method"] == "CancelTask"
    for build in (build_get_task, build_cancel_task):
        with pytest.raises(ValueError, match="task id"):
            build(REQUEST, "")


def test_a_listing_is_read_as_the_tasks_of_its_context() -> None:
    reply = _list_reply([_task("t1"), _task("t2", "TASK_STATE_COMPLETED")])
    assert tasks_in(reply, REQUEST, CONTEXT) == (
        ("t1", "TASK_STATE_WORKING"),
        ("t2", "TASK_STATE_COMPLETED"),
    )
    assert tasks_in(_list_reply([]), REQUEST, CONTEXT) == ()


def test_a_task_of_another_context_is_a_failure_not_a_result() -> None:
    """A listing must not become a way to read another exchange's tasks."""
    reply = _list_reply([_task("t1"), _task("t2", context="another-context")])
    with pytest.raises(PermanentInferenceError, match="another context"):
        tasks_in(reply, REQUEST, CONTEXT)


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.update(jsonrpc="1.0"),
        lambda r: r.update(id="another-request"),
        lambda r: r.pop("result"),
        lambda r: r.update(result="not an object"),
        lambda r: r["result"].pop("tasks"),
        lambda r: r["result"].update(tasks=None),
        lambda r: r["result"].update(tasks="not a list"),
        lambda r: r["result"].update(tasks=[_task("t1"), "not a task"]),
        lambda r: r["result"]["tasks"][0].pop("id"),
        lambda r: r["result"]["tasks"][0].update(id=""),
        lambda r: r["result"]["tasks"][0].pop("contextId"),
        lambda r: r["result"]["tasks"][0].pop("status"),
        lambda r: r["result"]["tasks"][0].update(status={"state": "TASK_STATE_SLEEPING"}),
        lambda r: r["result"]["tasks"][0].update(status={"state": None}),
    ],
)
def test_an_unclassifiable_listing_is_a_failure_not_an_empty_page(change: Any) -> None:
    reply = _list_reply([_task("t1")])
    change(reply)
    with pytest.raises(PermanentInferenceError):
        tasks_in(reply, REQUEST, CONTEXT)


def test_a_remote_error_is_a_failure_and_its_text_is_not_repeated() -> None:
    """An unsupported method (`-32601`) or an unknown task id is permanent, not retryable."""
    reply = {"jsonrpc": "2.0", "id": REQUEST, "error": {"code": -32601, "message": SECRET}}
    with pytest.raises(PermanentInferenceError) as raised:
        tasks_in(reply, REQUEST, CONTEXT)
    assert SECRET not in str(raised.value)
    with pytest.raises(PermanentInferenceError) as raised:
        task_in(reply, REQUEST, CONTEXT, expected_task_id="t1")
    assert SECRET not in str(raised.value)


def test_one_task_is_read_from_its_own_context() -> None:
    reply = {"jsonrpc": "2.0", "id": REQUEST, "result": _task("t1")}
    assert task_in(reply, REQUEST, CONTEXT, expected_task_id="t1") == (
        "t1",
        "TASK_STATE_WORKING",
    )
    reply["result"] = _task("t1", context="another-context")
    with pytest.raises(PermanentInferenceError, match="another context"):
        task_in(reply, REQUEST, CONTEXT, expected_task_id="t1")


def test_a_reply_that_names_another_task_is_a_failure_not_an_answer() -> None:
    """A context can hold several tasks, so the reply must name the one that was asked for."""
    reply = {"jsonrpc": "2.0", "id": REQUEST, "result": _task("t2")}
    with pytest.raises(PermanentInferenceError, match="another task"):
        task_in(reply, REQUEST, CONTEXT, expected_task_id="t1")
    with pytest.raises(ValueError, match="asked for") as raised:
        task_in(reply, REQUEST, CONTEXT, expected_task_id="")
    assert "t2" not in str(raised.value)


def test_the_terminal_states_are_the_ones_that_will_not_change() -> None:
    assert TERMINAL_STATES < TASK_STATES
    assert "TASK_STATE_WORKING" not in TERMINAL_STATES
    assert {
        "TASK_STATE_COMPLETED",
        "TASK_STATE_FAILED",
        "TASK_STATE_CANCELED",
        "TASK_STATE_REJECTED",
    } == TERMINAL_STATES
