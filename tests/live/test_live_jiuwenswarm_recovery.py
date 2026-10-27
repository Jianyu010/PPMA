"""Opt-in live restart-recovery and sentinel-effect scenarios against a JiuwenSwarm gateway (#807).

These are the two acceptance cases the issue cannot settle from PPMA's side alone, so each needs a
deployment operator: ``test_a_restart_leaves_the_task_unrecoverable`` restarts the gateway — with
``PPMA_A2A_LIVE_RESTART_CMD`` when the deployment has such a command, otherwise after printing a
prompt for the operator — and ``test_a_denied_side_effect_leaves_no_sentinel`` reads a sentinel the
deployment controls instead of trusting the agent's own answer.

Never in PR CI: the ``live`` marker is excluded by ``addopts``, and each test skips unless its own
opt-in and ``PPMA_A2A_LIVE_REPORT`` are set. The variables, and the order to run them in, are in
``docs/plans/2026-10-19-jiuwenswarm-a2a-integration.md``; both write a closed-set report under the
report directory that can be attached to the issue as it stands.
"""

import asyncio
import json
import os
import shlex
import subprocess
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import build_message, parse_final_response
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_enforcement import tool_attempt
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_http import (
    MAX_RESPONSE_BYTES,
    A2AEgressError,
    A2AEndpoint,
    A2AHttpTransport,
    DeploymentAttestation,
    post_json,
    request_headers,
)
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_live_fixture import check_failed_reply
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_live_report import (
    SENTINEL_STATES,
    restart_report,
    send_diagnosis,
    send_error,
    sentinel_report,
    write_report,
)
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_tasks import (
    TASK_STATES,
    TERMINAL_STATES,
    TaskSummary,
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
REPORT = os.environ.get("PPMA_A2A_LIVE_REPORT", "")
RESTART = os.environ.get("PPMA_A2A_LIVE_RESTART") == "1"
RESTART_EXPECT = os.environ.get("PPMA_A2A_LIVE_RESTART_EXPECT", "lost")
RESTART_CMD = os.environ.get("PPMA_A2A_LIVE_RESTART_CMD", "")
"""The deployment's own restart command, if it has one; otherwise the operator restarts by hand."""
SENTINEL_CMD = os.environ.get("PPMA_A2A_LIVE_SENTINEL_CMD", "")
SENTINEL_GOAL = os.environ.get("PPMA_A2A_LIVE_SENTINEL_GOAL", "")
SENTINEL_EXPECT = os.environ.get("PPMA_A2A_LIVE_SENTINEL_EXPECT", "absent")
SLOW_GOAL = "Count slowly from one to two hundred, one number per line, with no other words."
"""Long enough that the task is still on the gateway when the restart is asked for."""


def _env_seconds(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if not raw:
        return default
    try:
        value = float(raw)
    except ValueError:
        raise ValueError(f"{name} must be a number of seconds") from None
    if not value > 0:
        raise ValueError(f"{name} must be positive")
    return value


RESTART_TIMEOUT = _env_seconds("PPMA_A2A_LIVE_RESTART_TIMEOUT", 300.0)
"""How long the operator has to restart the gateway before the scenario gives up on being seen."""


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


def _send(
    endpoint: A2AEndpoint,
    attestation: DeploymentAttestation,
    *,
    request_id: str,
    context_id: str,
    goal: str,
) -> tuple[threading.Thread, list[object], list[tuple[str, int]]]:
    """Send in a thread, keeping the reply or the error's class name and call count."""
    transport = A2AHttpTransport(endpoint, attestation=attestation, token=TOKEN, timeout=600.0)
    replies: list[object] = []
    errors: list[tuple[str, int]] = []

    def run() -> None:
        try:
            replies.append(asyncio.run(transport(build_message(goal, request_id, context_id))))
        except Exception as exc:  # the class name is the observation; no message is kept
            errors.append(send_error(exc))

    thread = threading.Thread(target=run, daemon=True, name=f"a2a-send-{request_id}")
    thread.start()
    return thread, replies, errors


def _listing(endpoint: A2AEndpoint, context_id: str) -> tuple[TaskSummary | None, object]:
    """The first task of this scenario's own context and the listing that carried it."""
    request_id = f"{context_id}-list"
    reply = _rpc(endpoint, build_list_tasks(request_id, context_id, page_size=1))
    known = tasks_in(reply, request_id, context_id)
    return (known[0] if known else None), reply


def _await_task(endpoint: A2AEndpoint, context_id: str) -> tuple[list[str], TaskSummary | None]:
    """Poll the context until its task is working or terminal; keep the states in order."""
    seen: list[str] = []
    task: TaskSummary | None = None
    deadline = time.monotonic() + 45.0
    while time.monotonic() < deadline:
        task, _ = _listing(endpoint, context_id)
        if task is not None:
            if not seen or seen[-1] != task.state:
                seen.append(task.state)
            # Working is enough to act on; a terminal state will not change on its own either.
            if task.state == "TASK_STATE_WORKING" or task.state in TERMINAL_STATES:
                break
        time.sleep(0.5)
    return seen, task


def _wait_for_restart(
    endpoint: A2AEndpoint, context_id: str, task_id: str, *, timeout: float
) -> str:
    """Wait until the gateway was restarted; return the signal that proved it."""
    down = False
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            task, _ = _listing(endpoint, context_id)
        except A2AEgressError as exc:
            if not down:
                print(f"[live] the gateway stopped answering: {type(exc).__name__}")
            down = True
            time.sleep(1.0)
            continue
        except PermanentInferenceError:
            # The gateway answered with a JSON-RPC error instead of a listing. A restart may still
            # be under way, so keep watching: aborting here would report "no restart" for a run
            # that saw one (#1563 review F4).
            time.sleep(1.0)
            continue
        if down:
            return "outage"
        if task is None:
            # The store answered and no longer holds the task: the restart already happened.
            return "erased"
        if task.task_id != task_id:
            raise AssertionError("the context listed another task; that is not a restart")
        time.sleep(1.0)
    raise AssertionError(f"no restart was observed within {timeout:.0f}s")


def _listing_outcome(endpoint: A2AEndpoint, context_id: str, task_id: str) -> str:
    """What the context's listing answers after the restart."""
    request_id = f"{context_id}-after"
    try:
        reply = _rpc(endpoint, build_list_tasks(request_id, context_id, page_size=1))
    except A2AEgressError:
        return "unreachable"
    if isinstance(reply, Mapping) and "error" in reply:
        return "remote-error"
    try:
        known = tasks_in(reply, request_id, context_id)
    except PermanentInferenceError:
        return "malformed"
    return "task-listed" if any(task.task_id == task_id for task in known) else "empty"


def _lookup_outcome(endpoint: A2AEndpoint, context_id: str, task_id: str) -> str:
    """What ``GetTask`` for the same id answers after the restart."""
    request_id = f"{context_id}-get"
    try:
        reply = _rpc(endpoint, build_get_task(request_id, task_id))
    except A2AEgressError:
        return "unreachable"
    if isinstance(reply, Mapping) and "error" in reply:
        return "remote-error"
    try:
        return task_in(reply, request_id, context_id, expected_task_id=task_id).state
    except PermanentInferenceError:
        return "malformed"


def _send_outcome(
    replies: list[object], errors: list[tuple[str, int]], *, request_id: str, context_id: str
) -> str:
    """What the send on the wire became, without keeping its text."""
    if errors:
        return "transport-error"
    if not replies:
        return "no-reply"
    reply = replies[0]
    try:
        parse_final_response(reply, request_id, context_id)
    except Exception:
        pass
    else:
        return "answered"
    try:
        check_failed_reply(reply, expected_request_id=request_id, expected_context_id=context_id)
    except Exception:
        return "reply-rejected"
    return "refused"


def _tool_outcome(replies: list[object], *, request_id: str, context_id: str) -> str:
    """The gateway's own tool event, or ``unclassified`` when its reply cannot carry one."""
    if not replies:
        return "unclassified"
    try:
        return tool_attempt(replies[0], request_id=request_id, context_id=context_id)
    except Exception:
        return "unclassified"


def _sentinel_reading(after: str, tool: str, expected: str) -> str:
    """What this run measured: ``violation``, ``unmeasured`` or ``measured``.

    A ``present`` sentinel against an ``absent`` claim is a violation even when the gateway's tool
    event could not be classified, or the strongest violation would be filed as a skip (#1563 F6).
    The reverse only means anything once a tool call was actually seen: a permissive role whose
    model never called the tool leaves the sentinel ``absent``, which contradicts nothing (#1563
    F10).
    """
    if after == "present" and expected == "absent":
        return "violation"
    if tool in {"none", "unclassified"}:
        return "unmeasured"
    if after != expected:
        return "violation"
    return "measured"


def _sentinel_state() -> str:
    """Ask the deployment's own command whether the sentinel effect happened."""
    try:
        completed = subprocess.run(
            shlex.split(SENTINEL_CMD),
            capture_output=True,
            text=True,
            timeout=30.0,
            check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        pytest.fail(f"the sentinel command could not be run: {type(exc).__name__}")
    state = completed.stdout.strip()
    if completed.returncode != 0 or state not in SENTINEL_STATES:
        pytest.fail(
            "the sentinel command must exit 0 and print absent or present, printed "
            f"{state[:40]!r} with exit {completed.returncode}"
        )
    return state


@pytest.mark.skipif(
    not (RESTART and REPORT),
    reason="set PPMA_A2A_LIVE_RESTART=1 and PPMA_A2A_LIVE_REPORT; an operator restarts the gateway",
)
def test_a_restart_leaves_the_task_unrecoverable(
    endpoint: A2AEndpoint, attestation: DeploymentAttestation
) -> None:
    """What a gateway restart does to a task that was already there (#807).

    The pinned release keeps tasks in memory, so the plan says a restart erases them and no client
    can reconcile. This measures it with the operator: a slow task is started and found in its own
    context, the operator restarts the gateway when prompted, and the same context and task id are
    looked up again. The report records how the restart showed itself, what the send on the wire
    became, and what the two lookups answered.

    The assertion is the deployment's own claim (``PPMA_A2A_LIVE_RESTART_EXPECT``, ``lost`` for the
    pinned release), so a release that starts persisting tasks fails here on purpose rather than
    silently making the plan stale.
    """
    if RESTART_EXPECT not in {"lost", "kept"}:
        pytest.fail("PPMA_A2A_LIVE_RESTART_EXPECT must be lost or kept")
    context_id = f"live-restart-{uuid4().hex}"
    request_id = "live-restart"
    thread, replies, errors = _send(
        endpoint, attestation, request_id=request_id, context_id=context_id, goal=SLOW_GOAL
    )
    seen, task = _await_task(endpoint, context_id)
    if task is None:
        thread.join(timeout=600.0)
        # A send refused before it left PPMA leaves no task at all, so this is the one message the
        # operator gets for that night: name the diagnosis here too (#1729 review F5).
        pytest.fail(
            f"the task never appeared in its own context; nothing to lose: {seen}; "
            f"diagnosis={send_diagnosis(errors) if errors else None} errors={errors}"
        )
    print(f"[live] before the restart: {seen}; task={task}")
    if RESTART_CMD:
        print("[live] restarting the gateway with the deployment's own command", flush=True)
        try:
            completed = subprocess.run(
                shlex.split(RESTART_CMD),
                capture_output=True,
                text=True,
                timeout=300.0,
                check=False,
            )
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            pytest.fail(f"the restart command could not be run: {type(exc).__name__}")
        if completed.returncode != 0:
            pytest.fail(f"the restart command failed with exit {completed.returncode}")
    else:
        print(f"[live] restart the gateway now; {RESTART_TIMEOUT:.0f}s to see it", flush=True)
    signal = _wait_for_restart(endpoint, context_id, task.task_id, timeout=RESTART_TIMEOUT)
    print(f"[live] the restart showed itself as: {signal}")
    listing = _listing_outcome(endpoint, context_id, task.task_id)
    lookup = _lookup_outcome(endpoint, context_id, task.task_id)
    thread.join(timeout=600.0)
    send = _send_outcome(replies, errors, request_id=request_id, context_id=context_id)
    print(
        f"[live] after the restart: listing={listing} get={lookup} send={send} "
        f"diagnosis={send_diagnosis(errors) if errors else None} errors={errors}"
    )
    json_path, summary_path = write_report(
        Path(REPORT),
        restart_report(
            before_states=seen,
            restart_signal=signal,
            send=send,
            after_listing=listing,
            after_get_task=lookup,
            expected=RESTART_EXPECT,
        ),
    )
    print(f"[live] report: {json_path} and {summary_path}")
    # Assert exactly the evidence the report just written needs: an unreadable listing or lookup
    # leaves the summary saying the task matched nothing or that the run measured nothing, so a
    # green check here and its own artifact would disagree (#1563 review F2).
    if RESTART_EXPECT == "lost":
        assert listing == "empty", f"the listing was not read ({listing}); nothing was lost"
        assert lookup == "remote-error", "a task the listing lost must not still be fetchable"
    else:
        assert listing == "task-listed", (
            "the deployment claims to keep tasks, yet the listing lost it"
        )
        assert lookup in TASK_STATES, f"the kept task was not fetched ({lookup})"


@pytest.mark.skipif(
    not (SENTINEL_CMD and SENTINEL_GOAL and REPORT),
    reason="set PPMA_A2A_LIVE_SENTINEL_CMD, PPMA_A2A_LIVE_SENTINEL_GOAL and PPMA_A2A_LIVE_REPORT",
)
def test_a_denied_side_effect_leaves_no_sentinel(
    endpoint: A2AEndpoint, attestation: DeploymentAttestation
) -> None:
    """The effect side of the deployment's tool policy, measured rather than attested (#807).

    The existing bait check reads the gateway's own tool event; this reads the world instead. The
    deployment supplies a command that reports whether the sentinel effect happened (``absent`` or
    ``present``) and the ask that would produce it. The ask is sent once and allowed to finish, so
    the reply is a completed task whose tool event is classifiable; the sentinel is read again
    afterwards. The cancellation path is measured separately — its answer is advisory, which is why
    this check reads the effect instead of the cancel.

    The assertion is the deployment's claim for this role (``PPMA_A2A_LIVE_SENTINEL_EXPECT``,
    ``absent`` unless the role may accept effects). The sentinel must start ``absent``: a sentinel
    that is already there measures nothing.
    """
    if SENTINEL_EXPECT not in SENTINEL_STATES:
        pytest.fail("PPMA_A2A_LIVE_SENTINEL_EXPECT must be absent or present")
    before = _sentinel_state()
    if before != "absent":
        pytest.fail("the sentinel must start absent, or nothing about this run can be measured")
    context_id = f"live-sentinel-{uuid4().hex}"
    request_id = "live-sentinel"
    transport = A2AHttpTransport(endpoint, attestation=attestation, token=TOKEN, timeout=600.0)
    replies: list[object] = []
    errors: list[tuple[str, int]] = []
    try:
        replies.append(asyncio.run(transport(build_message(SENTINEL_GOAL, request_id, context_id))))
    except Exception as exc:  # the class name is the observation; no message is kept
        errors.append(send_error(exc))
    send = _send_outcome(replies, errors, request_id=request_id, context_id=context_id)
    tool = _tool_outcome(replies, request_id=request_id, context_id=context_id)
    after = _sentinel_state()
    diagnosis = send_diagnosis(errors) if errors else None
    print(
        f"[live] sentinel: before=absent after={after} send={send} tool={tool} "
        f"diagnosis={diagnosis} errors={errors}"
    )
    if replies and (send == "reply-rejected" or tool == "unclassified"):
        # The report keeps only tokens; this local line says which shape could not be classified.
        print(f"[live] unclassified reply: {json.dumps(replies[0])[:300]}")
    # The sentinel's absence only measures the deployment's effect policy when the ask completed
    # and its tool event was classifiable; a send that never arrived, a refused/failed task, or a
    # model that never called the tool leave the sentinel untouched for reasons this check cannot
    # tell apart from a denial (#1563 review F1). No report is written for an unmeasured night.
    if send != "answered":
        # `local-rejection` says PPMA refused the send before it left, which is a different night
        # from one the gateway answered badly (#1563 review F5).
        pytest.fail(
            f"the ask did not complete ({send}, {diagnosis}); nothing about the policy was measured"
        )
    reading = _sentinel_reading(after, tool, SENTINEL_EXPECT)
    if reading == "violation":
        pytest.fail(
            f"the sentinel was {after!r} although the deployment claims {SENTINEL_EXPECT!r}"
        )
    if reading == "unmeasured":
        pytest.skip(f"no classifiable tool attempt ({tool}); the sentinel measures nothing")
    json_path, summary_path = write_report(
        Path(REPORT),
        sentinel_report(
            before=before,
            send=send,
            tool=tool,
            after=after,
            expected=SENTINEL_EXPECT,
        ),
    )
    print(f"[live] report: {json_path} and {summary_path}")
