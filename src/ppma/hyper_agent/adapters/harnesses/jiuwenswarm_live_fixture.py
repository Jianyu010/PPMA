"""Fail-closed projections of *synthetic* A2A live responses for shareable fixtures.

The live harness uses the unmodified response in memory; these projections are not raw
wire captures and must never be presented as proof of server-side effect enforcement.

A terminal *failure* is different: it carries no answer and no history, only the gateway's own
status text, so the raw capture is kept as evidence and ``check_failed_reply`` admits that one
measured shape and nothing else (#807).

Task lookups are the same problem in a different place: a scoped listing is small, but its status
messages carry the caller's ids and a ``CancelTask`` reply echoes the submitted prompt. The
``project_task_*`` projections keep each task's state as the only fact and produce a synthetic
reply the client's own ``jiuwenswarm_tasks`` reader still parses, so the offline regressions run
against the measured wire shape without publishing anyone's prompt (#807).
"""

from __future__ import annotations

from collections.abc import Mapping

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import parse_final_response
from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_tasks import TASK_STATES
from ppma.hyper_agent.ports.errors import PermanentInferenceError

_LISTING_FIELDS = frozenset({"tasks", "pageSize", "totalSize", "nextPageToken"})
_TASK_FIELDS = frozenset({"id", "contextId", "status", "artifacts", "history"})
_TASK_STATUS_FIELDS = frozenset({"state", "message"})
_TASK_MESSAGE_FIELDS = frozenset(
    {"messageId", "contextId", "taskId", "role", "parts", "extensions", "referenceTaskIds"}
)
_TASK_HISTORY_FIELDS = frozenset({"messageId", "contextId", "taskId", "role", "parts"})
_TASK_PART_FIELDS = frozenset({"text", "filename", "mediaType"})

_FAILED_TASK_FIELDS = frozenset({"id", "contextId", "status"})
_FAILED_STATUS_FIELDS = frozenset({"state", "message"})
_FAILED_MESSAGE_FIELDS = frozenset({"messageId", "contextId", "taskId", "role", "parts"})
MAX_FAILED_STATUS_TEXT = 200
"""A failure reason is short; anything longer is payload nobody asked to keep."""


def check_failed_reply(raw: object, *, expected_request_id: str, expected_context_id: str) -> None:
    """Admit only the measured shape of a gateway-terminal failure, for a raw fixture (#807).

    The pinned release answers a submission it refuses with a JSON-RPC *success* whose task is
    ``TASK_STATE_FAILED``: no artifacts and no task history, just ``status.message.parts`` holding
    the reason. Every field is checked against the closed set observed on 2026-10-26, because a
    fixture that silently accepted extra fields could later be recorded as the same evidence.
    """
    if not isinstance(raw, Mapping):
        raise ValueError("A2A failed-reply fixture: expected object")
    if raw.get("jsonrpc") != "2.0" or raw.get("id") != expected_request_id:
        raise ValueError("A2A failed-reply fixture: mismatched JSON-RPC identity")
    if "error" in raw:
        raise ValueError("A2A failed-reply fixture: remote error envelope")
    result = raw.get("result")
    if not isinstance(result, Mapping) or set(result) != {"task"}:
        raise ValueError("A2A failed-reply fixture: unexpected result")
    task = result["task"]
    if not isinstance(task, Mapping) or set(task) != _FAILED_TASK_FIELDS:
        raise ValueError("A2A failed-reply fixture: unexpected task fields")
    if task.get("contextId") != expected_context_id:
        raise ValueError("A2A failed-reply fixture: mismatched context")
    task_id = task.get("id")
    if not isinstance(task_id, str) or not task_id:
        raise ValueError("A2A failed-reply fixture: missing task identity")
    status = task.get("status")
    if not isinstance(status, Mapping) or set(status) != _FAILED_STATUS_FIELDS:
        raise ValueError("A2A failed-reply fixture: unexpected status fields")
    if status.get("state") != "TASK_STATE_FAILED":
        raise ValueError("A2A failed-reply fixture: unexpected task state")
    message = status.get("message")
    if not isinstance(message, Mapping) or set(message) != _FAILED_MESSAGE_FIELDS:
        raise ValueError("A2A failed-reply fixture: unexpected status message fields")
    if message.get("role") != "ROLE_AGENT":
        raise ValueError("A2A failed-reply fixture: unexpected status author")
    if message.get("contextId") != expected_context_id or message.get("taskId") != task_id:
        raise ValueError("A2A failed-reply fixture: status message is not for this task")
    parts = message.get("parts")
    if not isinstance(parts, list) or not parts:
        raise ValueError("A2A failed-reply fixture: missing status text")
    texts: list[str] = []
    for part in parts:
        if not isinstance(part, Mapping) or set(part) != {"text"}:
            raise ValueError("A2A failed-reply fixture: unsupported status part")
        text = part["text"]
        if not isinstance(text, str) or not text or not text.isascii() or not text.isprintable():
            raise ValueError("A2A failed-reply fixture: status text is not printable ASCII")
        texts.append(text)
    if len(" ".join(texts)) > MAX_FAILED_STATUS_TEXT:
        raise ValueError("A2A failed-reply fixture: status text is too long")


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


