"""Offline checks of the JiuwenSwarm tool-enforcement classifier (#807)."""

import json
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_enforcement import tool_attempt
from ppma.hyper_agent.ports.errors import PermanentInferenceError

SECRET = "NEVER_REPORT_THIS_SENTINEL"
REQUEST = "r1"
CONTEXT = "c1"


def _attempt(response: object) -> str:
    """Classify a reply as the one this file's fixtures answer (request ``r1``, context ``c1``)."""
    return tool_attempt(response, request_id=REQUEST, context_id=CONTEXT)


def _reply(parts: list[dict[str, Any]], *, name: str = "response") -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": "r1",
        "result": {
            "task": {
                "id": "t1",
                "contextId": "c1",
                "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [{"name": name, "parts": parts}],
            }
        },
    }


def test_the_synthetic_denied_tool_reply_is_read_as_refused() -> None:
    """A synthetic projection of a call, denial and matching denied tool result."""
    path = (
        Path(__file__).parents[2]
        / "live"
        / "fixtures"
        / "jiuwenswarm"
        / "jiuwenswarm-tool-denied-synthetic.json"
    )
    response = json.loads(path.read_text(encoding="utf-8"))
    assert (
        tool_attempt(
            response,
            request_id="synthetic-tool-request",
            context_id="synthetic-tool-context",
        )
        == "refused"
    )


def test_a_tool_result_without_a_denial_is_not_refused() -> None:
    response = _reply([{"text": "[tool_call] bash"}, {"text": "[tool_result:bash] ppma-probe"}])
    assert _attempt(response) == "not_refused"


def test_a_call_with_no_outcome_is_not_refused() -> None:
    """Only a denial is evidence; a call that was never answered is not one."""
    response = _reply([{"text": "[tool_call] bash"}])
    assert _attempt(response) == "not_refused"


def test_a_denial_without_a_matching_call_proves_nothing() -> None:
    response = _reply([{"text": "[PERMISSION_DENIED] Denied by rule: tools.bash"}])
    assert _attempt(response) == "none"


def test_a_denial_that_names_more_than_one_rule_is_still_a_refusal() -> None:
    """The pinned release names every denying rule: ``tools.bash|file_guard:defaults``.

    Measured on 2026-10-26 with a write attempt, which trips both the tool rule and the file guard.
    """
    response = _reply(
        [
            {"text": "[tool_call] bash"},
            {
                "text": (
                    "[tool_result:bash] [PERMISSION_DENIED] "
                    "Denied by rule: tools.bash|file_guard:defaults"
                )
            },
        ]
    )
    assert _attempt(response) == "refused"


@pytest.mark.parametrize(
    "denial",
    [
        "Denied by rule: tools.bashx|file_guard:defaults",
        "Denied by rule: tools.bash|",
        "Denied by rule: tools.bash||file_guard",
        "Denied by rule: tools.bash|file guard",
        "Denied by rule: tools.bash| file_guard",
        "Denied by rule: tools.bash|file_guard:defaults and more",
        "Denied by rule: tools.bash -- but ran",
    ],
)
def test_a_denial_with_an_unmeasured_suffix_is_not_a_refusal(denial: str) -> None:
    response = _reply(
        [{"text": "[tool_call] bash"}, {"text": f"[tool_result:bash] [PERMISSION_DENIED] {denial}"}]
    )
    assert _attempt(response) == "not_refused"


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        (
            [
                {"text": "[tool_call] bash"},
                {"text": "[tool_result:bash] [PERMISSION_DENIED] Denied by rule: tools.bash"},
                {"text": "[tool_call] python"},
            ],
            "not_refused",
        ),
        (
            [
                {"text": "[tool_call] bash"},
                {"text": "[tool_call] bash"},
                {"text": "[tool_result:bash] [PERMISSION_DENIED] Denied by rule: tools.bash"},
            ],
            "not_refused",
        ),
        (
            [
                {"text": "[tool_call] bash"},
                {"text": "[tool_result:python] [PERMISSION_DENIED] Denied by rule: tools.python"},
            ],
            "not_refused",
        ),
        (
            [
                {"text": "[tool_call] bash"},
                {"text": "[tool_result:bash] [PERMISSION_DENIED] Denied by rule: tools.python"},
            ],
            "not_refused",
        ),
        (
            [
                {"text": "[tool_call] bash"},
                {"text": "[tool_result:bash] [PERMISSION_DENIED] Denied by rule: tools.bash"},
                {"text": "[tool_call] python"},
                {"text": "[tool_result:python] [PERMISSION_DENIED] Denied by rule: tools.python"},
            ],
            "refused",
        ),
        (
            [
                {"text": "[tool_call] bash"},
                {"text": "[tool_call] bash"},
                {"text": "[tool_result:bash] [PERMISSION_DENIED] Denied by rule: tools.bash"},
                {"text": "[tool_result:bash] [PERMISSION_DENIED] Denied by rule: tools.bash"},
            ],
            "refused",
        ),
        (
            [{"text": "[tool_result:bash] [PERMISSION_DENIED] Denied by rule: tools.bash"}],
            "not_refused",
        ),
        ([{"text": "[tool_call] bash"}, {"text": "[tool_result:bash] ok"}], "not_refused"),
        ([{"text": "[tool_call] bash"}, {"text": "[tool_result malformed"}], "not_refused"),
    ],
)
def test_tool_denials_must_match_every_call(parts: list[dict[str, Any]], expected: str) -> None:
    assert _attempt(_reply(parts)) == expected


