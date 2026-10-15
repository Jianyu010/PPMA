"""Deliberation — the single reasoning core (ADR-0009, ARCHITECTURE.md §2, 02).

For the fake profile this is a deterministic rule set (docs/plans/2026-10-09-phase2-fake-backend.md
decision 5). It reads state only through ``StateReader``, proposes ``Delta``s with ``records``
builders, and reviews dispatch proposals through the ``Gate`` before returning one typed
``ActivationDecision``. It never writes state and never calls ``decide``: System-1 triage happens
earlier, in the Runtime router.
"""

import json
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import replace
from typing import Any, Protocol, cast

import ppma_contracts.standard as standard
from ppma.core import records
from ppma.core.decisions import (
    ActivationDecision,
    BasisRef,
    CommandDraft,
    DecisionKind,
    Delta,
    DispatchRequest,
)
from ppma.core.gate import Gate
from ppma.core.triggers import (
    COMMAND_EXPIRY,
    DispatchResultTrigger,
    EventTrigger,
    Profile,
    SurfaceChangedTrigger,
    TimerTrigger,
    Trigger,
    UserMessageTrigger,
)
from ppma.hyper_agent.ports import ChatMessage, GenerateRequest, Generator
from ppma.hyper_agent.ports.calls import ModelCall, observe_calls
from ppma.hyper_agent.ports.harness import Budget, DispatchResult
from ppma.storage.ports.read import StateReader
from ppma_contracts.converse import ConverseRequest
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.envelope import Message
from ppma_contracts.ids import new_ulid
from ppma_contracts.memory import ABOUT_ME, StatementOrigin
from ppma_contracts.standard import (
    CommandOutcomePayload,
    PolicyChangedPayload,
    UiDeliverBriefArgs,
    UiNotifyArgs,
    UserCorrectionPayload,
    UserRequestPayload,
)

_EVENT = "event"
_DISPATCH = "dispatch"
_TIMER = "timer"
_CONVERSE = "converse"


class ReasoningPipeline(Protocol):
    """Optional intake/action collaborator, entered only through Deliberation.run."""

    async def run(self, trigger: Trigger, profile: Profile) -> ActivationDecision | None:
        """Propose a phase, or defer to the existing contract lifecycle handlers."""
        ...


