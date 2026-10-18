"""A ``Harness`` over the ``ask`` port: a mission is one ask with tools and a budget (spec §8.6).

``AskHarness`` keeps the Runtime ↔ Missions seam (``DispatchEnvelope`` → ``DispatchResult``) and
implements it with one ``mission.run`` ask (prompts doc §8). The answer is a proposal: the report,
its evidence and the commands or plan the mission suggests travel back in ``proposed_delta`` for
the Epistemic Core to review (invariant 4). Ordinary model/shape failures yield ``FAILED``;
a typed budget refusal yields ``BUDGET_EXCEEDED``. Transient model failures propagate to the
worker, which handles them as before. Nothing here executes a tool or writes a file: the
envelope's ``tool_scope`` (app commands) is shown as ``EFFECTS`` to propose, never as callable
``tools``, since an agent told it has tools it cannot call reports a finished task failed (#693).

``MissionHarness`` is the shared part (the request, the answer parsing, the result); a subclass
names the agent for an envelope. ``WorkspaceHarness`` (``workspace``) is the other one: a fresh
tool-using agent per dispatch, confined to the workspace (#164).
"""

import json
from collections.abc import Callable
from datetime import datetime
from typing import Any, ClassVar, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from ppma.hyper_agent.ports import (
    Artifact,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    ModelProvenance,
    Usage,
)
from ppma.hyper_agent.ports.ask import (
    Agent,
    AskAnswer,
    AskBudget,
    AskRequest,
    ContextBlock,
    JsonShape,
)
from ppma.hyper_agent.ports.errors import (
    BudgetExhaustedError,
    InferenceError,
    TransientInferenceError,
)
from ppma.hyper_agent.ports.tasks import Task

FRAMING = (
    "You are carrying out one task for PPMA. Work only toward the goal, with the context given "
    "and the tools allowed. You cannot change PPMA's memory or act on apps directly: anything "
    "you want done is a proposal PPMA will review.\n\n"
    "Report what you found and did, the evidence for it, and any commands or plan you propose. "
    "The app commands under EFFECTS are not functions you can call: to have one run, propose "
    "it under `proposed.commands` (`target` the app id, `type` the command name) and PPMA "
    "decides. Put what the goal asks you to produce (a brief, a draft, an answer) in "
    "`report` or in the proposed command's `args`.\n\n"
    'Answer `"completed"` when you produced what the goal asks for, even if delivering it '
    'needs a proposed command; `"failed"` only when you could not produce it. '
    "Answer only with JSON in the requested shape."
)
"""The mission framing (prompts doc §8); the Core's preamble is not needed for a mission."""


class ProposedCommand(BaseModel):
    """A command the mission proposes; PPMA's Commander decides whether it issues."""

    model_config = ConfigDict(extra="ignore")

    target: str
    type: str
    args: dict[str, Any] = Field(default_factory=dict)
    reason: str = ""


class ProposedPlan(BaseModel):
    """A plan the mission proposes (steps in the Commander's step format)."""

    model_config = ConfigDict(extra="ignore")

    ends: str | None = None
    steps: list[dict[str, Any]] = Field(default_factory=list)


class Proposed(BaseModel):
    """What the mission proposes PPMA should do."""

    model_config = ConfigDict(extra="ignore")

    commands: list[ProposedCommand] = Field(default_factory=list)
    plan: ProposedPlan | None = None


class MissionAnswer(BaseModel):
    """The answer shape of ``mission.run`` (prompts doc §8)."""

    model_config = ConfigDict(extra="ignore")

    outcome: Literal["completed", "failed", "stopped"]
    report: str = ""
    evidence: list[str] = Field(default_factory=list)
    proposed: Proposed = Field(default_factory=Proposed)


