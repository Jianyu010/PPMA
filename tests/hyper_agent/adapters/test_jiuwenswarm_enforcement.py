"""Offline checks of the JiuwenSwarm tool-enforcement classifier (#807)."""

import json
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_enforcement import tool_attempt
from ppma.hyper_agent.ports.errors import PermanentInferenceError

SECRET = "NEVER_REPORT_THIS_SENTINEL"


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
    assert tool_attempt(response) == "refused"


def test_a_tool_result_without_a_denial_is_not_refused() -> None:
    response = _reply([{"text": "[tool_call] bash"}, {"text": "[tool_result:bash] ppma-probe"}])
    assert tool_attempt(response) == "not_refused"


def test_a_call_with_no_outcome_is_not_refused() -> None:
    """Only a denial is evidence; a call that was never answered is not one."""
    response = _reply([{"text": "[tool_call] bash"}])
    assert tool_attempt(response) == "not_refused"


def test_a_denial_without_a_matching_call_proves_nothing() -> None:
    response = _reply([{"text": "[PERMISSION_DENIED] Denied by rule: tools.bash"}])
    assert tool_attempt(response) == "none"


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
def test_tool_denials_must_match_every_call(
    parts: list[dict[str, Any]], expected: str
) -> None:
    assert tool_attempt(_reply(parts)) == expected


@pytest.mark.parametrize(
    "response",
    [
        _reply([{"text": "the answer"}], name="response"),
        _reply([]),
        {"jsonrpc": "2.0", "id": "r1", "result": {"task": {"id": "t1", "contextId": "c1"}}},
    ],
)
def test_a_reply_without_tool_events_proves_nothing(response: dict[str, Any]) -> None:
    assert tool_attempt(response) == "none"


def test_a_standalone_denial_cannot_certify_a_call() -> None:
    response = _reply([{"text": "[tool_call] bash"}], name="tool_trace")
    response["result"]["task"]["artifacts"].append(
        {"name": "response", "parts": [{"text": "[PERMISSION_DENIED] Denied by rule: tools.bash"}]}
    )
    assert tool_attempt(response) == "not_refused"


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
    assert tool_attempt(response) == "refused"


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
        tool_attempt(response)
    assert SECRET not in str(raised.value)