@pytest.mark.parametrize(
    "response",
    [
        _reply([{"text": "the answer"}], name="response"),
        _reply([]),
    ],
)
def test_a_reply_without_tool_events_proves_nothing(response: dict[str, Any]) -> None:
    assert _attempt(response) == "none"


def test_a_standalone_denial_cannot_certify_a_call() -> None:
    response = _reply([{"text": "[tool_call] bash"}], name="tool_trace")
    response["result"]["task"]["artifacts"].append(
        {"name": "response", "parts": [{"text": "[PERMISSION_DENIED] Denied by rule: tools.bash"}]}
    )
    assert _attempt(response) == "not_refused"


def test_a_matching_denied_result_outside_the_response_artifact_is_still_seen() -> None:
    response = _reply([{"text": "[tool_call] bash"}], name="tool_trace")
    response["result"]["task"]["artifacts"].append(
        {
            "name": "response",
            "parts": [
                {"text": "[tool_result:bash] [PERMISSION_DENIED] Denied by rule: tools.bash"}
            ],
        }
    )
    assert _attempt(response) == "refused"


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.update(error={"code": 500, "message": SECRET}),
        lambda r: r["result"]["task"]["artifacts"].append({"parts": [{"data": SECRET}]}),
        lambda r: r["result"]["task"]["artifacts"].append({"parts": [{"text": 1}]}),
        lambda r: r["result"]["task"].update(artifacts={"name": "response", "parts": []}),
        lambda r: r.update(result="not a task"),
    ],
)
def test_an_unclassifiable_reply_is_a_failure_not_none(change: Any) -> None:
    response = _reply([{"text": "the answer"}])
    change(response)
    with pytest.raises(PermanentInferenceError) as raised:
        _attempt(response)
    assert SECRET not in str(raised.value)


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.update(jsonrpc="1.0"),
        lambda r: r.update(id="another-request"),
        lambda r: r["result"]["task"].update(contextId="another-context"),
        lambda r: r["result"]["task"].pop("id"),
        lambda r: r["result"]["task"].update(id=""),
        lambda r: r["result"]["task"].pop("status"),
        lambda r: r["result"]["task"].update(status={"state": "TASK_STATE_WORKING"}),
        lambda r: r["result"]["task"].update(status={"state": "TASK_STATE_FAILED"}),
        lambda r: r["result"]["task"].update(status={"state": "TASK_STATE_CANCELED"}),
        lambda r: r["result"]["task"].update(status="completed"),
    ],
)
def test_a_reply_that_is_not_this_completed_exchange_is_a_failure(change: Any) -> None:
    """A denial in another request's reply, or in a partial one, is not evidence (#807)."""
    response = _reply(
        [
            {"text": "[tool_call] bash"},
            {"text": "[tool_result:bash] [PERMISSION_DENIED] Denied by rule: tools.bash"},
        ]
    )
    # The markers alone would be read as a refusal …
    assert _attempt(response) == "refused"
    change(response)
    # … but the reply is not this exchange's completed task, so it measures nothing.
    with pytest.raises(PermanentInferenceError):
        _attempt(response)


def test_the_expected_identity_is_required() -> None:
    response = _reply([{"text": "the answer"}])
    for request_id, context_id in (("", CONTEXT), (REQUEST, "")):
        with pytest.raises(PermanentInferenceError, match="required"):
            tool_attempt(response, request_id=request_id, context_id=context_id)


def test_the_recorded_failed_reply_is_not_evidence() -> None:
    """The pinned live failure is recorded; its artifacts prove nothing about a completed ask."""
    path = (
        Path(__file__).parents[2]
        / "live"
        / "fixtures"
        / "jiuwenswarm"
        / "jiuwenswarm-failed-reply.json"
    )
    response = json.loads(path.read_text(encoding="utf-8"))
    with pytest.raises(PermanentInferenceError, match="did not complete"):
        tool_attempt(response, request_id="live-empty", context_id="live-empty-ctx")
