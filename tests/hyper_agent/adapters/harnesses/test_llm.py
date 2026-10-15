"""Tests for the LLM agent-harness adapter in ``ppma.hyper_agent.adapters.harnesses.llm``.

The proposed delta is validated with the real dispatch review; every transport is fake.
"""

import asyncio
import json
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ppma.core.pipeline.dispatch import review_dispatch
from ppma.core.pipeline.dispatch_scope import check_scope
from ppma.core.triggers import DispatchResultTrigger
from ppma.hyper_agent.adapters.harnesses.llm import LLMHarness
from ppma.hyper_agent.adapters.models.fake import FakeDecider
from ppma.hyper_agent.adapters.models.llm import LLMClient
from ppma.hyper_agent.ports import Budget, ContextItem, DispatchEnvelope, DispatchOutcome
from ppma.storage.ports.read import CommitProvenance, StateRecord

FIXED_TIME = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)

VALID_ANSWER = json.dumps(
    {
        "outcome": "completed",
        "report": "Drafted the mail within the authorized scope.",
        "evidence": ["authorized_scope"],
        "proposed_delta": {
            "commands": [
                {
                    "type": "mail.send",
                    "target": "mail",
                    "args": {"to": "friend@example.com", "subject": "Tennis"},
                }
            ]
        },
    }
)

SCOPE = {
    "max_commands": 1,
    "rules": [
        {"path": "commands.*.target", "equals": "mail"},
        {"path": "commands.*.args.to", "one_of": ["friend@example.com"]},
    ],
    "unique_paths": [],
}


def _fixed_clock() -> datetime:
    return FIXED_TIME


