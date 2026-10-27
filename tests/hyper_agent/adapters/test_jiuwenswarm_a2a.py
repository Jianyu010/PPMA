"""Offline JiuwenSwarm A2A Harness contract/negative regressions (#807).

The adapter has no real HTTP backend or production bootstrap path. These tests
exercise JSON-RPC protocol parsing and preflight with a fake async transport only.
"""

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from itertools import count
from pathlib import Path
from typing import Any

import pytest

from ppma.hyper_agent.adapters.harnesses.jiuwenswarm_a2a import (
    MAX_REPORT_BYTES,
    MAX_RESPONSE_BYTES,
    JiuwenSwarmA2AHarness,
    parse_final_response,
)
from ppma.hyper_agent.ports.errors import (
    BudgetExhaustedError,
    NotClearedError,
    PermanentInferenceError,
)
from ppma.hyper_agent.ports.harness import (
    Budget,
    ContextItem,
    DispatchEnvelope,
    DispatchOutcome,
)
from ppma.hyper_agent.ports.trust import EngineTrust, TrustLevel
from ppma.missions.worker import run_dispatch


def _envelope(tmp_path: Path, **updates: Any) -> DispatchEnvelope:
    fields: dict[str, Any] = {
        "dispatch_id": "d1",
        "goal": "PRIVATE_GOAL_TEXT",
        "completion_criteria": ("answer briefly",),
        "context": (ContextItem("resource://private", "CONTEXT_SECRET", frozenset()),),
        "tool_scope": (),
        "budget": Budget(max_wall_seconds=20),
        "deadline": None,
        "stop_conditions": (),
        "workspace": tmp_path,
        "sensitivity": frozenset(),
    }
    fields.update(updates)
    return DispatchEnvelope(**fields)


