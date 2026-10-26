"""Remote task lookup and cancellation for the JiuwenSwarm A2A client (#807).

An abandoned submission is ambiguous: the transport stopped waiting, the gateway may still have
started a task, and the client must never resubmit it. The pinned v0.2.7 deployment serves A2A 1.0
``ListTasks``, ``GetTask`` and ``CancelTask`` on the same JSON-RPC entry as ``SendMessage``
(measured 2026-10-26), so the A2A context this client created is enough to find out what a send
left behind — no task id has to survive an abandoned POST.

A ``ListTasks`` request names that context, and every reply is bound to it: the gateway keeps one
store for all callers and an unfiltered ``ListTasks`` returns their tasks too, so a task of another
context — or any other unclassifiable reply — is a permanent error rather than a result.

A2A 1.0 has no context parameter on ``GetTask`` and ``CancelTask``: they name one task id, and the
context is checked when the reply arrives. A caller must therefore only cancel an id it read from
its own context's listing — binding the reply cannot undo a cancel that already happened.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, NamedTuple

from ppma.hyper_agent.ports.errors import PermanentInferenceError

TASK_STATES = frozenset(
    {
        "TASK_STATE_SUBMITTED",
        "TASK_STATE_WORKING",
        "TASK_STATE_COMPLETED",
        "TASK_STATE_FAILED",
        "TASK_STATE_CANCELED",
        "TASK_STATE_INPUT_REQUIRED",
        "TASK_STATE_REJECTED",
        "TASK_STATE_AUTH_REQUIRED",
    }
)
"""The A2A 1.0 task states this client can name; anything else is unclassifiable."""

TERMINAL_STATES = frozenset(
    {
        "TASK_STATE_COMPLETED",
        "TASK_STATE_FAILED",
        "TASK_STATE_CANCELED",
        # A rejected task is never processed, so polling it further cannot learn anything.
        "TASK_STATE_REJECTED",
    }
)
"""A terminal state will not change; a working or submitted task still might."""

MAX_PAGE_SIZE = 50
"""A lookup is a check, not a dump: larger pages only risk the transport's response cap."""


class TaskSummary(NamedTuple):
    """One task as this client may see it: its id and state, from the context it asked about."""

    task_id: str
    state: str


def build_list_tasks(request_id: str, context_id: str, *, page_size: int = 1) -> dict[str, Any]:
    """One ``ListTasks`` request scoped to the context this client created.

    The scope is mandatory. The gateway holds every caller's tasks in one store, and an unscoped
    listing returns another exchange's prompts and answers; ``historyLength: 0`` with
    ``includeArtifacts: false`` keeps this reply to ids, states and a total, so no mission text
    comes back that this client did not ask for.
    """
    if not context_id:
        raise ValueError("A2A lookup: a context is required to scope the listing")
    if (
        isinstance(page_size, bool)
        or not isinstance(page_size, int)
        or not 1 <= page_size <= MAX_PAGE_SIZE
    ):
        raise ValueError(f"A2A lookup: page size must be 1..{MAX_PAGE_SIZE}")
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "ListTasks",
        "params": {
            # The pinned deployment is single-tenant, and the field is required by A2A 1.0.
            "tenant": "",
            "contextId": context_id,
            "pageSize": page_size,
            "historyLength": 0,
            "includeArtifacts": False,
        },
    }


def build_get_task(request_id: str, task_id: str) -> dict[str, Any]:
    """One ``GetTask`` request for a task this client already saw in its own context."""
    if not task_id:
        raise ValueError("A2A lookup: a task id is required")
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "GetTask",
        "params": {"tenant": "", "id": task_id, "historyLength": 0},
    }


def build_cancel_task(request_id: str, task_id: str) -> dict[str, Any]:
    """One ``CancelTask`` request; the reply is the task as the deployment now holds it."""
    if not task_id:
        raise ValueError("A2A lookup: a task id is required")
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "method": "CancelTask",
        "params": {"tenant": "", "id": task_id},
    }


def tasks_in(response: object, request_id: str, context_id: str) -> tuple[TaskSummary, ...]:
    """Every task the deployment holds for this context, bound to the request that asked.

    The field is required: the pinned deployment answers a context it holds nothing for with
    ``"tasks": []``, so a reply without the field was not classified, and reading it as "nothing
    left behind" is the unsafe direction for an ambiguous submission.
    """
    result = _result(response, request_id)
    if "tasks" not in result:
        raise PermanentInferenceError("A2A lookup: reply names no task list")
    tasks = result["tasks"]
    if not isinstance(tasks, list):
        raise PermanentInferenceError("A2A lookup: malformed task list")
    return tuple(_summary(task, context_id) for task in tasks)


def task_in(
    response: object, request_id: str, context_id: str, *, expected_task_id: str
) -> TaskSummary:
    """The task a ``GetTask`` or ``CancelTask`` reply names, bound to this context *and* that id.

    A context can hold several tasks, so the context alone does not say the reply is about the one
    that was asked for: a reply naming a different task in the same context is a permanent error,
    not an answer — otherwise a cancel could be recorded as applied to a task it never touched.
    """
    if not expected_task_id:
        raise ValueError("A2A lookup: the task id that was asked for is required")
    summary = _summary(_result(response, request_id), context_id)
    if summary.task_id != expected_task_id:
        raise PermanentInferenceError("A2A lookup: the reply names another task")
    return summary


def _result(response: object, request_id: str) -> Mapping[str, Any]:
    """The result object of this exchange's reply; a remote error is permanent, not empty."""
    if not isinstance(response, Mapping):
        raise PermanentInferenceError("A2A lookup: response is not an object")
    if response.get("jsonrpc") != "2.0" or response.get("id") != request_id:
        raise PermanentInferenceError("A2A lookup: JSON-RPC identity mismatch")
    if "error" in response:
        # A deployment without these methods answers `-32601`, and a refused task id answers its
        # own code; both are permanent. The remote message is not repeated: it is the deployment's
        # text, not this client's, and it may quote the request.
        raise PermanentInferenceError("A2A lookup: the deployment refused the lookup")
    result = response.get("result")
    if not isinstance(result, Mapping):
        raise PermanentInferenceError("A2A lookup: missing result")
    return result


def _summary(task: object, context_id: str) -> TaskSummary:
    """One task, admitted only if it belongs to this context and names a known state."""
    if not isinstance(task, Mapping):
        raise PermanentInferenceError("A2A lookup: a task is not an object")
    if task.get("contextId") != context_id:
        raise PermanentInferenceError("A2A lookup: task belongs to another context")
    task_id = task.get("id")
    if not isinstance(task_id, str) or not task_id:
        raise PermanentInferenceError("A2A lookup: a task has no id")
    status = task.get("status")
    if not isinstance(status, Mapping):
        raise PermanentInferenceError("A2A lookup: a task has no status")
    state = status.get("state")
    if not isinstance(state, str) or state not in TASK_STATES:
        raise PermanentInferenceError("A2A lookup: a task has an unknown state")
    return TaskSummary(task_id, state)
