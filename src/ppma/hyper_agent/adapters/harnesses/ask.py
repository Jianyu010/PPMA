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
tool-using agent per dispatch, confined to the workspace (#164). Every result carries the
request's rendered body as ``sent_input`` (``None`` when it is not exactly the body the agent
was given, #1009): the text the Core keeps on a Worker. A message-based agent sends it as the
request's last user message, so the next mission's request extends this one verbatim; an agent
that takes one prompt saw it as that prompt's body, so the Worker still keeps what it was asked.
"""

import json
from collections.abc import Callable
from datetime import datetime
from typing import Annotated, Any, ClassVar, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationError,
    WithJsonSchema,
    field_validator,
)

from ppma.hyper_agent.adapters.agents._render import render_body, shape_text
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
    'needs a proposed command; `"failed"` only when you could not produce it.\n\n'
    "For the next task on this same work, write `report_for_worker`: what you did and found, in "
    "at most 200 words, never raw tool output; and `handoff_note`: the facts and next steps it "
    "will need, in at most 200 words. Set `handoff_applied` to `true` if the earlier work you "
    "were given (a handoff note or earlier messages on this work) applied to this task, `false` "
    "if it did not, and `null` if you were given none. PPMA reviews all three.\n\n"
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


_LOOSE_FLAG = {
    "anyOf": [{"type": "boolean"}, {"type": "null"}, {"type": "string"}],
    "description": "true, false or null",
}
"""``handoff_applied``'s advertised schema: a judged flag the model may write as text (#914 F1)."""


class MissionAnswer(BaseModel):
    """The answer shape of ``mission.run`` (prompts doc §8)."""

    model_config = ConfigDict(extra="ignore")

    outcome: Literal["completed", "failed", "stopped"]
    report: str = ""
    evidence: list[str] = Field(default_factory=list)
    proposed: Proposed = Field(default_factory=Proposed)
    report_for_worker: str | None = None
    handoff_note: str | None = None
    handoff_applied: Annotated[bool | None, WithJsonSchema(_LOOSE_FLAG)] = None

    # The Worker fields never fail an answer: an unreadable value reads as not given (#914 F1).
    # The schema the agent checks against takes a string for the flag too ("null", "unknown").
    @field_validator("report_for_worker", "handoff_note", mode="before")
    @classmethod
    def _text_or_none(cls, value: Any) -> str | None:
        return value if isinstance(value, str) else None

    @field_validator("handoff_applied", mode="before")
    @classmethod
    def _flag_or_none(cls, value: Any) -> bool | None:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            return {"true": True, "false": False}.get(value.strip().lower())
        return None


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
        sent = _sent_input(request)
        try:
            answer = await self._agent_for(envelope).ask(request)
        except TransientInferenceError:
            raise
        except BudgetExhaustedError as exc:
            return self._failed(
                envelope,
                DispatchOutcome.BUDGET_EXCEEDED,
                f"{type(exc).__name__}: {exc}",
                sent_input=_if_sent(sent, exc),
            )
        except InferenceError as exc:
            return self._failed(
                envelope,
                DispatchOutcome.FAILED,
                f"{type(exc).__name__}: {exc}",
                sent_input=_if_sent(sent, exc),
            )
        try:
            parsed = self.answer_shape.model_validate(answer.json)
        except ValidationError as exc:
            return self._failed(
                envelope,
                DispatchOutcome.FAILED,
                f"mission answer did not fit: {exc}",
                answer,
                sent_input=sent,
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
            report_for_worker=_text(parsed.report_for_worker),
            handoff_note=_text(parsed.handoff_note),
            handoff_applied=parsed.handoff_applied,
            sent_input=sent,
        )

    def _request(self, envelope: DispatchEnvelope) -> AskRequest:
        """The ``mission.run`` ask. Without a transcript it is the fresh mission's request.

        With one (ADR-0041 point 9) the stable parts come first, so a prefix cache that matches
        whole messages hits on them: the framing, the effects and the answer schema in the
        instructions, then each transcript message as its own history message, then the newest
        input with ``NOW`` last. The schema is identical for every mission, so with a transcript
        it rides in the instructions and the body closes with a pointer to it (#1009): the kept
        input is only the mission's own sections.
        """
        labels = envelope.sensitivity
        now = ContextBlock("NOW", json.dumps(self._clock().isoformat()), sensitivity=labels)
        effects = (
            # App commands the mission may propose, never call (invariant 4, #693).
            ContextBlock("EFFECTS", json.dumps(list(envelope.tool_scope)), sensitivity=labels)
            if envelope.tool_scope
            else None
        )
        context = [
            ContextBlock("GOAL", json.dumps(envelope.goal), sensitivity=labels),
            ContextBlock(
                "CONTEXT",
                json.dumps({item.ref: item.content for item in envelope.context}, sort_keys=True),
                sensitivity=labels,
            ),
        ]
        if envelope.completion_criteria:
            context.append(
                ContextBlock(
                    "COMPLETION", json.dumps(list(envelope.completion_criteria)), sensitivity=labels
                )
            )
        if envelope.stop_conditions:
            # Advisory text for the model, never a kill switch: the deadline and the budget
            # below are the stop controls HyperAgent actually enforces (#763).
            context.append(
                ContextBlock("STOP", json.dumps(list(envelope.stop_conditions)), sensitivity=labels)
            )
        if envelope.deadline is not None:
            context.append(
                ContextBlock(
                    "DEADLINE", json.dumps(envelope.deadline.isoformat()), sensitivity=labels
                )
            )
        shape = JsonShape(schema=self.answer_shape.model_json_schema())
        instructions = self.framing
        if envelope.transcript:
            if effects is not None:
                instructions = f"{instructions}\n\n### {effects.label}\n{effects.content}"
            instructions = f"{instructions}\n\n{shape_text(shape)}"
            context.append(now)
        else:
            context.insert(0, now)
            if effects is not None:
                context.append(effects)
        return AskRequest(
            task=Task.MISSION_RUN,
            instructions=instructions,
            question="Carry out the goal and report.",
            shape=shape,
            context=tuple(context),
            budget=AskBudget(
                max_seconds=float(envelope.budget.max_wall_seconds),
                max_tokens=envelope.budget.max_tokens,
                max_cost_usd=envelope.budget.max_cost_usd,
            ),
            deadline=envelope.deadline,
            history=envelope.transcript,
            sensitivity=labels,
            shape_in_instructions=bool(envelope.transcript),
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
        sent_input: str | None = None,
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
            sent_input=sent_input,
        )


HANDOFF_WORDS = 200
"""The most words a ``report_for_worker`` or ``handoff_note`` keeps (ADR-0041 point 2): a
Worker replays them into every later mission on its work, so the bound is enforced (#914 F2)."""
HANDOFF_CHARS = 2000
"""The most characters either keeps: a whitespace-free run (minified JSON, a blob) is one
"word", so words alone do not bound the size (#945 F3)."""


def _text(value: str | None) -> str | None:
    """A field's text cut to ``HANDOFF_WORDS`` words and ``HANDOFF_CHARS`` characters, or
    ``None`` when the mission left it empty."""
    words = (value or "").split()
    text = (value or "").strip()
    cut = False
    if len(words) > HANDOFF_WORDS:
        text, cut = " ".join(words[:HANDOFF_WORDS]), True
    if len(text) > HANDOFF_CHARS:
        text, cut = text[:HANDOFF_CHARS], True
    if cut:
        return f"{text} …"
    return text or None


def _sent_input(request: AskRequest) -> str | None:
    """The body the request ends with, when that is exactly the body every agent renders for it
    (no attachments, whose rendering depends on the agent; #1009): a message-based agent's last
    user message, a single-prompt agent's closing section. Otherwise ``None``: not known."""
    return None if request.attachments else render_body(request)


def _if_sent(sent: str | None, error: InferenceError) -> str | None:
    """``sent`` when the failed ask reached the engine; ``None`` for a refusal made before
    anything was sent (a trust refusal, a budget preflight: ``calls == 0``), since a body the
    engine never saw has no request to extend (#1009, #1020 F1)."""
    return sent if error.calls > 0 else None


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