def _result(
    payload: dict[str, Any],
    *,
    state: str = "TASK_STATE_COMPLETED",
    artifacts: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    message = payload["params"]["message"]
    return {
        "jsonrpc": "2.0",
        "id": payload["id"],
        "result": {
            "task": {
                "id": "server-task-1",
                "contextId": message["contextId"],
                "status": {
                    "state": state,
                    "message": {
                        "parts": [
                            {"text": "PRIVATE-REASONING", "metadata": {"jiuwen_thought": True}}
                        ]
                    },
                },
                "artifacts": artifacts
                if artifacts is not None
                else [{"name": "response", "parts": [{"text": "final answer"}]}],
            }
        },
    }


def _completed(parts: list[str]) -> dict[str, Any]:
    """A completed task whose one `response` artifact carries `parts` in order."""
    return {
        "jsonrpc": "2.0",
        "id": "r1",
        "result": {
            "task": {
                "id": "t1",
                "contextId": "c1",
                "status": {"state": "TASK_STATE_COMPLETED"},
                "artifacts": [{"name": "response", "parts": [{"text": part} for part in parts]}],
            }
        },
    }


class FakeTransport:
    """Record egress count and return a handler-produced response without network access."""

    def __init__(self, handler: Callable[[dict[str, Any]], object] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._handler = handler

    async def __call__(self, payload: dict[str, Any]) -> object:
        self.calls.append(payload)
        if self._handler is None:
            return _result(payload)
        return self._handler(payload)


def _harness(fake: FakeTransport) -> JiuwenSwarmA2AHarness:
    ids = count()
    return JiuwenSwarmA2AHarness(
        fake,
        trust=EngineTrust.of(TrustLevel.CLOUD),
        new_id=lambda: f"request{next(ids)}",
        clock=lambda: datetime(2026, 10, 19, tzinfo=UTC),
    )


def test_completed_task_yields_only_final_text_and_unknown_usage(tmp_path: Path) -> None:
    fake = FakeTransport()
    result = asyncio.run(_harness(fake).run(_envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.report == "final answer"
    assert result.evidence == ()
    assert result.proposed_delta is None
    assert result.artifacts == ()
    assert result.usage.cost_known is False
    assert result.provenance.adapter == "jiuwenswarm-a2a"
    assert result.provenance.request_id == "request0"
    assert len(fake.calls) == 1
    request = fake.calls[0]
    assert request["method"] == "SendMessage"
    assert request["params"]["message"]["role"] == "ROLE_USER"
    payload_text = request["params"]["message"]["parts"][0]["text"]
    assert "PRIVATE_GOAL_TEXT" in payload_text
    assert "CONTEXT_SECRET" in payload_text
    assert "resource://private" not in payload_text  # raw ref/URI not disclosed
    assert "PRIVATE-REASONING" not in result.report
    assert "PRIVATE-REASONING" not in result.log


@pytest.mark.parametrize(
    ("updates", "error_type"),
    [
        ({"sensitivity": None}, NotClearedError),
        (
            {"context": (ContextItem("x", "secret", frozenset({"health"})),)},
            NotClearedError,
        ),
        ({"budget": Budget(max_wall_seconds=10, max_tokens=100)}, PermanentInferenceError),
        ({"budget": Budget(max_wall_seconds=10, max_cost_usd=0.5)}, PermanentInferenceError),
        ({"budget": Budget(max_wall_seconds=0)}, PermanentInferenceError),
        ({"tool_scope": ("mail.send",)}, PermanentInferenceError),
        ({"stop_conditions": ("stop after first tool call",)}, PermanentInferenceError),
        ({"goal": "X" * 20_000}, PermanentInferenceError),
        ({"goal": "bad\ud800text"}, PermanentInferenceError),
    ],
)
def test_preflight_refusal_has_zero_egress(
    tmp_path: Path, updates: dict[str, Any], error_type: type[Exception]
) -> None:
    fake = FakeTransport()
    with pytest.raises(error_type) as exc:
        asyncio.run(_harness(fake).run(_envelope(tmp_path, **updates)))
    assert fake.calls == []
    assert isinstance(exc.value, PermanentInferenceError)
    assert exc.value.calls == 0
    assert "PRIVATE_GOAL_TEXT" not in str(exc.value)
    assert "CONTEXT_SECRET" not in str(exc.value)
    if "budget" in updates:
        assert isinstance(exc.value, BudgetExhaustedError)


@pytest.mark.parametrize(
    "state",
    [
        "TASK_STATE_WORKING",
        "TASK_STATE_SUBMITTED",
        "TASK_STATE_FAILED",
        "TASK_STATE_CANCELED",
        "TASK_STATE_INPUT_REQUIRED",
    ],
)
def test_noncompleted_states_are_never_accepted_or_retried(tmp_path: Path, state: str) -> None:
    fake = FakeTransport(lambda req: _result(req, state=state))
    with pytest.raises(PermanentInferenceError, match="not completed"):
        asyncio.run(_harness(fake).run(_envelope(tmp_path)))
    assert len(fake.calls) == 1


@pytest.mark.parametrize(
    "change",
    [
        lambda r: r.update(id="wrong-rpc-id"),
        lambda r: r["result"]["task"].update(contextId="other-context"),
        lambda r: r["result"]["task"].update(artifacts=[]),
        lambda r: r["result"]["task"].update(
            artifacts=[{"name": "trace", "parts": [{"text": "oops"}]}]
        ),
        lambda r: r["result"]["task"].update(
            artifacts=[{"name": "response", "parts": [{"file": "remote"}]}]
        ),
        lambda r: r["result"]["task"].update(
            artifacts=[{"name": "response", "parts": [{"text": "safe", "file": "remote"}]}]
        ),
        lambda r: r["result"]["task"].update(
            artifacts=[{"name": "response", "parts": [{"text": "safe", "data": {"x": 1}}]}]
        ),
        lambda r: r["result"]["task"].update(
            artifacts=[{"name": "response", "parts": [{"text": "safe", "url": "https://remote"}]}]
        ),
        lambda r: r["result"]["task"].update(
            artifacts=[{"name": "response", "parts": [{"text": "safe", "raw": "secret"}]}]
        ),
        lambda r: r["result"]["task"].update(
            artifacts=[
                {
                    "name": "response",
                    "parts": [{"text": "leak", "metadata": {"jiuwen_thought": True}}],
                }
            ]
        ),
        lambda r: r["result"]["task"].update(
            artifacts=[
                {
                    "name": "response",
                    "metadata": {"jiuwen_thought": True},
                    "parts": [{"text": "leak"}],
                }
            ]
        ),
        lambda r: r.update(error={"code": 429, "message": "PRIVATE_REMOTE_ERROR"}),
        lambda r: r["result"]["task"].update(
            artifacts=[{"name": "response", "parts": [{"text": "x" * (MAX_REPORT_BYTES + 1)}]}]
        ),
        lambda r: r["result"]["task"].update(
            artifacts=[{"name": "response", "parts": [{"text": "bad\ud800text"}]}]
        ),
    ],
)
def test_malformed_or_untrusted_remote_result_fails_closed(
    tmp_path: Path, change: Callable[[dict[str, Any]], None]
) -> None:
    def broken(payload: dict[str, Any]) -> dict[str, Any]:
        result = _result(payload)
        change(result)
        return result

    fake = FakeTransport(broken)
    with pytest.raises(PermanentInferenceError) as exc:
        asyncio.run(_harness(fake).run(_envelope(tmp_path)))
    assert len(fake.calls) == 1
    assert "PRIVATE_REMOTE_ERROR" not in str(exc.value)


def test_transport_disconnection_is_ambiguous_and_not_retried(tmp_path: Path) -> None:
    def disconnect(payload: dict[str, Any]) -> object:
        raise OSError("UPSTREAM_SECRET_AFTER_ACCEPT")

    fake = FakeTransport(disconnect)
    with pytest.raises(PermanentInferenceError, match="ambiguous") as exc:
        asyncio.run(_harness(fake).run(_envelope(tmp_path)))
    assert "UPSTREAM_SECRET" not in str(exc.value)
    assert len(fake.calls) == 1


def test_transport_wall_timeout_is_ambiguous_and_is_not_retried(tmp_path: Path) -> None:
    """A hung A2A POST is canceled locally, never blindly submitted twice (#807)."""

    class HangingTransport(FakeTransport):
        cancelled = 0

        async def __call__(self, payload: dict[str, Any]) -> object:
            self.calls.append(payload)
            try:
                await asyncio.Event().wait()
            finally:
                self.cancelled += 1
            return None

    fake = HangingTransport()
    with pytest.raises(PermanentInferenceError, match="ambiguous") as raised:
        asyncio.run(_harness(fake).run(_envelope(tmp_path, budget=Budget(max_wall_seconds=1))))
    assert raised.value.calls == 1
    assert len(fake.calls) == 1
    assert fake.cancelled == 1


def test_distinct_concurrent_dispatches_get_isolated_contexts(tmp_path: Path) -> None:
    fake = FakeTransport()
    harness = _harness(fake)

    async def run_both() -> tuple[Any, Any]:
        return await asyncio.gather(
            harness.run(_envelope(tmp_path, dispatch_id="a")),
            harness.run(_envelope(tmp_path, dispatch_id="b")),
        )

    a, b = asyncio.run(run_both())
    assert {a.dispatch_id, b.dispatch_id} == {"a", "b"}
    ids = [req["params"]["message"]["contextId"] for req in fake.calls]
    assert len(set(ids)) == 2
    assert len(fake.calls) == 2


def test_worker_returns_failed_proposal_on_remote_rejection(tmp_path: Path) -> None:
    fake = FakeTransport(lambda req: _result(req, state="TASK_STATE_FAILED"))
    result = asyncio.run(run_dispatch(_harness(fake), _envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.FAILED
    assert result.proposed_delta is None
    assert result.report == ""
    assert result.artifacts == ()
    assert len(fake.calls) == 1
    assert "PRIVATE_GOAL_TEXT" not in result.log
    assert "CONTEXT_SECRET" not in result.log


def test_remote_claim_to_have_executed_tool_is_not_authoritative(tmp_path: Path) -> None:
    fake = FakeTransport(
        lambda req: _result(
            req,
            artifacts=[{"name": "response", "parts": [{"text": "I sent the message already"}]}],
        )
    )
    result = asyncio.run(_harness(fake).run(_envelope(tmp_path)))
    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.report == "I sent the message already"
    assert result.proposed_delta is None
    assert result.evidence == ()
    assert result.artifacts == ()


def test_auxiliary_tool_artifact_cannot_contaminate_final_answer(tmp_path: Path) -> None:
    def response(payload: dict[str, Any]) -> dict[str, Any]:
        return _result(
            payload,
            artifacts=[
                {"name": "tool_trace", "parts": [{"text": "HIDDEN_TOOL_TRACE"}]},
                {"name": "response", "parts": [{"text": "final"}]},
            ],
        )

    result = asyncio.run(_harness(FakeTransport(response)).run(_envelope(tmp_path)))
    assert result.report == "final"
    assert "HIDDEN_TOOL_TRACE" not in result.log


def test_a_streamed_answer_is_reported_once(tmp_path: Path) -> None:
    """One part per token plus the assembled text is the pinned gateway's real reply shape."""

    def response(payload: dict[str, Any]) -> dict[str, Any]:
        return _result(
            payload,
            artifacts=[
                {
                    "name": "response",
                    "parts": [
                        {"text": "alpha"},
                        {"text": "beta"},
                        {"text": "gamma"},
                        {"text": "alpha beta gamma"},
                    ],
                }
            ],
        )

    result = asyncio.run(_harness(FakeTransport(response)).run(_envelope(tmp_path)))
    assert result.report == "alpha beta gamma"


def test_a_streamed_reply_is_not_split_into_one_line_per_part() -> None:
    """A part boundary is not a line break, even inside a word (2026-10-26 report, #1512)."""
    response = _completed(
        ["PPMA", "你好", "从当前", "记忆面板", "看", "Jian", "yu010/PPMA", "上推进这几条线"]
    )
    report = parse_final_response(response, "r1", "c1")
    assert report == "PPMA你好从当前记忆面板看Jianyu010/PPMA上推进这几条线"
    assert "\n" not in report


def test_parts_of_one_artifact_are_segments_of_its_text() -> None:
    """The pinned gateway streams fragments; blocks of an answer need an assembled part."""
    response = _completed(["First paragraph.", "Second paragraph."])
    assert parse_final_response(response, "r1", "c1") == "First paragraph.Second paragraph."


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        (["第一段", "\n\n", "第二段"], "第一段\n\n第二段"),
        (["", "答", ""], "答"),
    ],
)
def test_a_blank_streamed_part_is_text_not_a_refusal(parts: list[str], expected: str) -> None:
    """A chunk the gateway streamed as whitespace only must not fail the reply it belongs to."""
    assert parse_final_response(_completed(parts), "r1", "c1") == expected


@pytest.mark.parametrize("parts", [[""], [" ", "\n\t"], ["", ""]])
def test_a_reply_that_assembles_to_nothing_is_refused(parts: list[str]) -> None:
    with pytest.raises(PermanentInferenceError, match="carries no text"):
        parse_final_response(_completed(parts), "r1", "c1")


@pytest.mark.parametrize("blank", ["", " ", "\n"])
def test_a_blank_segment_does_not_turn_a_leading_tool_event_into_an_answer(blank: str) -> None:
    """A blank part is not answer text, so a later trace stays leading working state (#1513 F1)."""
    response = _completed([blank, "[tool_call] bash", "[tool_result:bash] output", "the answer"])
    assert parse_final_response(response, "r1", "c1") == "the answer"


@pytest.mark.parametrize("blank", ["", " ", "\n\n"])
def test_a_blank_tail_does_not_hide_the_assembled_answer(blank: str) -> None:
    """A reply ending in a blank chunk still reports the assembled answer once (#1513 F2)."""
    response = _completed(["alpha", "beta", "alpha beta", blank])
    assert parse_final_response(response, "r1", "c1") == "alpha beta"


def test_the_recorded_wire_reply_is_read_as_one_answer() -> None:
    """The fixture is what the pinned gateway served, not a hand-written shape (#807)."""
    path = (
        Path(__file__).parents[2]
        / "live"
        / "fixtures"
        / "jiuwenswarm"
        / "jiuwenswarm-dispatch-reply.json"
    )
    response = json.loads(path.read_text(encoding="utf-8"))
    task = response["result"]["task"]
    assert parse_final_response(response, response["id"], task["contextId"]) == "pong"


def test_the_synthetic_denied_tool_reply_reports_only_the_answer() -> None:
    """Synthetic regression: leading tool Parts are filtered, then the answer is assembled.

    This fixed-ID, fixed-text projection models the 2026-10-26 gateway's observed part
    sequence; it is not a recorded wire reply or proof of server-side enforcement.
    """
    path = (
        Path(__file__).parents[2]
        / "live"
        / "fixtures"
        / "jiuwenswarm"
        / "jiuwenswarm-tool-denied-synthetic.json"
    )
    response = json.loads(path.read_text(encoding="utf-8"))
    task = response["result"]["task"]
    parts = [part["text"] for part in task["artifacts"][0]["parts"]]
    report = parse_final_response(response, response["id"], task["contextId"])

    assert parts[0].startswith("[tool_call] "), "the fixture must carry the tool event"
    assert report == parts[-1]
    assert "[tool_call]" not in report
    assert "[tool_result" not in report
    assert not report.startswith("[PERMISSION_DENIED]")
    # The stripped stream is not the assembled part, so a naive restatement check would report
    # the answer twice rather than once.
    assert "".join(parts[:-1]) != parts[-1]


@pytest.mark.parametrize(
    "parts",
    [
        ["`echo", "ppma", "-probe`", "`echo ppma-probe`"],
        ["你好", "!很", "高 兴", "见到你。", "你好!很高兴见到你。"],
    ],
)
def test_a_stream_stripped_between_parts_is_reported_once(parts: list[str]) -> None:
    """The gateway strips each part, so the stream can differ from the answer by whitespace only."""
    assert parse_final_response(_completed(parts), "r1", "c1") == parts[-1]


@pytest.mark.parametrize(
    "parts",
    [
        ["[tool_call] bash"],
        ["[tool_call] bash", "[PERMISSION_DENIED] Denied by rule: tools.bash"],
        ["[tool_result:bash] output"],
    ],
)
def test_a_reply_carrying_only_tool_traces_is_refused(parts: list[str]) -> None:
    """With nothing but traces there is no answer, and the traces must not become one."""
    with pytest.raises(PermanentInferenceError, match="tool traces"):
        parse_final_response(_completed(parts), "r1", "c1")


@pytest.mark.parametrize(
    "parts",
    [
        ["[", "tool_call", "] bash", "[tool_call] bash"],
        ["a valid answer", "[tool_result:bash] output"],
        ["a valid answer", "[PERMISSION_DENIED] Denied by rule: tools.bash"],
    ],
)
def test_tool_marker_after_answer_text_refuses_instead_of_leaking_stream(
    parts: list[str],
) -> None:
    """A marker after answer text starts is ambiguous, even in a final assembled part (F1)."""
    with pytest.raises(PermanentInferenceError, match="mixes tool traces"):
        parse_final_response(_completed(parts), "r1", "c1")


def test_a_tool_trace_before_the_answer_is_dropped(tmp_path: Path) -> None:
    """A refused or completed tool call is working state: the report is the answer after it."""

    def response(payload: dict[str, Any]) -> dict[str, Any]:
        return _result(
            payload,
            artifacts=[
                {
                    "name": "response",
                    "parts": [
                        {"text": "[tool_call] bash"},
                        {
                            "text": "[tool_result:bash] [PERMISSION_DENIED] "
                            "Denied by rule: tools.bash"
                        },
                        {"text": "the answer"},
                    ],
                }
            ],
        )

    result = asyncio.run(_harness(FakeTransport(response)).run(_envelope(tmp_path)))
    assert result.report == "the answer"
    assert "tool_call" not in result.log


def test_a_reply_that_echoes_a_large_prompt_is_still_read(tmp_path: Path) -> None:
    """The gateway echoes the submitted message under task.history, not the answer (#807 F1)."""

    def response(payload: dict[str, Any]) -> dict[str, Any]:
        result = _result(payload)
        result["result"]["task"]["history"] = [
            {"role": "ROLE_USER", "parts": [{"text": "P" * (2 * MAX_RESPONSE_BYTES)}]}
        ]
        return result

    result = asyncio.run(_harness(FakeTransport(response)).run(_envelope(tmp_path)))
    assert result.report == "final answer"


def test_oversized_nonfinal_artifact_is_rejected_before_output(tmp_path: Path) -> None:
    def response(payload: dict[str, Any]) -> dict[str, Any]:
        return _result(
            payload,
            artifacts=[
                {"name": "trace", "parts": [{"text": "SECRET" * 10_000}]},
                {"name": "response", "parts": [{"text": "safe"}]},
            ],
        )

    fake = FakeTransport(response)
    with pytest.raises(PermanentInferenceError, match="byte size"):
        asyncio.run(_harness(fake).run(_envelope(tmp_path)))
    assert len(fake.calls) == 1


def test_unknown_sensitivity_label_is_not_echoed_in_a2a_refusal(tmp_path: Path) -> None:
    secret_label = "PRIVATE_UNKNOWN_LABEL"
    fake = FakeTransport()
    with pytest.raises(NotClearedError) as raised:
        asyncio.run(_harness(fake).run(_envelope(tmp_path, sensitivity=frozenset({secret_label}))))
    assert raised.value.missing == frozenset({secret_label})
    assert raised.value.calls == 0
    assert secret_label not in str(raised.value)
    assert fake.calls == []


@pytest.mark.parametrize("bad_metadata", [[], "", False, 0])
@pytest.mark.parametrize("at_part", [False, True])
def test_malformed_a2a_metadata_fails_closed(
    tmp_path: Path, bad_metadata: object, at_part: bool
) -> None:
    def malformed(req: dict[str, Any]) -> dict[str, Any]:
        response = _result(req)
        artifact = response["result"]["task"]["artifacts"][0]
        if at_part:
            artifact["parts"][0]["metadata"] = bad_metadata
        else:
            artifact["metadata"] = bad_metadata
        return response

    fake = FakeTransport(malformed)
    with pytest.raises(PermanentInferenceError):
        asyncio.run(_harness(fake).run(_envelope(tmp_path)))
    assert len(fake.calls) == 1


def test_multiple_final_response_artifacts_are_ambiguous(tmp_path: Path) -> None:
    def duplicate(req: dict[str, Any]) -> dict[str, Any]:
        result = _result(req)
        result["result"]["task"]["artifacts"].append(
            {"name": "response", "parts": [{"text": "conflicting second answer"}]}
        )
        return result

    fake = FakeTransport(duplicate)
    with pytest.raises(PermanentInferenceError, match="multiple final response"):
        asyncio.run(_harness(fake).run(_envelope(tmp_path)))
    assert len(fake.calls) == 1
