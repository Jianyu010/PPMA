"""Opt-in live checks of a running JiuwenSwarm task's states (#807).

The negative module records the failure paths a single blocking send can show. These three need a
concurrent view of the deployment, which the pinned v0.2.7 gateway offers on the same JSON-RPC
entry: ``ListTasks`` scoped to the A2A context this client created, ``GetTask`` for one task, and
``CancelTask``. They answer the issue's remaining cases — a task observed *while pending*, and a
*cancellation* — without control of the deployment.

Never in PR CI: the ``live`` marker is excluded by ``addopts``, and every test skips unless
``PPMA_A2A_LIVE_ENDPOINT`` names the gateway (for the pinned release, ``http://127.0.0.1:19100/a2a``).
"""

import asyncio
import json
import os
import threading
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import build_message
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_http import (
    MAX_RESPONSE_BYTES,
    A2AEndpoint,
    A2AHttpTransport,
    DeploymentAttestation,
    post_json,
    request_headers,
)
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_live_fixture import (
    project_task_listing,
    project_task_reply,
)
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_tasks import (
    TaskSummary,
    build_cancel_task,
    build_get_task,
    build_list_tasks,
    task_in,
    tasks_in,
)
from ppma.hyper_agent.ports.errors import PermanentInferenceError

pytestmark = [
    pytest.mark.live,
    pytest.mark.skipif(
        not os.environ.get("PPMA_A2A_LIVE_ENDPOINT"),
        reason="set PPMA_A2A_LIVE_ENDPOINT to a running JiuwenSwarm A2A gateway",
    ),
]

ENDPOINT = os.environ.get("PPMA_A2A_LIVE_ENDPOINT", "")
TOKEN = os.environ.get("PPMA_A2A_LIVE_TOKEN") or None
RECORD = os.environ.get("PPMA_A2A_LIVE_RECORD")
SLOW_GOAL = "Count slowly from one to two hundred, one number per line, with no other words."
"""Long enough that the task is still working while the test looks it up."""


@pytest.fixture(scope="module")
def endpoint() -> A2AEndpoint:
    """The admitted loopback endpoint; plain HTTP is offered only for the live check."""
    return A2AEndpoint.parse(ENDPOINT, allow_plain_http=True)


@pytest.fixture(scope="module")
def attestation() -> DeploymentAttestation:
    """The pinned profile this client was written against."""
    return DeploymentAttestation(version="v0.2.7", tools="read-only", reasoning_exposed=False)


def _rpc(endpoint: A2AEndpoint, payload: dict[str, Any], *, timeout: float = 30.0) -> object:
    """One task-lookup request with the transport's own header policy."""
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return post_json(endpoint, request_headers(TOKEN), body, timeout, MAX_RESPONSE_BYTES)


def _start_send(
    endpoint: A2AEndpoint, attestation: DeploymentAttestation, request_id: str, context_id: str
) -> tuple[threading.Thread, list[object]]:
    """Send in a thread so a lookup can run while the gateway is still working on it."""
    transport = A2AHttpTransport(endpoint, attestation=attestation, token=TOKEN, timeout=300.0)
    replies: list[object] = []

    def run() -> None:
        replies.append(asyncio.run(transport(build_message(SLOW_GOAL, request_id, context_id))))

    thread = threading.Thread(target=run, daemon=True, name=f"a2a-send-{request_id}")
    thread.start()
    return thread, replies


def _poll(
    read: Callable[[], str],
    *,
    stop: Callable[[str], bool],
    limit_seconds: float,
    interval: float = 1.0,
) -> list[str]:
    """Poll one task's state, keeping each change; return every state seen, in order."""
    deadline = time.monotonic() + limit_seconds
    seen: list[str] = []
    while time.monotonic() < deadline:
        state = read()
        if not seen or seen[-1] != state:
            seen.append(state)
        if stop(state):
            break
        time.sleep(interval)
    return seen


def _listing(endpoint: A2AEndpoint, context_id: str) -> tuple[TaskSummary | None, object]:
    """The first task of this test's own context and the listing that carried it."""
    request_id = f"{context_id}-list"
    reply = _rpc(endpoint, build_list_tasks(request_id, context_id, page_size=1))
    known = tasks_in(reply, request_id, context_id)
    return (known[0] if known else None), reply


def _only_task(endpoint: A2AEndpoint, context_id: str) -> TaskSummary | None:
    return _listing(endpoint, context_id)[0]


def _record(name: str, payload: dict[str, object]) -> None:
    """Keep a *projected* reply: the state alone, never a prompt, an id or a task's text."""
    if not RECORD:
        return
    target = Path(RECORD)
    target.mkdir(parents=True, exist_ok=True)
    path = target / name
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    print(f"[live] recorded {path}")