def _response(content: str) -> dict[str, Any]:
    return {
        "id": "req-1",
        "model": "test-model",
        "choices": [{"message": {"role": "assistant", "content": content}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 5},
    }


class FakeTransport:
    """A recorded sequence of responses; an ``Exception`` item is raised instead."""

    def __init__(self, responses: list[dict[str, Any] | Exception]) -> None:
        self.responses = responses
        self.calls: list[tuple[str, dict[str, str], dict[str, Any], float]] = []

    def __call__(
        self, url: str, headers: dict[str, str], body: dict[str, Any], timeout: float
    ) -> dict[str, Any]:
        self.calls.append((url, headers, body, timeout))
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def _envelope(
    *,
    dispatch_id: str = "dispatch-1",
    tool_scope: tuple[str, ...] = ("mail.send",),
    max_tokens: int | None = None,
) -> DispatchEnvelope:
    return DispatchEnvelope(
        dispatch_id=dispatch_id,
        goal="Draft a tennis invitation",
        completion_criteria=("draft prepared",),
        context=(ContextItem("authorized_scope", json.dumps(SCOPE)),),
        tool_scope=tool_scope,
        budget=Budget(max_wall_seconds=60, max_tokens=max_tokens),
        deadline=None,
        stop_conditions=("do not send outside scope",),
        workspace=Path("/tmp/does-not-matter"),
    )


def _harness(transport: FakeTransport) -> LLMHarness:
    client = LLMClient(base_url="http://x/v1", model="test-model", post=transport, retry_delay=0.0)
    return LLMHarness(client, clock=_fixed_clock)


def _ids() -> Callable[[], str]:
    counter = 0

    def generate() -> str:
        nonlocal counter
        counter += 1
        return f"id{counter}"

    return generate


def test_harness_name_is_llm() -> None:
    assert _harness(FakeTransport([])).name == "llm"


def test_harness_completed_answer_matches_the_review_shape() -> None:
    result = asyncio.run(_harness(FakeTransport([_response(VALID_ANSWER)])).run(_envelope()))

    assert result.outcome is DispatchOutcome.COMPLETED
    assert result.artifacts == ()
    assert result.provenance.adapter == "llm"
    assert result.provenance.model == "test-model"
    assert result.provenance.request_id == "req-1"
    assert result.provenance.at == FIXED_TIME
    assert result.proposed_delta is not None
    command = result.proposed_delta["commands"][0]
    assert set(command) >= {"type", "target", "args"}
    assert check_scope(dict(result.proposed_delta), SCOPE) == []


def test_harness_proposed_delta_is_accepted_by_the_real_dispatch_review() -> None:
    result = asyncio.run(_harness(FakeTransport([_response(VALID_ANSWER)])).run(_envelope()))
    assert result.proposed_delta is not None

    async def scenario() -> Any:
        record = StateRecord(
            space="_space",
            key="dispatches/dispatch-1",
            value={
                "decision_id": "d0",
                "status": "queued",
                "title": "Tennis",
                "requested_by": "megaentrance",
                "hub_id": None,
                "context": [{"ref": "authorized_scope", "content": json.dumps(SCOPE)}],
                "tool_scope": ["mail.send"],
            },
            version=1,
            updated_at=FIXED_TIME,
            provenance=CommitProvenance(
                actor="test", trigger="test", decision_id=None, basis=(), at=FIXED_TIME
            ),
        )
        state = _State(record)
        trigger = DispatchResultTrigger(
            space="_space", dispatch_id="dispatch-1", decision_id="d0", result=result
        )
        decider = FakeDecider(rules={"surface.command": "issue"}, clock=_fixed_clock)
        return await review_dispatch(state, trigger, decider, _fixed_clock, _ids())

    decision = asyncio.run(scenario())

    assert decision.commands, "the reviewed dispatch should issue the scoped command"
    assert decision.commands[0].type == "mail.send"
    assert decision.commands[0].args["to"] == "friend@example.com"


def test_harness_retries_once_on_an_invalid_answer_then_succeeds() -> None:
    transport = FakeTransport([_response("not json"), _response(VALID_ANSWER)])
    result = asyncio.run(_harness(transport).run(_envelope()))

    assert result.outcome is DispatchOutcome.COMPLETED
    assert len(transport.calls) == 2
    assert result.usage.input_tokens == 6
    assert result.usage.output_tokens == 10


def test_harness_failed_after_two_invalid_answers_without_raising() -> None:
    transport = FakeTransport([_response("nope"), _response("still nope")])
    result = asyncio.run(_harness(transport).run(_envelope()))

    assert result.outcome is DispatchOutcome.FAILED
    assert "invalid JSON" in result.report
    assert result.proposed_delta is None
    assert result.usage.input_tokens == 6
    assert result.usage.output_tokens == 10


def test_harness_uses_the_wall_budget_as_the_http_timeout() -> None:
    transport = FakeTransport([_response(VALID_ANSWER)])
    asyncio.run(_harness(transport).run(_envelope()))

    assert transport.calls[0][3] == 60.0


def test_harness_never_writes_a_file(tmp_path: Path) -> None:
    envelope = DispatchEnvelope(
        dispatch_id="dispatch-1",
        goal="g",
        completion_criteria=(),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=60),
        deadline=None,
        stop_conditions=(),
        workspace=tmp_path,
    )
    result = asyncio.run(_harness(FakeTransport([_response(VALID_ANSWER)])).run(envelope))

    assert result.artifacts == ()
    assert list(tmp_path.iterdir()) == []


class _State:
    """A minimal ``StateReader`` returning one seeded dispatch record."""

    def __init__(self, record: StateRecord) -> None:
        self._record = record

    async def get(self, space: str, key: str) -> StateRecord | None:
        return self._record if key == self._record.key else None

    async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
        return [self._record] if self._record.key.startswith(prefix) else []

    async def version(self, space: str) -> int:
        return self._record.version


def test_harness_uses_task_cap_without_an_envelope_token_budget() -> None:
    transport = FakeTransport([_response(VALID_ANSWER)])
    asyncio.run(_harness(transport).run(_envelope()))

    assert transport.calls[0][2]["max_tokens"] == 4096


def test_harness_caps_each_call_at_the_tokens_left_in_the_budget() -> None:
    transport = FakeTransport([_response("not json"), _response(VALID_ANSWER)])
    result = asyncio.run(_harness(transport).run(_envelope(max_tokens=500)))

    assert result.outcome is DispatchOutcome.COMPLETED
    assert transport.calls[0][2]["max_tokens"] == 500
    # The first call used 3 + 5 tokens, so the retry may use at most 492.
    assert transport.calls[1][2]["max_tokens"] == 492


def test_harness_does_not_retry_once_the_token_budget_is_spent() -> None:
    transport = FakeTransport([_response("not json"), _response(VALID_ANSWER)])
    result = asyncio.run(_harness(transport).run(_envelope(max_tokens=8)))

    assert len(transport.calls) == 1
    assert result.outcome is DispatchOutcome.BUDGET_EXCEEDED
    assert result.usage.input_tokens + result.usage.output_tokens == 8
