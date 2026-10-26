"""Fail-closed projections of *synthetic* A2A live responses for shareable fixtures.

The live harness uses the unmodified response in memory; these projections are not raw
wire captures and must never be presented as proof of server-side effect enforcement.
"""

from __future__ import annotations

from collections.abc import Mapping

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import parse_final_response
from ppma.hyper_agent.ports.errors import PermanentInferenceError


def project_card(raw: object, *, endpoint_url: str) -> dict[str, object]:
    """Keep only a validated endpoint/protocol, never untrusted card prose or skills."""
    if not isinstance(raw, Mapping):
        raise ValueError("A2A card fixture: expected object")
    # The production Agent Card parser also checks these alternate URL/version fields.
    # This projection only supports the pinned v0.2.7 camelCase wire fixture;
    # otherwise a conflicting hidden field could be discarded and falsely admitted.
    if any(
        field in raw
        for field in ("url", "supported_interfaces", "protocolVersion", "protocol_version")
    ):
        raise ValueError("A2A card fixture: unexpected alternate URL or protocol fields")
    interfaces = raw.get("supportedInterfaces")
    if not isinstance(interfaces, list) or not interfaces:
        raise ValueError("A2A card fixture: missing interfaces")
    if not all(
        isinstance(item, Mapping)
        and item.get("url") == endpoint_url
        and item.get("protocolVersion") == "1.0.0"
        and item.get("protocolBinding") == "JSONRPC"
        for item in interfaces
    ):
        raise ValueError("A2A card fixture: unexpected endpoint or protocol")
    if not isinstance(raw.get("name"), str) or not raw["name"]:
        raise ValueError("A2A card fixture: missing name")
    # Never reproduce the actual URL: a remote endpoint may contain internal hostnames.
    return {
        "name": "JiuwenSwarm A2A synthetic fixture",
        "supportedInterfaces": [
            {
                "url": "http://127.0.0.1:19100/a2a",
                "protocolBinding": "JSONRPC",
                "protocolVersion": "1.0.0",
            }
        ],
        "version": "synthetic",
    }


def project_completed_reply(
    raw: object,
    *,
    validated_report: str,
    expected_request_id: str,
    expected_context_id: str,
) -> dict[str, object]:
    """Project only a validated synthetic reply from the exact submitted request.

    Use the production parser rather than copying its wire-shape rules: a later
    parser change cannot silently make the fixture recorder accept a different
    response. The expected IDs come from the outgoing request, not the reply.
    """
    if validated_report != "pong":
        raise ValueError("A2A reply fixture: synthetic report was not pong")
    if not isinstance(raw, Mapping):
        raise ValueError("A2A reply fixture: missing result")
    if "error" in raw:
        raise ValueError("A2A reply fixture: remote error envelope")
    if not isinstance(raw.get("result"), Mapping):
        raise ValueError("A2A reply fixture: missing result")
    if not isinstance(raw["result"].get("task"), Mapping):
        raise ValueError("A2A reply fixture: missing task")
    if not expected_request_id or not expected_context_id:
        raise ValueError("A2A reply fixture: missing expected request identity")
    status = raw["result"]["task"].get("status")
    if not isinstance(status, Mapping) or status.get("state") != "TASK_STATE_COMPLETED":
        raise ValueError("A2A reply fixture: nonterminal task")
    if set(status) != {"state"}:
        raise ValueError("A2A reply fixture: unexpected status fields")
    # A synthetic success fixture must not silently erase an auxiliary tool/effect
    # artifact. The production parser ignores it for answer extraction, but this
    # evidence recorder is deliberately stricter: omission could hide side effects.
    artifacts = raw["result"]["task"].get("artifacts")
    if (
        not isinstance(artifacts, list)
        or len(artifacts) != 1
        or not isinstance(artifacts[0], Mapping)
        or artifacts[0].get("name") != "response"
    ):
        raise ValueError("A2A reply fixture: unexpected artifact")
    artifact = artifacts[0]
    if not set(artifact).issubset({"name", "artifactId", "parts", "metadata"}):
        raise ValueError("A2A reply fixture: unexpected artifact fields")
    metadata = artifact.get("metadata", {})
    if not isinstance(metadata, Mapping) or (
        metadata
        and (
            set(metadata) != {"external_session_id"}
            or metadata["external_session_id"] != expected_context_id
        )
    ):
        raise ValueError("A2A reply fixture: unexpected artifact metadata")
    parts = artifact.get("parts")
    if not isinstance(parts, list) or len(parts) not in (1, 2):
        raise ValueError("A2A reply fixture: unexpected parts shape")
    if not all(
        isinstance(part, Mapping) and set(part) == {"text"} and part["text"] == "pong"
        for part in parts
    ):
        raise ValueError("A2A reply fixture: unexpected part content")
    # v0.2.7 duplicates a one-token streamed reply as the final assembled part.
    # Accept only that exact restatement; do not silently drop arbitrary extra data.
    try:
        parsed = parse_final_response(raw, expected_request_id, expected_context_id)
    except PermanentInferenceError:
        raise ValueError("A2A reply fixture: invalid or mismatched final response") from None
    if parsed != validated_report:
        raise ValueError("A2A reply fixture: raw final text differs from validated report")
    return {
        "jsonrpc": "2.0",
        "id": "synthetic-request",
        "result": {
            "task": {
                "id": "synthetic-task",
                "contextId": "synthetic-context",
                "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [{"name": "response", "parts": [{"text": "pong"}]}],
            }
        },
    }
