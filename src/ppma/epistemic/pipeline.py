"""Typed intake and action phases over committed memory (ADR-0016 through ADR-0019).

This optional collaborator is entered only by Deliberation.run. It proposes deltas; the
Epistemic Core remains the sole commit authority. Suite knowledge belongs in the injected
model adapters and guide data, rather than this domain-independent orchestration.
"""

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any

from ppma.epistemic._pipeline_intake import admitted_operations as admitted_operations
from ppma.epistemic._pipeline_intake import intake
from ppma.epistemic._pipeline_plans import ActionPlan as ActionPlan
from ppma.epistemic._pipeline_plans import IntakePlan as IntakePlan
from ppma.epistemic._pipeline_timers import expiry, scheduled
from ppma.epistemic.decisions import (
    ActivationDecision,
    BasisRef,
    CommandDraft,
    DecisionKind,
    Delta,
    DispatchRequest,
)
from ppma.epistemic.triggers import (
    COMMAND_EXPIRY,
    DispatchResultTrigger,
    EventTrigger,
    Profile,
    SurfaceChangedTrigger,
    TimerTrigger,
    Trigger,
)
from ppma.gateway.harness import Budget, ContextItem
from ppma.gateway.models import (
    ChatMessage,
    Decider,
    DecideRequest,
    Extractor,
    GenerateRequest,
    Generator,
)
from ppma.persistence.read import StateReader
from ppma_contracts.ids import new_ulid

ACTION_CURSOR = "surface/action_cursor"