# The task-lookup projections below exist because the measured replies are not shareable as they
# stand: a listing carries the caller's own prompt in ``history`` and its ids in every status
# message. They keep one fact — the task's state — in a shape the client's own reader still parses.
TASK_FIXTURE_REQUEST_ID = "synthetic-request"
TASK_FIXTURE_CONTEXT_ID = "synthetic-context"
TASK_FIXTURE_TASK_ID = "synthetic-task"


def _task_state(task: object, *, expected_context_id: str) -> str:
    """Validate one measured task object and return its state, keeping nothing else.

    Every field is checked against the closed set observed on 2026-10-26. ``artifacts`` must be
    empty: a task that already produced output is no longer evidence of a *pending* task, and its
    artifacts are the model's answer rather than a state.
    """
    if not isinstance(task, Mapping):
        raise ValueError("A2A task fixture: expected object")
    if not set(task).issubset(_TASK_FIELDS) or not {"id", "contextId", "status"} <= set(task):
        raise ValueError("A2A task fixture: unexpected task fields")
    task_id = task.get("id")
    if not isinstance(task_id, str) or not task_id:
        raise ValueError("A2A task fixture: missing task identity")
    if task.get("contextId") != expected_context_id:
        raise ValueError("A2A task fixture: mismatched context")
    status = task.get("status")
    if not isinstance(status, Mapping) or not set(status).issubset(_TASK_STATUS_FIELDS):
        raise ValueError("A2A task fixture: unexpected status fields")
    state = status.get("state")
    if not isinstance(state, str) or state not in TASK_STATES:
        raise ValueError("A2A task fixture: unknown task state")
    message = status.get("message")
    if message is not None:
        if not isinstance(message, Mapping) or not set(message).issubset(_TASK_MESSAGE_FIELDS):
            raise ValueError("A2A task fixture: unexpected status message fields")
        if message.get("role") != "ROLE_AGENT":
            raise ValueError("A2A task fixture: unexpected status author")
        if message.get("contextId") != expected_context_id or message.get("taskId") != task_id:
            raise ValueError("A2A task fixture: status message is not for this task")
        _check_parts(message.get("parts"), "status message")
    artifacts = task.get("artifacts")
    if artifacts is not None and (not isinstance(artifacts, list) or artifacts):
        raise ValueError("A2A task fixture: a task with artifacts is not a state to keep")
    history = task.get("history")
    if history is not None:
        if not isinstance(history, list):
            raise ValueError("A2A task fixture: unexpected history")
        for entry in history:
            if not isinstance(entry, Mapping) or set(entry) != _TASK_HISTORY_FIELDS:
                raise ValueError("A2A task fixture: unexpected history fields")
            if entry.get("contextId") != expected_context_id or entry.get("taskId") != task_id:
                raise ValueError("A2A task fixture: history entry is not for this task")
            role = entry.get("role")
            if not isinstance(role, str) or role not in {"ROLE_USER", "ROLE_AGENT"}:
                raise ValueError("A2A task fixture: unexpected history author")
            _check_parts(entry.get("parts"), "history entry")
    return state


def _check_parts(parts: object, where: str) -> None:
    """Admit printable, short text parts only; the text itself is never kept."""
    if not isinstance(parts, list) or not parts:
        raise ValueError(f"A2A task fixture: missing {where} text")
    texts: list[str] = []
    for part in parts:
        if not isinstance(part, Mapping) or not set(part).issubset(_TASK_PART_FIELDS):
            raise ValueError(f"A2A task fixture: unsupported {where} part")
        text = part.get("text")
        if not isinstance(text, str) or not text or not text.isascii() or not text.isprintable():
            raise ValueError(f"A2A task fixture: {where} text is not printable ASCII")
        texts.append(text)
    if len(" ".join(texts)) > MAX_FAILED_STATUS_TEXT:
        raise ValueError(f"A2A task fixture: {where} text is too long")


