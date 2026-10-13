"""A reviewed dispatch may never drop a command it has already accepted."""

import json
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.core.decisions import DecisionKind
from ppma.core.pipeline.dispatch import review_dispatch
from ppma.core.triggers import DispatchResultTrigger
from ppma.hyper_agent.adapters.models.fake import FakeDecider
from ppma.hyper_agent.ports import DispatchOutcome, DispatchResult, ModelProvenance, Usage
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange

NOW = datetime(2026, 10, 17, 8, tzinfo=UTC)

SCOPE: dict[str, Any] = {
    "recipients": ["alex@example.com"],
    "slot": {"start": "2026-10-17T14:00:00+00:00", "end": "2026-10-17T17:00:00+00:00"},
    "subject": "Tennis Saturday",
    "thread_id": "tennis-sat",
    "label": "Sat 14:00",
    "matches": [
        {
            "start": "2026-10-17T14:00:00+00:00",
            "end": "2026-10-17T17:00:00+00:00",
            "label": "Sat 14:00",
        }
    ],
    "max_commands": 1,
    "unique_paths": ["commands.*.args.to"],
    "rules": [
        {"path": "commands.*.target", "equals": "mail"},
        {"path": "commands.*.type", "equals": "mail.send"},
        {"path": "commands.*.args.to", "one_of": ["alex@example.com"]},
        {"path": "commands.*.args.subject", "equals": "Tennis Saturday"},
        {"path": "commands.*.args.thread_id", "equals": "tennis-sat"},
    ],
}

PROPOSAL: dict[str, Any] = {
    "commands": [
        {
            "target": "mail",
            "type": "mail.send",
            "slot": SCOPE["slot"],
            "args": {
                "to": "alex@example.com",
                "subject": "Tennis Saturday",
                "thread_id": "tennis-sat",
                "body": "Hey Alex - up for tennis on Sat 14:00? Let me know!",
            },
        }
    ]
}


def result(*, report: str) -> DispatchResult:
    return DispatchResult(
        dispatch_id="d1",
        outcome=DispatchOutcome.COMPLETED,
        report=report,
        evidence=(),
        artifacts=(),
        log="",
        proposed_delta=PROPOSAL,
        usage=Usage(),
        provenance=ModelProvenance(adapter="test", model="test", at=NOW),
    )


async def run_review(*, report: str, context: list[dict[str, str]]) -> Any:
    state = InMemoryStateStore(clock=lambda: NOW)
    await state.commit(
        "demo",
        (
            StateChange(
                key="dispatches/d1",
                value={
                    "decision_id": "dec1",
                    "status": "running",
                    "tool_scope": ["mail.send"],
                    "title": "Draft tennis invitations",
                    "requested_by": "megaentrance",
                    "hub_id": None,
                    "context": context,
                },
            ),
        ),
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW),
    )
    trigger = DispatchResultTrigger(
        space="demo", dispatch_id="d1", decision_id="dec1", result=result(report=report)
    )
    return await review_dispatch(
        state, trigger, FakeDecider(clock=lambda: NOW), lambda: NOW, lambda: "n"
    )


@pytest.mark.anyio
async def test_empty_report_still_issues_accepted_commands() -> None:
    decision = await run_review(
        report="", context=[{"ref": "authorized_scope", "content": json.dumps(SCOPE)}]
    )
    assert decision.kind is DecisionKind.ISSUE_COMMAND
    assert [command.type for command in decision.commands] == ["mail.send"]


@pytest.mark.anyio
async def test_quiet_marker_with_accepted_commands_still_issues_them() -> None:
    decision = await run_review(
        report="",
        context=[
            {"ref": "authorized_scope", "content": json.dumps(SCOPE)},
            {"ref": "brief", "content": "quiet"},
        ],
    )
    assert decision.kind is DecisionKind.ISSUE_COMMAND
    assert [command.type for command in decision.commands] == ["mail.send"]


@pytest.mark.anyio
async def test_a_report_starting_with_a_blank_line_still_reaches_the_feed() -> None:
    # Codex review on #142: whether a brief is delivered must not depend on the first line alone.
    decision = await run_review(
        report="\n3 readings: no further episodes.",
        context=[{"ref": "authorized_scope", "content": json.dumps(SCOPE)}],
    )
    assert "ui.deliver_brief" in [command.type for command in decision.commands]
