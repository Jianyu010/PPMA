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
tool-using agent per dispatch, confined to the workspace (#164). Neither writes the mission's
framing or its answer shape: the Core supplies both on the envelope (ADR-0028 decision 4, #763),
and the harness renders them for its engine. Every result carries the request's rendered body as
``sent_input`` (``None`` when it is not exactly the body the agent was given, #1009): the text
the Core keeps on a Worker. A message-based agent sends it as the request's last user message, so
the next mission's request extends this one verbatim; an agent that takes one prompt saw it as
that prompt's body, so the Worker still keeps what it was asked.

A harness built with the owner's money policy (#157) stamps each request with the ledger terms of
its dispatch: the Space and Dispatch the Core named, under the Space/day and Dispatch ceilings.
The terms are money, not a budget hint — an ask that carries none is still refused before egress
on a capped live call, so a deployment without a ledger admits no capped mission.
"""

import copy
import json
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from typing import Any, ClassVar

from pydantic import ValidationError

from ppma.hyper_agent.adapters.agents._render import render_body, shape_text
from ppma.hyper_agent.adapters.harnesses._live import LiveChannel
from ppma.hyper_agent.ports import (
    Artifact,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    LiveInput,
    MissionAnswer,
    ModelProvenance,
    MoneyPolicy,
    MoneyTerms,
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


class MissionHarness:
    """Runs one dispatch as one ``mission.run`` ask of the agent ``_agent_for`` names."""

    answer_shape: ClassVar[type[MissionAnswer]] = MissionAnswer

    def __init__(
        self,
        *,
        clock: Callable[[], datetime],
        money: MoneyPolicy | None = None,
        live: bool = False,
    ) -> None:
        self._clock = clock
        self._money = money
        self._live = live
        self._channels: dict[str, LiveChannel] = {}

    @property
    def supports_live_input(self) -> bool:
        """Whether this harness declared that its engines take input while a dispatch runs.

        A declaration, never an inference (ADR-0044 §6.5): the deployment names it when it wires
        a harness whose engine can stream, and every other harness leaves it ``False``.
        """
        return self._live

    async def deliver(self, dispatch_id: str, message: LiveInput) -> bool:
        """Hand an authorized input to the dispatch that is running, if one is reading it."""
        channel = self._channels.get(dispatch_id)
        if channel is None:
            return False
        return channel.deliver(message.content)

    @property
    def name(self) -> str:
        """The harness id recorded in provenance."""
        raise NotImplementedError

    def _agent_for(self, envelope: DispatchEnvelope) -> Agent:
        raise NotImplementedError

    def _artifacts(self, parsed: MissionAnswer) -> tuple[Artifact, ...]:
        """The files the answer names; a harness with no workspace tools produces none."""
        return ()

    def _instructions(self, envelope: DispatchEnvelope) -> str:
        """The instructions this harness renders: the Core's framing, plus its own capability."""
        return envelope.instructions

    def _schema(self, envelope: DispatchEnvelope) -> dict[str, Any]:
        """The answer schema this harness advertises: a fresh copy the harness may extend.

        The Core's when the envelope carries one (ADR-0028 decision 4); otherwise the shared
        answer model's, which is the same contract for a caller that built the envelope itself.
        The copy is deep: a harness or engine adapter that adds or rewrites a field must not
        reach into the Core's module-level schema, which every later envelope also carries
        (#763 review F1).
        """
        if envelope.answer_schema is not None:
            return copy.deepcopy(dict(envelope.answer_schema))
        return self.answer_shape.model_json_schema()

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        """Ask for the mission report; preserve typed budget versus model failure outcomes."""
        if envelope.budget.max_wall_seconds <= 0:
            return self._failed(envelope, DispatchOutcome.TIMED_OUT, "dispatch budget is spent")
        if not envelope.instructions.strip():
            # The Core owns the framing (ADR-0028 decision 4); inventing one here is the
            # adapter-owned task text that change removed, so a mission without it fails.
            return self._failed(
                envelope,
                DispatchOutcome.FAILED,
                "the mission envelope carries no instructions (ADR-0028 decision 4)",
            )
        request = self._request(envelope)
        channel = self._open_channel(envelope)
        try:
            return await self._answered(envelope, request, channel)
        finally:
            self._close_channel(envelope.dispatch_id)

    async def _answered(
        self, envelope: DispatchEnvelope, request: AskRequest, channel: LiveChannel | None
    ) -> DispatchResult:
        """The ask, carrying this harness's live mailbox when it declared one."""
        if channel is not None:
            request = replace(request, live=channel)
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
                error=exc,
                sent_input=_if_sent(sent, exc),
            )
        except InferenceError as exc:
            return self._failed(
                envelope,
                DispatchOutcome.FAILED,
                f"{type(exc).__name__}: {exc}",
                error=exc,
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

    def _open_channel(self, envelope: DispatchEnvelope) -> LiveChannel | None:
        """The mailbox this dispatch's engine reads while it runs, when one was declared."""
        if not self._live:
            return None
        channel = LiveChannel()
        self._channels[envelope.dispatch_id] = channel
        return channel

    def _close_channel(self, dispatch_id: str) -> None:
        """Take the mailbox away: an input arriving now is refused, not queued to no one."""
        channel = self._channels.pop(dispatch_id, None)
        if channel is not None:
            channel.close()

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
        shape = JsonShape(schema=self._schema(envelope))
        instructions = self._instructions(envelope)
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
            progress=envelope.progress,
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
            money=self._terms(envelope),
        )

    def _terms(self, envelope: DispatchEnvelope) -> MoneyTerms | None:
        """The ledger terms this dispatch's paid attempts are admitted under (#157 B2).

        The Core's Space and Dispatch are the ledger's keys and the Core's own cap is the
        dispatch ceiling; ``None`` when the deployment configured no policy, or when the envelope
        names no Space to charge — the engine edge then reserves nothing, and a live adapter's
        unverified-cap refusal still stands rather than sending a cap nobody holds.
        """
        if self._money is None:
            return None
        return self._money.terms(
            space=envelope.space,
            dispatch_id=envelope.dispatch_id,
            dispatch_ceiling_usd=envelope.budget.max_cost_usd,
        )

    def _provenance(self, answer: AskAnswer | None) -> ModelProvenance:
        """Which agent answered; a failed dispatch names the harness and no model.

        A failure carries partial *usage* but no engine identity — ``InferenceError`` has no
        adapter or model field — so there is nothing here to name beyond this harness, and the
        result says ``model=None`` rather than implying an engine that answered nothing (#2115).
        The engine a dispatch actually chose is the roster's to record on the result
        (``DispatchResult.engine``/``.model``), which it does after this call returns.
        """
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
        *,
        error: InferenceError | None = None,
    ) -> DispatchResult:
        """A failed proposal, carrying what the engine reported before it failed (#2115).

        ``error`` is the typed failure the ask raised. Its usage is kept because the engine that
        was asked really did spend those tokens: dropping it (the behaviour this replaces) made a
        dispatch that burned five attempts inside its wall budget read as free to any per-dispatch
        accounting, while the money ledger, which settles at the engine edge, disagreed. ``None``
        on the error stays unknown — ``Usage()`` is the port's "nobody said", never a measured
        zero — and the log says which of the two the result is.
        """
        usage = _reported_usage(error, answer)
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=outcome,
            report="",
            evidence=(),
            artifacts=(),
            log=f"{log}{_usage_note(error)}",
            proposed_delta=None,
            usage=usage,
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


def _reported_usage(error: InferenceError | None, answer: AskAnswer | None) -> Usage:
    """What the engine reported before the ask failed, or the unknown ``Usage`` documents (#2115).

    The error's own figure wins because it is the one that covers the whole retried sequence: an
    adapter preserves what every attempt before the last one spent (``CallPolicyAgent`` folds it
    in, #2021), while ``answer`` is only ever the one reply that arrived. ``answer.usage`` is
    still the fallback for a failure raised *after* a good answer — the shape check that rejected
    it — where the reply really is what was spent.
    """
    if error is not None and error.usage is not None:
        return error.usage
    return answer.usage if answer is not None else Usage()


def _usage_note(error: InferenceError | None) -> str:
    """The log's own statement about the usage above, so "unknown" is never read as "free".

    A failure that never reached an engine (``error`` is ``None``: a spent wall budget, an
    envelope with no instructions; or one with ``calls == 0``: a trust refusal, an unverifiable
    cap, a preflight budget) reports nothing here, because nothing was asked and no figure is
    missing. One that did names either the tokens it reported or that it reported none.
    ``Usage()`` is the port's "nobody said", never a measured zero, so it takes the second
    sentence rather than reporting 0 input and 0 output tokens.
    """
    if error is None or error.calls == 0:
        return ""
    usage = error.usage
    if usage is None or usage == Usage():
        return "; the engine reported no usage for this failure"
    return (
        f"; the engine reported {usage.input_tokens} input and {usage.output_tokens} output "
        "tokens before the failure"
    )


class AskHarness(MissionHarness):
    """Runs one dispatch as one ``mission.run`` ask of the shared agent (no tools of its own)."""

    def __init__(
        self,
        agent: Agent,
        *,
        clock: Callable[[], datetime],
        money: MoneyPolicy | None = None,
        live: bool = False,
    ) -> None:
        super().__init__(clock=clock, money=money, live=live)
        self._agent = agent

    @property
    def name(self) -> str:
        """The harness id recorded in provenance."""
        return "ask"

    def _agent_for(self, envelope: DispatchEnvelope) -> Agent:
        return self._agent