class Pipeline:
    """Interpret events, maintain the surface, then review committed surface changes."""

    def __init__(
        self,
        state: StateReader,
        extractor: Extractor,
        generator: Generator,
        decider: Decider,
        *,
        clock: Callable[[], datetime],
        suite_guide: str = "",
        ids: Callable[[], str] = new_ulid,
        guide_path: str = "config",
    ) -> None:
        self._state = state
        self._extractor = extractor
        self._generator = generator
        self._decider = decider
        self._clock = clock
        self._guide = suite_guide
        self._guide_path = guide_path
        self._ids = ids

    async def _context(self, space: str) -> dict[str, Any]:
        records = await self._state.list(space)
        manifests = await self._state.list("_ppma", prefix="apps/")
        return {
            "memory": [dict(r.value) for r in records if r.key.startswith("memory/items/")],
            "hubs": [dict(r.value) for r in records if r.key.startswith("surface/hubs/")],
            "state_records": [
                {"key": r.key, "value": dict(r.value), "version": r.version}
                for r in records
                if r.key.startswith(("commands/", "dispatches/", "scheduler/", "calibration/"))
            ],
            "manifests": [dict(r.value) for r in manifests],
            "trigger": (
                dict(record.value)
                if (record := await self._state.get(space, "intake/latest_event")) is not None
                else {"kind": "surface"}
            ),
            "guide": self._guide,
            "clock": self._clock().isoformat(),
        }

    async def run(self, trigger: Trigger, profile: Profile) -> ActivationDecision | None:
        """Return a phase proposal, or defer contract lifecycle handling to Deliberation."""
        del profile
        if isinstance(trigger, DispatchResultTrigger):
            from ppma.epistemic._pipeline_dispatch import review_dispatch

            return await review_dispatch(
                self._state, trigger, self._decider, self._clock, self._ids
            )
        if isinstance(trigger, SurfaceChangedTrigger):
            return await self._action(trigger)
        if isinstance(trigger, EventTrigger) and trigger.message.type != "policy.changed":
            return await self._intake(trigger)
        if isinstance(trigger, TimerTrigger) and trigger.payload.get("kind") == COMMAND_EXPIRY:
            return await self._expire(trigger)
        if isinstance(trigger, TimerTrigger) and trigger.payload.get("timer_key"):
            return await self._timer(trigger)
        return None

    async def _intake(self, trigger: EventTrigger) -> ActivationDecision:
        version = await self._state.version(trigger.space)
        return await intake(
            self._extractor,
            self._clock,
            self._ids,
            self._guide,
            self._guide_path,
            await self._context(trigger.space),
            trigger,
            version,
        )

    async def _action(self, trigger: SurfaceChangedTrigger) -> ActivationDecision:
        decision_id = self._ids()
        version = await self._state.version(trigger.space)
        cursor = await self._state.get(trigger.space, ACTION_CURSOR)
        if cursor is not None and int(cursor.value["version"]) >= trigger.version:
            return ActivationDecision(decision_id, DecisionKind.NOOP, "Surface already reviewed")
        context = await self._context(trigger.space)
        context["diff"] = list(trigger.diff)
        generation = await self._generator.generate(
            GenerateRequest(
                messages=(ChatMessage("user", json.dumps(context)),), task="surface.action"
            )
        )
        plan = (
            await self._extractor.extract(generation.text, ActionPlan, task="surface.action_plan")
        ).value
        commands: list[CommandDraft] = []
        for candidate in plan.commands:
            choice = await self._decider.decide(
                DecideRequest(
                    state=json.dumps({**context, "candidate": candidate.model_dump(mode="json")}),
                    question="Is this command correct as issued?",
                    options=("issue", "withhold"),
                    task="surface.command",
                )
            )
            if choice.value != "issue":
                continue
            probability = choice.probabilities.get("issue")
            if probability is None or not 0 <= probability <= 1:
                raise ValueError("Command correctness probability missing or invalid")
            commands.append(
                CommandDraft(
                    candidate.target,
                    candidate.type,
                    candidate.args,
                    probability,
                    choice.calibrated,
                    candidate.rationale,
                    candidate.expires_at,
                    candidate.hub_id,
                    candidate.effect_key,
                )
            )
        deltas = (
            Delta(ACTION_CURSOR, {"version": version, "at": self._clock().isoformat()}),
            *(
                Delta(
                    f"scheduler/timers/{timer.timer_id}",
                    {
                        "timer_id": timer.timer_id,
                        "due_at": timer.due_at.isoformat(),
                        "status": "pending",
                        "payload": {**timer.payload, "kind": "hub_action", "hub_id": timer.hub_id},
                    },
                )
                for timer in plan.timers
            ),
        )
        basis = (
            *tuple(BasisRef("state", key) for key in trigger.diff),
            BasisRef(
                "model",
                generation.provenance.adapter,
                generation.provenance.request_id or generation.provenance.model,
            ),
        )
        if commands:
            return ActivationDecision(
                decision_id,
                DecisionKind.ISSUE_COMMAND,
                plan.rationale,
                basis=basis,
                deltas=deltas,
                commands=tuple(commands),
                expected_version=version,
            )
        if plan.dispatch:
            proposal = plan.dispatch
            dispatch = DispatchRequest(
                proposal.title,
                proposal.goal,
                tuple(proposal.completion_criteria),
                tuple(ContextItem(item.ref, item.content) for item in proposal.context),
                Budget(proposal.max_wall_seconds),
                tuple(proposal.tool_scope),
                tuple(proposal.stop_conditions),
                proposal.deadline,
                proposal.return_to,
                proposal.effect_key,
                proposal.hub_id,
            )
            return ActivationDecision(
                decision_id,
                DecisionKind.DISPATCH,
                plan.rationale,
                basis=basis,
                deltas=deltas,
                dispatch=dispatch,
                expected_version=version,
            )
        return ActivationDecision(
            decision_id,
            DecisionKind.UPDATE_STATE,
            plan.rationale,
            basis=basis,
            deltas=deltas,
            expected_version=version,
        )

    async def _timer(self, trigger: TimerTrigger) -> ActivationDecision:
        return await scheduled(self._state, trigger, self._ids)

    async def _expire(self, trigger: TimerTrigger) -> ActivationDecision:
        return await expiry(self._state, trigger, self._ids)
