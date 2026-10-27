"""Zero-network negative checks for shareable JiuwenSwarm live fixtures (#807)."""

from __future__ import annotations

import json
from collections.abc import Callable
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import parse_final_response
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_live_fixture import (
    MAX_FAILED_STATUS_TEXT,
    TASK_FIXTURE_CONTEXT_ID,
    TASK_FIXTURE_REQUEST_ID,
    TASK_FIXTURE_TASK_ID,
    check_failed_reply,
    project_card,
    project_completed_reply,
    project_task_listing,
    project_task_reply,
)
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_tasks import (
    TaskSummary,
    task_in,
    tasks_in,
)
from ppma.hyper_agent.ports.errors import PermanentInferenceError

SECRET = "NEVER_WRITE_THIS_SENTINEL"


def _reply() -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": "request-secret",
        "result": {
            "task": {
                "id": "task-secret",
                "contextId": "context-secret",
                "status": {
                    "state": "TASK_STATE_COMPLETED",
                },
                "history": [{"parts": [{"text": SECRET}]}],
                "artifacts": [
                    {
                        "name": "response",
                        "parts": [{"text": "pong"}, {"text": "pong"}],
                        "metadata": {"external_session_id": "context-secret"},
                    },
                ],
            }
        },
    }


def _project(
    raw: object,
    *,
    validated_report: str = "pong",
    expected_request_id: str = "request-secret",
    expected_context_id: str = "context-secret",
) -> dict[str, object]:
    return project_completed_reply(
        raw,
        validated_report=validated_report,
        expected_request_id=expected_request_id,
        expected_context_id=expected_context_id,
    )


def test_projection_never_persists_history_reasoning_or_ids() -> None:
    reply = _project(_reply())
    serialized = json.dumps(reply)
    for forbidden in (
        SECRET,
        "request-secret",
        "task-secret",
        "context-secret",
        "history",
        "metadata",
        "tool_trace",
    ):
        assert forbidden not in serialized
    payload = cast(dict[str, Any], reply)
    assert payload["result"]["task"]["status"]["state"] == "TASK_STATE_COMPLETED"
    assert payload["result"]["task"]["artifacts"][0]["parts"] == [{"text": "pong"}]


@pytest.mark.parametrize("mutation", ["missing", "pending", "duplicate", "invalid_parts"])
def test_projection_refuses_unexpected_envelopes(mutation: str) -> None:
    raw = _reply()
    task = raw["result"]["task"]
    if mutation == "missing":
        del raw["result"]
    elif mutation == "pending":
        task["status"]["state"] = "TASK_STATE_WORKING"
    elif mutation == "duplicate":
        task["artifacts"].append({"name": "response", "parts": [{"text": "pong"}]})
    else:
        task["artifacts"][0]["parts"] = [{"data": SECRET}]
    expected = {
        "missing": "missing result",
        "pending": "nonterminal task",
        "duplicate": "unexpected artifact",
        "invalid_parts": "unexpected part content",
    }[mutation]
    with pytest.raises(ValueError, match=expected):
        _project(raw)


@pytest.mark.parametrize("mutation", ["remote_error", "thought", "file", "wrong_text"])
def test_projection_refuses_remote_errors_reasoning_and_fabricated_text(
    mutation: str,
) -> None:
    raw = _reply()
    if mutation == "remote_error":
        raw["error"] = {"message": SECRET}
    elif mutation == "thought":
        raw["result"]["task"]["artifacts"][0]["metadata"]["jiuwen_thought"] = True
    elif mutation == "file":
        raw["result"]["task"]["artifacts"][0]["parts"][0]["file"] = SECRET
    else:
        raw["result"]["task"]["artifacts"][0]["parts"] = [{"text": SECRET}]
    expected = {
        "remote_error": "remote error envelope",
        "thought": "unexpected artifact metadata",
        "file": "unexpected part content",
        "wrong_text": "unexpected part content",
    }[mutation]
    with pytest.raises(ValueError, match=expected):
        _project(raw)


@pytest.mark.parametrize("field", ["request_id", "context_id"])
def test_projection_refuses_reply_not_bound_to_the_outgoing_request(field: str) -> None:
    """A different task with the same `pong` must not become synthetic evidence."""
    raw = _reply()
    if field == "request_id":
        raw["id"] = "unrelated-request"
    else:
        raw["result"]["task"]["contextId"] = "unrelated-context"
    with pytest.raises(ValueError, match="mismatched final response"):
        _project(raw)