class Deliberation:
    """The single reasoning entry point; returns one ``ActivationDecision`` per trigger."""

    def __init__(
        self,
        generator: Generator,
        state: StateReader,
        gate: Gate,
        *,
        ids: Callable[[], str] = new_ulid,
        pipeline: ReasoningPipeline | None = None,
    ) -> None:
        self._generator = generator
        self._state = state
        self._gate = gate
        self._ids = ids
        self._pipeline = pipeline

    async def run(
        self,
        trigger: Trigger,
        profile: Profile,
        *,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> ActivationDecision:
        calls: list[ModelCall] = []
        with observe_calls(calls.append):
            decision = await self._run(trigger, profile, on_delta=on_delta)
        if isinstance(trigger, DispatchResultTrigger) and trigger.result.usage.calls:
            # The harness ran earlier in a Runtime child task; persist its accounted usage with
            # the result review without emitting it again to the live accounting observers.
            source = trigger.result.provenance
            calls.insert(
                0,
                ModelCall(
                    "dispatch.run",
                    trigger.result.usage,
                    source.model,
                    source.request_id,
                    status=trigger.result.outcome.value,
                    replay=source.adapter.startswith("replay:"),
                ),
            )
        if not calls:
            return decision
        return replace(
            decision,
            basis=(
                *decision.basis,
                *(
                    BasisRef("model_usage", call.task, json.dumps(call.render(), sort_keys=True))
                    for call in calls
                ),
            ),
        )

    async def _run(
        self,
        trigger: Trigger,
        profile: Profile,
        *,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> ActivationDecision:
        if self._pipeline is not None:
            proposal = await self._pipeline.run(trigger, profile)
            if proposal is not None:
                return proposal
        decision_id = self._ids()
        match trigger:
            case EventTrigger(message=message):
                return await self._handle_event(message, decision_id)
            case UserMessageTrigger(turn_id=turn_id, request=request):
                return await self._handle_converse(request, turn_id, decision_id, profile, on_delta)
            case TimerTrigger(space=space, timer_id=timer_id, payload=payload):
                return await self._handle_timer(space, timer_id, payload, decision_id)
            case DispatchResultTrigger(
                space=space, dispatch_id=dispatch_id, decision_id=trigger_decision_id, result=result
            ):
                return await self._handle_dispatch_result(
                    space, dispatch_id, result, trigger_decision_id, decision_id
                )
            case SurfaceChangedTrigger():
                return ActivationDecision(
                    decision_id=decision_id,
                    kind=DecisionKind.NOOP,
                    rationale="No surface action pipeline configured",
                )

    async def _handle_timer(
        self, space: str, timer_id: str, payload: Mapping[str, Any], decision_id: str
    ) -> ActivationDecision:
        if payload.get("kind") != COMMAND_EXPIRY:
            return ActivationDecision(
                decision_id=decision_id,
                kind=DecisionKind.NOOP,
                rationale="timer has no rule in v0",
                basis=(BasisRef(kind=_TIMER, ref=timer_id),),
            )
        command_id = str(payload["command_id"])
        label = await self._state.get(space, records.label_key(command_id))
        if label is not None:
            return ActivationDecision(
                decision_id=decision_id,
                kind=DecisionKind.NOOP,
                rationale="outcome already recorded",
                basis=(BasisRef(kind=_TIMER, ref=timer_id),),
            )
        return ActivationDecision(
            decision_id=decision_id,
            kind=DecisionKind.UPDATE_STATE,
            rationale="App silence: no outcome by the command's deadline",
            basis=(BasisRef(kind=_TIMER, ref=timer_id),),
            deltas=(
                records.label_delta(command_id, status="no_outcome", path="none", outcome_id=""),
            ),
        )

    async def _handle_event(self, message: Message, decision_id: str) -> ActivationDecision:
        basis = (BasisRef(kind=_EVENT, ref=message.id),)
        match message.type:
            case standard.USER_CORRECTION:
                correction = cast(UserCorrectionPayload, standard.parse_payload(message))
                statement_id = correction.statement_id or self._ids()
                return ActivationDecision(
                    decision_id=decision_id,
                    kind=DecisionKind.UPDATE_STATE,
                    rationale="User correction accepted (user authority)",
                    basis=basis,
                    deltas=(
                        records.statement_delta(
                            ABOUT_ME,
                            statement_id,
                            text=correction.text,
                            origin=StatementOrigin.USER,
                            confidence=1.0,
                        ),
                    ),
                )
            case standard.USER_REQUEST:
                request = cast(UserRequestPayload, standard.parse_payload(message))
                text = request.text
                if text.lower().startswith("explore:"):
                    topic = text[len("explore:") :].strip()
                    return ActivationDecision(
                        decision_id=decision_id,
                        kind=DecisionKind.DISPATCH,
                        rationale="Explore request",
                        basis=basis,
                        dispatch=DispatchRequest(
                            title=f"Explore: {topic[:60]}",
                            goal=topic,
                            completion_criteria=("A markdown brief summarizing what was found",),
                            context=(),
                            budget=Budget(max_wall_seconds=300),
                        ),
                    )
                generation = await self._generator.generate(
                    GenerateRequest(messages=(ChatMessage("user", text),), task="ack.request")
                )
                args = UiNotifyArgs(title="Request received", body=generation.text).model_dump(
                    mode="json"
                )
                return ActivationDecision(
                    decision_id=decision_id,
                    kind=DecisionKind.ISSUE_COMMAND,
                    rationale="Acknowledge the user's request",
                    basis=basis,
                    commands=(
                        CommandDraft(
                            target=message.source.app,
                            type=standard.UI_NOTIFY,
                            args=args,
                            confidence=0.95,
                            calibrated=False,
                            rationale="Acknowledge the user's request",
                        ),
                    ),
                )
            case standard.COMMAND_OUTCOME:
                outcome = cast(CommandOutcomePayload, standard.parse_payload(message))
                if message.causation_id is None:
                    return ActivationDecision(
                        decision_id=decision_id,
                        kind=DecisionKind.NOOP,
                        rationale="outcome without causation_id",
                        basis=basis,
                    )
                return ActivationDecision(
                    decision_id=decision_id,
                    kind=DecisionKind.UPDATE_STATE,
                    rationale="Recorded command outcome as calibration label",
                    basis=basis,
                    deltas=(
                        records.label_delta(
                            message.causation_id,
                            status=outcome.status.value,
                            path=outcome.path.value,
                            outcome_id=message.id,
                        ),
                    ),
                )
            case standard.POLICY_CHANGED:
                policy = cast(PolicyChangedPayload, standard.parse_payload(message))
                return ActivationDecision(
                    decision_id=decision_id,
                    kind=DecisionKind.UPDATE_STATE,
                    rationale="User edited an execution-policy entry",
                    basis=basis,
                    deltas=(
                        Delta(
                            key=records.policy_key(message.source.app, policy.tool),
                            value={**policy.model_dump(), "origin": "user"},
                        ),
                    ),
                )
            case _:
                return ActivationDecision(
                    decision_id=decision_id,
                    kind=DecisionKind.NOOP,
                    rationale=f"No rule for {message.type} in the fake profile",
                    basis=basis,
                )

    async def _handle_converse(
        self,
        request: ConverseRequest,
        turn_id: str,
        decision_id: str,
        profile: Profile,
        on_delta: Callable[[str], Awaitable[None]] | None,
    ) -> ActivationDecision:
        generate_request = GenerateRequest(
            messages=(ChatMessage("user", request.text),), task="converse.reply"
        )
        if profile.stream and on_delta is not None:
            chunks: list[str] = []
            async for chunk in self._generator.stream(generate_request):
                chunks.append(chunk)
                await on_delta(chunk)
            reply = "".join(chunks)
        else:
            reply = (await self._generator.generate(generate_request)).text
        return ActivationDecision(
            decision_id=decision_id,
            kind=DecisionKind.NOOP,
            rationale="Answered in conversation",
            basis=(BasisRef(kind=_CONVERSE, ref=turn_id),),
            reply=reply,
        )

    async def _handle_dispatch_result(
        self,
        space: str,
        dispatch_id: str,
        result: DispatchResult,
        trigger_decision_id: str,
        decision_id: str,
    ) -> ActivationDecision:
        record = await self._state.get(space, records.dispatch_key(dispatch_id))
        if record is None:
            return ActivationDecision(
                decision_id=decision_id,
                kind=DecisionKind.NOOP,
                rationale="unknown dispatch",
                basis=(BasisRef(kind=_DISPATCH, ref=dispatch_id),),
            )
        if result.dispatch_id != dispatch_id or trigger_decision_id != str(
            record.value["decision_id"]
        ):
            return ActivationDecision(
                decision_id=decision_id,
                kind=DecisionKind.NOOP,
                rationale="dispatch result does not match dispatch record",
                basis=(BasisRef(kind=_DISPATCH, ref=dispatch_id),),
            )
        title = str(record.value["title"])
        requested_by = str(record.value["requested_by"])
        start_decision = str(record.value["decision_id"])
        reasons = self._gate.review_dispatch(result)
        if reasons:
            return ActivationDecision(
                decision_id=decision_id,
                kind=DecisionKind.UPDATE_STATE,
                rationale="Rejected dispatch result",
                basis=(BasisRef(kind=_DISPATCH, ref=dispatch_id),),
                deltas=(
                    records.dispatch_delta(
                        dispatch_id,
                        title=title,
                        status=DispatchStatus.FAILED,
                        decision_id=start_decision,
                        requested_by=requested_by,
                        correlation_id=record.value.get("correlation_id"),
                        progress=record.value.get("progress"),
                        summary="; ".join(reasons),
                        created_at=record.value.get("created_at"),
                    ),
                ),
            )
        summary = result.report.split("\n", 1)[0]
        return ActivationDecision(
            decision_id=decision_id,
            kind=DecisionKind.ISSUE_COMMAND,
            rationale="Deliver the accepted dispatch report",
            basis=(BasisRef(kind=_DISPATCH, ref=dispatch_id),),
            commands=(
                CommandDraft(
                    target=requested_by,
                    type=standard.UI_DELIVER_BRIEF,
                    args=UiDeliverBriefArgs(title=title, body_markdown=result.report).model_dump(
                        mode="json"
                    ),
                    confidence=0.9,
                    calibrated=False,
                    rationale="Deliver the accepted dispatch report",
                ),
            ),
            deltas=(
                records.dispatch_delta(
                    dispatch_id,
                    title=title,
                    status=DispatchStatus.COMPLETED,
                    decision_id=start_decision,
                    requested_by=requested_by,
                    correlation_id=record.value.get("correlation_id"),
                    progress=1.0,
                    summary=summary,
                    created_at=record.value.get("created_at"),
                ),
            ),
        )
