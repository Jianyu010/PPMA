"""Zero-network negative checks for shareable JiuwenSwarm live fixtures (#807)."""

from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from typing import Any, cast

import pytest

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_live_fixture import (
    project_card,
    project_completed_reply,
)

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