@pytest.mark.parametrize(
    "state", ["TASK_STATE_WORKING", "TASK_STATE_FAILED", "TASK_STATE_CANCELED"]
)
def test_status_refusal_is_independent_of_valid_pong(state: str) -> None:
    raw = _reply()
    raw["result"]["task"]["status"]["state"] = state
    with pytest.raises(ValueError, match="nonterminal task"):
        _project(raw)


@pytest.mark.parametrize(
    "extra",
    [{"data": SECRET}, {"file": SECRET}, {"text": "pong", "metadata": {"thought": SECRET}}],
)
def test_extra_part_fields_are_rejected_without_changing_valid_text(extra: dict[str, Any]) -> None:
    raw = _reply()
    raw["result"]["task"]["artifacts"][0]["parts"] = [{"text": "pong"}, extra]
    with pytest.raises(ValueError, match="unexpected part content"):
        _project(raw)


def test_remote_error_is_rejected_even_with_otherwise_valid_reply() -> None:
    raw = _reply()
    raw["error"] = {"code": -32603, "message": SECRET}
    with pytest.raises(ValueError, match="remote error envelope"):
        _project(raw)


def test_projection_refuses_auxiliary_tool_artifacts() -> None:
    """A tool-trace artifact must not be laundered into a pure successful fixture."""
    raw = _reply()
    raw["result"]["task"]["artifacts"].append({"name": "tool_trace", "parts": [{"text": SECRET}]})
    with pytest.raises(ValueError, match="unexpected artifact"):
        _project(raw)


def test_projection_refuses_unexpected_report() -> None:
    with pytest.raises(ValueError, match="synthetic report"):
        _project(_reply(), validated_report=SECRET)


def _failed() -> dict[str, Any]:
    """The measured refusal: a JSON-RPC success carrying a terminal failed task (#807)."""
    return {
        "jsonrpc": "2.0",
        "id": "request-secret",
        "result": {
            "task": {
                "id": "task-secret",
                "contextId": "context-secret",
                "status": {
                    "state": "TASK_STATE_FAILED",
                    "message": {
                        "messageId": "message-secret",
                        "contextId": "context-secret",
                        "taskId": "task-secret",
                        "role": "ROLE_AGENT",
                        "parts": [{"text": "empty query"}],
                    },
                },
            }
        },
    }


def _check_failed(raw: object) -> None:
    check_failed_reply(
        raw, expected_request_id="request-secret", expected_context_id="context-secret"
    )


def test_failed_reply_check_admits_the_measured_refusal() -> None:
    """The real shape is admitted, and the parser still refuses it as a permanent failure."""
    reply = _failed()
    _check_failed(reply)
    with pytest.raises(PermanentInferenceError, match="not completed"):
        parse_final_response(reply, "request-secret", "context-secret")


@pytest.mark.parametrize(
    ("mutation", "expected"),
    [
        ("history", "unexpected task fields"),
        ("artifacts", "unexpected task fields"),
        ("working", "unexpected task state"),
        ("error", "remote error envelope"),
        ("context", "mismatched context"),
        ("role", "unexpected status author"),
        ("task_id", "status message is not for this task"),
        ("file_part", "unsupported status part"),
        ("empty_text", "not printable ASCII"),
        ("long_text", "too long"),
    ],
)
def test_failed_reply_check_refuses_anything_but_the_measured_shape(
    mutation: str, expected: str
) -> None:
    """A failed-reply fixture must not be able to hide an artifact, history or user text."""
    reply = _failed()
    task = reply["result"]["task"]
    message = task["status"]["message"]
    if mutation == "history":
        task["history"] = [{"parts": [{"text": SECRET}]}]
    elif mutation == "artifacts":
        task["artifacts"] = [{"name": "response", "parts": [{"text": SECRET}]}]
    elif mutation == "working":
        task["status"]["state"] = "TASK_STATE_WORKING"
    elif mutation == "error":
        reply["error"] = {"code": -32603, "message": SECRET}
    elif mutation == "context":
        task["contextId"] = "unrelated-context"
    elif mutation == "role":
        message["role"] = "ROLE_USER"
    elif mutation == "task_id":
        message["taskId"] = "unrelated-task"
    elif mutation == "file_part":
        message["parts"] = [{"text": "empty query", "file": SECRET}]
    elif mutation == "empty_text":
        message["parts"] = [{"text": ""}]
    else:
        message["parts"] = [{"text": "x" * (MAX_FAILED_STATUS_TEXT + 1)}]
    with pytest.raises(ValueError, match=expected):
        _check_failed(reply)


