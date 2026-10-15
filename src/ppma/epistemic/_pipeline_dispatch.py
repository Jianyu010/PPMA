"""Review a staged sandbox result against the accepted scope before issuing any effect."""

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from ppma.epistemic._dispatch_scope import check_scope
from ppma.epistemic._pipeline_plans import ToolCandidate
from ppma.epistemic._pipeline_sources import live_sources, live_statement_ids
from ppma.epistemic.decisions import (
    ActivationDecision,
    BasisRef,
    CommandDraft,
    DecisionKind,
    Delta,
    scored_basis,
)
from ppma.epistemic.dispatch_diagnostics import failure_fields
from ppma.epistemic.gate import Gate
from ppma.epistemic.triggers import DispatchResultTrigger
from ppma.gateway import Decider, DecideRequest
from ppma.memory.hub import Hub
from ppma.persistence.read import StateReader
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
    notes: list[str] = []
    live = await live_statement_ids(state, trigger.space)
    if result.proposed_delta is not None:
        proposal = _repair_targets(
            dict(result.proposed_delta), await _declared_tool_apps(state), notes
        )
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
            reasons.extend(check_scope(proposal, scopes[0]))
        if not reasons:
            for value in proposal.get("commands", []):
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
    requested_by = str(record.value["requested_by"])
    deliver_brief = bool(finding) and requested_by in await _manifest_app_ids(state)
    if finding and not deliver_brief:
        notes.append(f"report not delivered: no app '{requested_by}'")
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
    repairs = f" — {'; '.join(notes)}" if notes else ""
    if reasons:
        return ActivationDecision(
            decision_id,
            DecisionKind.UPDATE_STATE,
            "Rejected scoped dispatch proposal" + repairs,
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
    if deliver_brief:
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
                    requested_by,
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
        "Accept the reviewed dispatch result" + repairs,
        basis=(*basis, *dict.fromkeys(scores)),
        deltas=tuple(deltas),
        commands=tuple(commands),
        expected_version=version,
    )


async def _manifest_app_ids(state: StateReader) -> set[str]:
    """The app id of every manifest stored in the reserved ``_ppma`` space."""
    return {
        str(dict(record.value).get("app", ""))
        for record in await state.list("_ppma", prefix="apps/")
    }


async def _declared_tool_apps(state: StateReader) -> dict[str, set[str]]:
    """Every declared manifest tool, mapped to the apps that declare it."""
    declared: dict[str, set[str]] = {}
    for record in await state.list("_ppma", prefix="apps/"):
        value = dict(record.value)
        app = str(value.get("app", ""))
        for tool in value.get("tools", []) or []:
            declared.setdefault(str(tool.get("name", "")), set()).add(app)
    return declared


def _repair_targets(
    proposal: dict[str, Any], declared: dict[str, set[str]], notes: list[str]
) -> dict[str, Any]:
    """Point a command at the one app that declares its tool (PPMA#244).

    A model that fills ``target`` with an address or another field still names a tool exactly one
    manifest app declares; the command is sent to that app, and the change is recorded.
    """
    commands = proposal.get("commands")
    if not isinstance(commands, list):
        return proposal
    repaired: list[Any] = []
    for value in commands:
        if not isinstance(value, dict):
            repaired.append(value)
            continue
        apps = declared.get(str(value.get("type")))
        if apps is not None and len(apps) == 1 and value.get("target") not in apps:
            app = next(iter(apps))
            notes.append(f"command {value['type']}: target repaired to {app}")
            value = {**value, "target": app}
        repaired.append(value)
    return {**proposal, "commands": repaired}
