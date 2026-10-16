"""Review a staged sandbox result against the accepted scope before issuing any effect."""

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from ppma.core.decisions import (
    ActivationDecision,
    BasisRef,
    CommandDraft,
    DecisionKind,
    Delta,
    scored_basis,
)
from ppma.core.dispatch_diagnostics import failure_fields
from ppma.core.gate import Gate
from ppma.core.memory.hub import Hub
from ppma.core.pipeline.dispatch_scope import check_scope
from ppma.core.pipeline.plans import ToolCandidate
from ppma.core.pipeline.sources import live_sources, live_statement_ids
from ppma.core.triggers import DispatchResultTrigger
from ppma.hyper_agent.ports import Decider, DecideRequest
from ppma.storage.ports.read import StateReader
from ppma_contracts.standard import UiDeliverBriefArgs


async def review_dispatch(
    state: StateReader,
    trigger: DispatchResultTrigger,
    decider: Decider,
    clock: Callable[[], datetime],
    ids: Callable[[], str],
) -> ActivationDecision:
    version = await state.version(trigger.space)
    record = await state.get(trigger.space, f"dispatches/{trigger.dispatch_id}")
    decision_id = ids()
    basis = (BasisRef("dispatch", trigger.dispatch_id),)
    if (
        record is None
        or record.value["decision_id"] != trigger.decision_id
        or trigger.result.dispatch_id != trigger.dispatch_id
    ):
        return ActivationDecision(
            decision_id, DecisionKind.NOOP, "Unknown or mismatched dispatch", basis=basis
        )
    if record.value["status"] in {"completed", "failed", "stopped"}:
        return ActivationDecision(
            decision_id, DecisionKind.NOOP, "Dispatch already reviewed", basis=basis
        )
    result = trigger.result
    reasons = Gate(state).review_dispatch(result)
    commands: list[CommandDraft] = []
    scores: list[BasisRef] = []
    live = await live_statement_ids(state, trigger.space)
    if result.proposed_delta is not None:
        try:
            scopes = [
                json.loads(item["content"])
                for item in record.value.get("context", [])
                if item["ref"] == "authorized_scope"
            ]
        except (ValueError, TypeError, KeyError):
            scopes = []
        if len(scopes) == 1 and not isinstance(scopes[0], dict):
            scopes = []
        if len(scopes) != 1:
            reasons.append("proposal has no accepted scope")
        else:
            reasons.extend(check_scope(dict(result.proposed_delta), scopes[0]))
        if not reasons:
            for value in result.proposed_delta.get("commands", []):
                try:
                    candidate = ToolCandidate.model_validate(
                        {
                            key: value[key]
                            for key in ["target", "type", "args", "sources"]
                            if key in value
                        }
                        | {"rationale": "Accept a draft within the user's authorized scope"}
                    )
                except (ValidationError, KeyError, TypeError):
                    reasons.append("malformed proposed command")
                    break
                if candidate.type not in record.value.get("tool_scope", []):
                    reasons.append("proposed effect is outside tool scope")
                    break
                choice = await decider.decide(
                    DecideRequest(
                        state=json.dumps({"scope": scopes[0], "candidate": value}),
                        question="Is this scoped command correct as issued?",
                        options=("issue", "withhold"),
                        task="surface.command",
                    )
                )
                if choice.value == "issue":
                    commands.append(
                        CommandDraft(
                            candidate.target,
                            candidate.type,
                            candidate.args,
                            choice.probabilities["issue"],
                            choice.calibrated,
                            candidate.rationale,
                            scored_by=choice.provenance.adapter,
                            sources=live_sources(candidate.sources, live),
                        )
                    )
                    scores.append(scored_basis("surface.command", choice.provenance))
    # The first non-blank line names the finding; any non-blank report is delivered as a brief.
    finding = next((line for line in result.report.splitlines() if line.strip()), "")
    quiet_recheck = not result.report.strip() and any(
        item.get("ref") == "brief" and item.get("content") == "quiet"
        for item in record.value.get("context", [])
        if isinstance(item, dict)
    )
    status = "failed" if reasons else "completed"
    delta = Delta(
        record.key,
        {
            **record.value,
            "status": status,
            "summary": "; ".join(reasons)
            if reasons
            else (finding or "Re-check found no new findings"),
            "progress": 1.0,
            "reviewed_at": clock().isoformat(),
            **(failure_fields(result, reasons) if reasons else {}),
        },
    )
    deltas = [delta]
    hub_id = record.value.get("hub_id")
    if (
        hub_id
        and (hub_record := await state.get(trigger.space, f"surface/hubs/{hub_id}")) is not None
    ):
        hub = Hub.model_validate(hub_record.value).without_dispatch(trigger.dispatch_id)
        deltas.append(Delta(hub_record.key, hub.model_dump(mode="json")))
    if reasons:
        return ActivationDecision(
            decision_id,
            DecisionKind.UPDATE_STATE,
            "Rejected scoped dispatch proposal",
            basis=basis,
            deltas=tuple(deltas),
            expected_version=version,
        )
    if quiet_recheck and not commands:
        # The demo marks a same-finding re-check quiet: it updates memory without reaching the
        # feed. Accepted commands are never dropped — they outrank the quiet marker.
        return ActivationDecision(
            decision_id,
            DecisionKind.UPDATE_STATE,
            "Re-check found no new findings",
            basis=basis,
            deltas=tuple(deltas),
            expected_version=version,
        )
    if finding:
        args: dict[str, Any] = UiDeliverBriefArgs(
            title=record.value["title"], body_markdown=result.report
        ).model_dump(mode="json")
        choice = await decider.decide(
            DecideRequest(
                state=json.dumps({"candidate": args}),
                question="Is this report correct to deliver?",
                options=("issue", "withhold"),
                task="surface.command",
            )
        )
        if choice.value == "issue":
            commands.append(
                CommandDraft(
                    str(record.value["requested_by"]),
                    "ui.deliver_brief",
                    args,
                    choice.probabilities["issue"],
                    choice.calibrated,
                    "Deliver the accepted report",
                    hub_id=str(hub_id) if hub_id else None,
                    effect_key="brief:" + trigger.dispatch_id,
                    scored_by=choice.provenance.adapter,
                )
            )
            scores.append(scored_basis("surface.command", choice.provenance))
    return ActivationDecision(
        decision_id,
        DecisionKind.ISSUE_COMMAND if commands else DecisionKind.UPDATE_STATE,
        "Accept the reviewed dispatch result",
        basis=(*basis, *dict.fromkeys(scores)),
        deltas=tuple(deltas),
        commands=tuple(commands),
        expected_version=version,
    )