class MissionHarness:
    """Runs one dispatch as one ``mission.run`` ask of the agent ``_agent_for`` names."""

    answer_shape: ClassVar[type[MissionAnswer]] = MissionAnswer
    framing: ClassVar[str] = FRAMING

    def __init__(self, *, clock: Callable[[], datetime]) -> None:
        self._clock = clock

    @property
    def name(self) -> str:
        """The harness id recorded in provenance."""
        raise NotImplementedError

    def _agent_for(self, envelope: DispatchEnvelope) -> Agent:
        raise NotImplementedError

    def _artifacts(self, parsed: MissionAnswer) -> tuple[Artifact, ...]:
        """The files the answer names; a harness with no workspace tools produces none."""
        return ()

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        """Ask for the mission report; preserve typed budget versus model failure outcomes."""
        if envelope.budget.max_wall_seconds <= 0:
            return self._failed(envelope, DispatchOutcome.TIMED_OUT, "dispatch budget is spent")
        request = self._request(envelope)
        try:
            answer = await self._agent_for(envelope).ask(request)
        except TransientInferenceError:
            raise
        except BudgetExhaustedError as exc:
            return self._failed(
                envelope, DispatchOutcome.BUDGET_EXCEEDED, f"{type(exc).__name__}: {exc}"
            )
        except InferenceError as exc:
            return self._failed(envelope, DispatchOutcome.FAILED, f"{type(exc).__name__}: {exc}")
        try:
            parsed = self.answer_shape.model_validate(answer.json)
        except ValidationError as exc:
            return self._failed(
                envelope, DispatchOutcome.FAILED, f"mission answer did not fit: {exc}", answer
            )
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome(parsed.outcome),
            report=parsed.report,
            evidence=tuple(parsed.evidence),
            artifacts=self._artifacts(parsed),
            log="",
            proposed_delta=parsed.proposed.model_dump(mode="json"),
            usage=answer.usage,
            provenance=self._provenance(answer),
        )

    def _request(self, envelope: DispatchEnvelope) -> AskRequest:
        now = self._clock()
        context = [
            ContextBlock("NOW", json.dumps(now.isoformat()), sensitivity=envelope.sensitivity),
            ContextBlock("GOAL", json.dumps(envelope.goal), sensitivity=envelope.sensitivity),
            ContextBlock(
                "CONTEXT",
                json.dumps({item.ref: item.content for item in envelope.context}, sort_keys=True),
                sensitivity=envelope.sensitivity,
            ),
        ]
        if envelope.completion_criteria:
            context.append(
                ContextBlock(
                    "COMPLETION",
                    json.dumps(list(envelope.completion_criteria)),
                    sensitivity=envelope.sensitivity,
                )
            )
        if envelope.deadline is not None:
            context.append(
                ContextBlock(
                    "DEADLINE",
                    json.dumps(envelope.deadline.isoformat()),
                    sensitivity=envelope.sensitivity,
                )
            )
        if envelope.tool_scope:
            # App commands the mission may propose, never call (invariant 4, #693).
            context.append(
                ContextBlock(
                    "EFFECTS",
                    json.dumps(list(envelope.tool_scope)),
                    sensitivity=envelope.sensitivity,
                )
            )
        return AskRequest(
            task=Task.MISSION_RUN,
            instructions=self.framing,
            question="Carry out the goal and report.",
            shape=JsonShape(schema=self.answer_shape.model_json_schema()),
            context=tuple(context),
            budget=AskBudget(
                max_seconds=float(envelope.budget.max_wall_seconds),
                max_tokens=envelope.budget.max_tokens,
                max_cost_usd=envelope.budget.max_cost_usd,
            ),
            deadline=envelope.deadline,
            sensitivity=envelope.sensitivity,
        )

    def _provenance(self, answer: AskAnswer | None) -> ModelProvenance:
        if answer is None:
            return ModelProvenance(adapter=self.name, model=None, at=self._clock())
        return ModelProvenance(
            adapter=f"{self.name}:{answer.provenance.adapter}",
            model=answer.provenance.model,
            at=self._clock(),
            request_id=answer.provenance.request_id,
        )

    def _failed(
        self,
        envelope: DispatchEnvelope,
        outcome: DispatchOutcome,
        log: str,
        answer: AskAnswer | None = None,
    ) -> DispatchResult:
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=outcome,
            report="",
            evidence=(),
            artifacts=(),
            log=log,
            proposed_delta=None,
            usage=answer.usage if answer is not None else Usage(),
            provenance=self._provenance(answer),
        )


class AskHarness(MissionHarness):
    """Runs one dispatch as one ``mission.run`` ask of the shared agent (no tools of its own)."""

    def __init__(self, agent: Agent, *, clock: Callable[[], datetime]) -> None:
        super().__init__(clock=clock)
        self._agent = agent

    @property
    def name(self) -> str:
        """The harness id recorded in provenance."""
        return "ask"

    def _agent_for(self, envelope: DispatchEnvelope) -> Agent:
        return self._agent