def test_the_recorded_failed_reply_is_admitted_as_recorded() -> None:
    """The committed fixture is the gateway's own refusal, recorded on 2026-10-26."""
    fixtures = Path(__file__).resolve().parents[2] / "live" / "fixtures" / "jiuwenswarm"
    reply = json.loads((fixtures / "jiuwenswarm-failed-reply.json").read_text(encoding="utf-8"))
    check_failed_reply(
        reply,
        expected_request_id=reply["id"],
        expected_context_id=reply["result"]["task"]["contextId"],
    )
    task = reply["result"]["task"]
    assert task["status"]["state"] == "TASK_STATE_FAILED"
    assert task["status"]["message"]["parts"] == [{"text": "empty query"}]
    assert "artifacts" not in task
    assert "history" not in task


def test_card_projection_excludes_untrusted_descriptions() -> None:
    raw = {
        "name": "JiuwenSwarm Gateway A2A Server",
        "description": SECRET,
        "supportedInterfaces": [
            {
                "url": "http://127.0.0.1:19100/a2a",
                "protocolVersion": "1.0.0",
                "protocolBinding": "JSONRPC",
                "secret": SECRET,
            }
        ],
        "skills": [{"examples": [SECRET]}],
    }
    card = project_card(raw, endpoint_url="http://127.0.0.1:19100/a2a")
    assert SECRET not in json.dumps(card)
    safe_card = cast(dict[str, Any], card)
    assert safe_card["supportedInterfaces"][0]["protocolVersion"] == "1.0.0"
    with pytest.raises(ValueError, match="unexpected endpoint"):
        project_card(raw, endpoint_url="https://unrelated.example/a2a")
    rogue = deepcopy(raw)
    cast(list[dict[str, Any]], rogue["supportedInterfaces"]).append(
        {
            "url": "https://unrelated.example/a2a",
            "protocolVersion": "1.0.0",
            "protocolBinding": "JSONRPC",
        }
    )
    with pytest.raises(ValueError, match="unexpected endpoint"):
        project_card(rogue, endpoint_url="http://127.0.0.1:19100/a2a")


def test_existing_real_wire_fixtures_are_projectable_without_copying_history() -> None:
    """The synthetic projection must admit the previously captured v0.2.7 wire shape."""
    fixtures = Path(__file__).resolve().parents[2] / "live" / "fixtures" / "jiuwenswarm"
    card = json.loads((fixtures / "jiuwenswarm-agent-card.json").read_text(encoding="utf-8"))
    reply = json.loads((fixtures / "jiuwenswarm-dispatch-reply.json").read_text(encoding="utf-8"))
    projected_card = project_card(card, endpoint_url="http://127.0.0.1:19100/a2a")
    projected_reply = project_completed_reply(
        reply,
        validated_report="pong",
        expected_request_id=reply["id"],
        expected_context_id=reply["result"]["task"]["contextId"],
    )
    assert projected_card["version"] == "synthetic"
    assert "history" not in json.dumps(projected_reply)
    assert "external_session_id" not in json.dumps(projected_reply)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("url", "https://unrelated.example/a2a"),
        (
            "supported_interfaces",
            [{"url": "https://unrelated.example/a2a", "protocolVersion": "1.0.0"}],
        ),
        ("protocolVersion", "9.9.9"),
        ("protocol_version", "9.9.9"),
    ],
)
def test_card_projection_rejects_hidden_conflicting_url_or_version(
    field: str, value: object
) -> None:
    """Do not drop fields that production Agent Card admission also checks."""
    raw: dict[str, object] = {
        "name": "JiuwenSwarm Gateway A2A Server",
        "supportedInterfaces": [
            {
                "url": "http://127.0.0.1:19100/a2a",
                "protocolVersion": "1.0.0",
                "protocolBinding": "JSONRPC",
            }
        ],
    }
    raw[field] = value
    with pytest.raises(ValueError, match="unexpected alternate URL or protocol"):
        project_card(raw, endpoint_url="http://127.0.0.1:19100/a2a")


def _working_task(*, context: str = "context-secret", task: str = "task-secret") -> dict[str, Any]:
    """The measured v0.2.7 listing shape for a task the gateway is still working on."""
    return {
        "id": task,
        "contextId": context,
        "status": {
            "state": "TASK_STATE_WORKING",
            "message": {
                "messageId": "message-secret",
                "contextId": context,
                "taskId": task,
                "role": "ROLE_AGENT",
                "parts": [{"text": f"Processing... {SECRET}", "filename": "", "mediaType": ""}],
                "extensions": [],
                "referenceTaskIds": [],
            },
        },
        "artifacts": [],
        "history": [],
    }