def test_a_running_send_is_visible_while_pending(
    endpoint: A2AEndpoint, attestation: DeploymentAttestation
) -> None:
    """A task is listable as ``TASK_STATE_WORKING`` before its send has answered.

    This is the issue's "task observed while pending" case. A single blocking send never learns a
    task id before the task is terminal, which is why the client's answer path cannot report a
    pending state; the deployment's own store can, scoped to the context PPMA created.

    The context is unique per run on purpose: the gateway keeps a finished task forever, so a
    reused context would list last run's task and never see this one working.
    """
    context_id = f"live-pending-{uuid4().hex}"
    working: list[object] = []
    """The listing that showed the task working, kept *then*: after the send answers it cannot."""

    def read() -> str:
        task, reply = _listing(endpoint, context_id)
        state = task.state if task is not None else "NONE"
        if state == "TASK_STATE_WORKING" and not working:
            working.append(reply)
        return state

    thread, replies = _start_send(endpoint, attestation, "live-pending", context_id)
    seen = _poll(
        read,
        stop=lambda state: state == "TASK_STATE_WORKING",
        limit_seconds=45.0,
        interval=0.5,
    )
    thread.join(timeout=180)
    print(f"[live] pending states: {seen}; send replied: {bool(replies)}")
    if "TASK_STATE_WORKING" in seen:
        # Project only when a fixture is wanted: the pending-state measurement is not a place for a
        # recording shape to fail it, the same rule the cancel check follows.
        if RECORD and working:
            _record(
                "jiuwenswarm-task-listing-working.json",
                project_task_listing(
                    working[0],
                    expected_request_id=f"{context_id}-list",
                    expected_context_id=context_id,
                    expected_page_size=1,
                ),
            )
        return
    if "TASK_STATE_COMPLETED" in seen:
        # A fast answer leaves no pending window to look at; nothing was measured, so not a pass.
        pytest.skip(f"the task finished before it could be seen working: {seen}")
    pytest.fail(f"the task never appeared in its own context: {seen}")


def test_cancel_is_accepted_and_the_task_is_not_stopped(
    endpoint: A2AEndpoint, attestation: DeploymentAttestation
) -> None:
    """``CancelTask`` is answered, yet the pinned deployment neither stops nor reports cancel.

    This is the issue's *cancellation* case, measured rather than assumed. The pinned release
    accepts the cancel for a task that is still working and keeps processing it: measured on
    2026-10-26, the task stayed ``TASK_STATE_WORKING`` with ``Processing...`` and its artifacts
    never stopped growing. A client therefore cannot treat a cancel as an effect stop — which is
    why PPMA's own wall budget ends only its local wait and reports the send as ambiguous.

    If a future deployment does honour the cancel, this fails on purpose: the plan's fail-closed
    note would then be stale and the client could rely on cancellation.
    """
    context_id = f"live-cancel-{uuid4().hex}"
    thread, replies = _start_send(endpoint, attestation, "live-cancel", context_id)
    waiting = _poll(
        lambda: (_only_task(endpoint, context_id) or TaskSummary("", "NONE")).state,
        stop=lambda state: state == "TASK_STATE_WORKING",
        limit_seconds=45.0,
        interval=0.5,
    )
    task = _only_task(endpoint, context_id)
    print(f"[live] before cancel: {waiting}; task={task}")
    # A task that answered before it could be cancelled measured nothing about cancellation.
    if task is None:
        pytest.fail(f"the task never appeared in its own context: {waiting}")
    if task.state != "TASK_STATE_WORKING":
        pytest.skip(f"the task was already {task.state} before the cancel: {waiting}")

    cancel_reply = _rpc(endpoint, build_cancel_task("live-cancel-request", task.task_id))
    cancelled = task_in(
        cancel_reply, "live-cancel-request", context_id, expected_task_id=task.task_id
    )
    print(f"[live] cancel answered with: {cancelled.state}")
    if RECORD:
        # Project only when recording: the projector is stricter than this check's semantics, and a
        # shape it refuses must not fail the cancel measurement.
        _record(
            "jiuwenswarm-task-cancel-reply.json",
            project_task_reply(
                cancel_reply,
                expected_request_id="live-cancel-request",
                expected_context_id=context_id,
            ),
        )

    def read() -> str:
        reply = _rpc(endpoint, build_get_task("live-cancel-get", task.task_id))
        try:
            return task_in(
                reply, "live-cancel-get", context_id, expected_task_id=task.task_id
            ).state
        except PermanentInferenceError:
            # A deployment that drops the task instead of cancelling it is a different outcome,
            # and a stronger one: the assertion below fails rather than reading it as success.
            return "LOOKUP_REFUSED"

    after = _poll(
        read,
        stop=lambda state: state == "TASK_STATE_COMPLETED",
        limit_seconds=60.0,
    )
    thread.join(timeout=180)
    print(f"[live] after cancel: {after}; send replied: {bool(replies)}")
    assert "TASK_STATE_CANCELED" not in after, (
        "this deployment honours cancellation; the plan's fail-closed note is stale"
    )
    assert "LOOKUP_REFUSED" not in after, (
        "the cancel dropped the task; the plan's fail-closed note is stale"
    )


def test_an_unknown_task_is_refused_by_the_deployment(endpoint: A2AEndpoint) -> None:
    """A task id the deployment does not hold is a remote error, not an empty task.

    It bounds what a client can reconcile: a send whose id was lost before the task was created
    cannot be recovered by guessing, only by listing the context it was sent in.
    """
    unknown = str(uuid4())
    reply = _rpc(endpoint, build_get_task("live-unknown", unknown))
    print(f"[live] unknown task answered: {json.dumps(reply)[:200]}")
    # The evidence is the wire shape: a JSON-RPC error member, not an empty or partial success.
    assert isinstance(reply, Mapping), "an unknown task must not be answered with a bare value"
    assert "error" in reply, "an unknown task must be a remote error"
    assert "result" not in reply, "an unknown task must not be answered with a result"
    with pytest.raises(PermanentInferenceError, match="refused the lookup"):
        task_in(reply, "live-unknown", "live-unknown-ctx", expected_task_id=unknown)