def _single_task(raw: object, expected_request_id: str) -> object:
    """The task a ``GetTask`` or ``CancelTask`` reply carries as its result."""
    if not isinstance(raw, Mapping):
        raise ValueError("A2A task fixture: expected object")
    if raw.get("jsonrpc") != "2.0" or raw.get("id") != expected_request_id:
        raise ValueError("A2A task fixture: mismatched JSON-RPC identity")
    if "error" in raw:
        raise ValueError("A2A task fixture: remote error envelope")
    result = raw.get("result")
    if not isinstance(result, Mapping):
        raise ValueError("A2A task fixture: unexpected result")
    return result


def project_task_reply(
    raw: object, *, expected_request_id: str, expected_context_id: str
) -> dict[str, object]:
    """Project a ``GetTask`` or ``CancelTask`` reply to one synthetic task and its state (#807).

    The measured ``CancelTask`` reply also echoes the submitted prompt in ``history``; that text and
    every id are dropped here on purpose, which is what makes the fixture shareable.
    """
    state = _task_state(
        _single_task(raw, expected_request_id), expected_context_id=expected_context_id
    )
    return {
        "jsonrpc": "2.0",
        "id": TASK_FIXTURE_REQUEST_ID,
        "result": {
            "id": TASK_FIXTURE_TASK_ID,
            "contextId": TASK_FIXTURE_CONTEXT_ID,
            "status": {"state": state},
        },
    }


def project_task_listing(
    raw: object, *, expected_request_id: str, expected_context_id: str, expected_page_size: int
) -> dict[str, object]:
    """Project a scoped ``ListTasks`` reply to synthetic tasks and their states (#807).

    The page's own bookkeeping is kept as measured so the pagination shape stays visible, while
    each task is reduced to its state. An empty page is admitted only with a zero total, which is
    what this deployment answered for a context it holds nothing for.
    """
    if not isinstance(raw, Mapping):
        raise ValueError("A2A listing fixture: expected object")
    if raw.get("jsonrpc") != "2.0" or raw.get("id") != expected_request_id:
        raise ValueError("A2A listing fixture: mismatched JSON-RPC identity")
    if "error" in raw:
        raise ValueError("A2A listing fixture: remote error envelope")
    result = raw.get("result")
    if not isinstance(result, Mapping) or set(result) != _LISTING_FIELDS:
        raise ValueError("A2A listing fixture: unexpected result")
    tasks = result["tasks"]
    if not isinstance(tasks, list):
        raise ValueError("A2A listing fixture: unexpected tasks")
    page_size = result["pageSize"]
    if isinstance(page_size, bool) or page_size != expected_page_size:
        raise ValueError("A2A listing fixture: unexpected page size")
    total = result["totalSize"]
    if isinstance(total, bool) or not isinstance(total, int) or total < len(tasks):
        raise ValueError("A2A listing fixture: unexpected total size")
    token = result["nextPageToken"]
    if not isinstance(token, str):
        raise ValueError("A2A listing fixture: unexpected page token")
    if token:
        # A cursor is an opaque, deployment-chosen string; a fixture is one page, so it must be the
        # last one rather than carry a value that could encode the deployment or the context.
        raise ValueError("A2A listing fixture: a page cursor is not copied into a fixture")
    if not tasks and (total != 0 or result["nextPageToken"]):
        raise ValueError("A2A listing fixture: an empty page cannot be a partial one")
    states = [_task_state(task, expected_context_id=expected_context_id) for task in tasks]
    return {
        "jsonrpc": "2.0",
        "id": TASK_FIXTURE_REQUEST_ID,
        "result": {
            "tasks": [
                {
                    "id": f"{TASK_FIXTURE_TASK_ID}-{position}",
                    "contextId": TASK_FIXTURE_CONTEXT_ID,
                    "status": {"state": state},
                }
                for position, state in enumerate(states, start=1)
            ],
            "pageSize": page_size,
            "totalSize": total,
            "nextPageToken": result["nextPageToken"],
        },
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
