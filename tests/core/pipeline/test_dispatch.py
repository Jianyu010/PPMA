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


TWO_SCOPE: dict[str, Any] = {
    **SCOPE,
    "max_commands": 2,
    "rules": [
        {"path": "commands.*.target", "equals": "mail"},
        {"path": "commands.*.type", "equals": "mail.send"},
        {"path": "commands.*.args.to", "one_of": ["alex@example.com", "sam@example.com"]},
        {"path": "commands.*.args.subject", "equals": "Tennis Saturday"},
        {"path": "commands.*.args.thread_id", "equals": "tennis-sat"},
    ],
}

TWO_PROPOSAL: dict[str, Any] = {
    "commands": [
        {**PROPOSAL["commands"][0], "args": {**PROPOSAL["commands"][0]["args"], "to": to}}
        for to in ("alex@example.com", "sam@example.com")
    ]
}


def result(*, report: str, proposal: dict[str, Any] | None = None) -> DispatchResult:
    return DispatchResult(
        dispatch_id="d1",
        outcome=DispatchOutcome.COMPLETED,
        report=report,
        evidence=(),
        artifacts=(),
        log="",
        proposed_delta=PROPOSAL if proposal is None else proposal,
        usage=Usage(),
        provenance=ModelProvenance(adapter="test", model="test", at=NOW),
    )


async def run_review(
    *,
    report: str,
    context: list[dict[str, str]],
    proposal: dict[str, Any] | None = None,
    requested_by: str = "megaentrance",
) -> Any:
    state = InMemoryStateStore(clock=lambda: NOW)
    await state.commit(
        "_ppma",
        (
            StateChange(
                key="apps/mail/manifest",
                value={
                    "app": "mail",
                    "version": "1",
                    "display_name": "Mail",
                    "tools": [{"name": "mail.send", "effect": "external"}],
                },
            ),
            StateChange(
                key="apps/megaentrance/manifest",
                value={
                    "app": "megaentrance",
                    "version": "1",
                    "display_name": "Mega Entrance",
                    "tools": [],
                },
            ),
        ),
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW),
    )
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
                    "requested_by": requested_by,
                    "hub_id": None,
                    "context": context,
                },
            ),
        ),
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW),
    )
    trigger = DispatchResultTrigger(
        space="demo",
        dispatch_id="d1",
        decision_id="dec1",
        result=result(report=report, proposal=proposal),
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


@pytest.mark.anyio
async def test_report_is_not_delivered_to_an_unknown_app() -> None:
    # An LLM plan may set `return_to: "user"`; the brief must not be issued to a non-app, and must
    # not drag the accepted commands down with it (PPMA#248).
    decision = await run_review(
        report="\nDrafted two invitations.",
        context=[{"ref": "authorized_scope", "content": json.dumps(TWO_SCOPE)}],
        proposal=TWO_PROPOSAL,
        requested_by="user",
    )
    assert decision.kind is DecisionKind.ISSUE_COMMAND
    assert [command.type for command in decision.commands] == ["mail.send", "mail.send"]
    assert "ui.deliver_brief" not in [command.type for command in decision.commands]
    assert "report not delivered: no app 'user'" in decision.rationale


@pytest.mark.anyio
async def test_report_is_delivered_to_a_known_app() -> None:
    decision = await run_review(
        report="Tennis invitations drafted.",
        context=[{"ref": "authorized_scope", "content": json.dumps(SCOPE)}],
        requested_by="megaentrance",
    )
    briefs = [command for command in decision.commands if command.type == "ui.deliver_brief"]
    assert [command.target for command in briefs] == ["megaentrance"]


@pytest.mark.anyio
async def test_a_command_naming_the_tool_is_sent_to_its_declaring_app() -> None:
    # A model may fill `target` with an address; the review points the command at the one app
    # that declares its tool, so the scope's `commands.*.target` rule then passes (PPMA#244).
    proposal = {
        "commands": [
            {
                **PROPOSAL["commands"][0],
                "target": "jordan@example.com",
            }
        ]
    }
    decision = await run_review(
        report="",
        context=[{"ref": "authorized_scope", "content": json.dumps(SCOPE)}],
        proposal=proposal,
    )

    assert decision.kind is DecisionKind.ISSUE_COMMAND
    assert [command.target for command in decision.commands] == ["mail"]
    assert "repaired" in decision.rationale