def _listing(
    *, context: str = "context-secret", tasks: list[object] | None = None
) -> dict[str, Any]:
    listed = [_working_task(context=context)] if tasks is None else tasks
    return {
        "jsonrpc": "2.0",
        "id": "request-secret",
        "result": {
            "tasks": listed,
            "pageSize": 1,
            "totalSize": len(listed),
            "nextPageToken": "",
        },
    }


def _cancel_reply(*, context: str = "context-secret") -> dict[str, Any]:
    """A ``CancelTask`` reply: the same task, plus the submitted prompt echoed in history."""
    return {
        "jsonrpc": "2.0",
        "id": "request-secret",
        "result": {
            **_working_task(context=context),
            "history": [
                {
                    "messageId": "message-secret",
                    "contextId": context,
                    "taskId": "task-secret",
                    "role": "ROLE_USER",
                    "parts": [{"text": SECRET}],
                }
            ],
        },
    }


def test_task_listing_projection_keeps_only_the_state_and_parses_back() -> None:
    listing = project_task_listing(
        _listing(),
        expected_request_id="request-secret",
        expected_context_id="context-secret",
        expected_page_size=1,
    )
    serialized = json.dumps(listing)
    for forbidden in (SECRET, "request-secret", "task-secret", "context-secret", "Processing"):
        assert forbidden not in serialized
    tasks = tasks_in(listing, TASK_FIXTURE_REQUEST_ID, TASK_FIXTURE_CONTEXT_ID)
    assert [(task.task_id, task.state) for task in tasks] == [
        (f"{TASK_FIXTURE_TASK_ID}-1", "TASK_STATE_WORKING")
    ]


def test_task_reply_projection_drops_the_echoed_prompt_and_parses_back() -> None:
    projected = project_task_reply(
        _cancel_reply(), expected_request_id="request-secret", expected_context_id="context-secret"
    )
    serialized = json.dumps(projected)
    assert SECRET not in serialized
    assert "history" not in serialized
    task = task_in(
        projected,
        TASK_FIXTURE_REQUEST_ID,
        TASK_FIXTURE_CONTEXT_ID,
        expected_task_id=TASK_FIXTURE_TASK_ID,
    )
    assert task == TaskSummary(TASK_FIXTURE_TASK_ID, "TASK_STATE_WORKING")


def test_an_empty_page_is_admitted_only_with_a_zero_total() -> None:
    empty = project_task_listing(
        _listing(tasks=[]),
        expected_request_id="request-secret",
        expected_context_id="context-secret",
        expected_page_size=1,
    )
    assert cast(dict[str, Any], empty)["result"]["tasks"] == []
    assert tasks_in(empty, TASK_FIXTURE_REQUEST_ID, TASK_FIXTURE_CONTEXT_ID) == ()
    partial = _listing(tasks=[])
    cast(dict[str, Any], partial["result"])["totalSize"] = 4
    with pytest.raises(ValueError, match="empty page cannot be a partial one"):
        project_task_listing(
            partial,
            expected_request_id="request-secret",
            expected_context_id="context-secret",
            expected_page_size=1,
        )


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda raw: raw["result"].update(tasks="not-a-list"), "unexpected tasks"),
        (lambda raw: raw["result"].update(pageSize=2), "unexpected page size"),
        (lambda raw: raw["result"].update(totalSize=0), "unexpected total size"),
        (lambda raw: raw["result"].update(nextPageToken=None), "unexpected page token"),
        (
            lambda raw: raw["result"].update(nextPageToken="cursor-secret"),
            "a page cursor is not copied",
        ),
        (
            lambda raw: raw["result"]["tasks"][0]["status"].update(state=["TASK_STATE_WORKING"]),
            "unknown task state",
        ),
        (
            lambda raw: raw["result"]["tasks"][0]["history"].append(
                {
                    "messageId": "m",
                    "contextId": "context-secret",
                    "taskId": "task-secret",
                    "role": ["ROLE_AGENT"],
                    "parts": [{"text": "ok"}],
                }
            ),
            "unexpected history author",
        ),
        (lambda raw: raw["result"].update(extra=1), "unexpected result"),
        (lambda raw: raw.update(error={"code": -32009}), "remote error envelope"),
        (lambda raw: raw.update(id="someone-else"), "mismatched JSON-RPC identity"),
        (lambda raw: raw["result"]["tasks"][0].update(state="TASK_STATE_WORKING"), "task fields"),
        (lambda raw: raw["result"]["tasks"][0].update(extra=1), "unexpected task fields"),
        (
            lambda raw: raw["result"]["tasks"][0].update(contextId="other-context"),
            "mismatched context",
        ),
        (
            lambda raw: raw["result"]["tasks"][0]["status"].update(state="TASK_STATE_UNKNOWN"),
            "unknown task state",
        ),
        (lambda raw: raw["result"]["tasks"][0]["status"].update(extra=1), "unexpected status"),
        (
            lambda raw: raw["result"]["tasks"][0]["status"]["message"].update(role="ROLE_USER"),
            "unexpected status author",
        ),
        (
            lambda raw: raw["result"]["tasks"][0]["status"]["message"].update(taskId="other"),
            "not for this task",
        ),
        (
            lambda raw: raw["result"]["tasks"][0]["status"]["message"].update(parts=[{"part": 1}]),
            "unsupported status message part",
        ),
        (
            lambda raw: raw["result"]["tasks"][0]["status"]["message"].update(
                parts=[{"text": "x" * (MAX_FAILED_STATUS_TEXT + 1)}]
            ),
            "text is too long",
        ),
        (
            lambda raw: raw["result"]["tasks"][0].update(artifacts=[{"name": "response"}]),
            "not a state to keep",
        ),
        (
            lambda raw: raw["result"]["tasks"][0]["history"].append({"parts": [{"text": SECRET}]}),
            "unexpected history fields",
        ),
        (
            lambda raw: raw["result"]["tasks"][0]["history"].append(
                {
                    "messageId": "m",
                    "contextId": "context-secret",
                    "taskId": "task-secret",
                    "role": "ROLE_AGENT",
                    "parts": [{"text": "ok"}],
                    "extra": 1,
                }
            ),
            "unexpected history fields",
        ),
    ],
)
def test_task_listing_projection_refuses_what_it_was_not_measured_to_accept(
    mutate: Callable[[dict[str, Any]], object], reason: str
) -> None:
    raw = _listing()
    mutate(raw)
    with pytest.raises(ValueError, match=reason):
        project_task_listing(
            raw,
            expected_request_id="request-secret",
            expected_context_id="context-secret",
            expected_page_size=1,
        )


@pytest.mark.parametrize(
    ("name", "state"),
    [
        ("jiuwenswarm-task-listing-working.json", "TASK_STATE_WORKING"),
        ("jiuwenswarm-task-cancel-reply.json", "TASK_STATE_WORKING"),
    ],
)
def test_the_committed_task_fixtures_are_sanitized_and_still_parse(name: str, state: str) -> None:
    """What is committed is the projection's output, so the offline reader still accepts it."""
    fixture = Path(__file__).resolve().parents[2] / "live" / "fixtures" / "jiuwenswarm" / name
    raw = json.loads(fixture.read_text(encoding="utf-8"))
    serialized = fixture.read_text(encoding="utf-8")
    assert "live-" not in serialized
    assert "Processing" not in serialized
    if "tasks" in raw["result"]:
        tasks = tasks_in(raw, TASK_FIXTURE_REQUEST_ID, TASK_FIXTURE_CONTEXT_ID)
        assert [task.state for task in tasks] == [state]
    else:
        asked = task_in(
            raw,
            TASK_FIXTURE_REQUEST_ID,
            TASK_FIXTURE_CONTEXT_ID,
            expected_task_id=TASK_FIXTURE_TASK_ID,
        )
        assert asked.state == state


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (lambda raw: raw.update(result=[]), "unexpected result"),
        (lambda raw: raw.update(error={"code": -32001}), "remote error envelope"),
        (lambda raw: raw.update(id="someone-else"), "mismatched JSON-RPC identity"),
        (lambda raw: raw["result"].pop("contextId"), "unexpected task fields"),
        (lambda raw: raw["result"].update(contextId="other"), "mismatched context"),
        (
            lambda raw: raw["result"].update(history=[{"parts": [{"text": "x"}]}]),
            "unexpected history fields",
        ),
        (
            lambda raw: raw["result"]["status"].update(message={"role": "ROLE_AGENT", "secret": 1}),
            "unexpected status message fields",
        ),
    ],
)
def test_task_reply_projection_refuses_what_it_was_not_measured_to_accept(
    mutate: Callable[[dict[str, Any]], object], reason: str
) -> None:
    raw = _cancel_reply()
    mutate(raw)
    with pytest.raises(ValueError, match=reason):
        project_task_reply(
            raw, expected_request_id="request-secret", expected_context_id="context-secret"
        )
