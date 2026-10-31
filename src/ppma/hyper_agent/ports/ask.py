"""The ``ask`` port: the one question shape the Epistemic Core v0 puts to an agent (spec §13).

Every Ingestor stage, the Commander, the exit check, trimming and missions call ``Agent.ask``
with an :class:`AskRequest` (task, instructions, labelled context, question, answer shape) and
get an :class:`AskAnswer` (text or JSON or a probability per option, plus provenance and usage).
Routing, retries, media handling, answer validation and repair, record/replay and cost
accounting all live behind this Protocol (spec §13.4): the Core never sees a prompt format, a
CLI flag or a model name.

Value types are frozen dataclasses, like ``ports/models.py``: the south side is structural
typing, not a published schema. Implementations live in ``ppma.hyper_agent.adapters.agents``.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from ppma.hyper_agent.ports.money import MoneyTerms
from ppma.hyper_agent.ports.types import ExecutionProgress, ModelProvenance, Usage


@dataclass(frozen=True, slots=True)
class ContextBlock:
    """One labelled block of context (``NOW``, ``SURFACE_EXTERNAL``, ``EVENT``, ...).

    ``content`` is JSON text unless ``media_type`` says ``text/plain``; blocks are rendered in
    the order the request lists them (the prompts doc's order).
    """

    label: str
    content: str
    media_type: str = "application/json"
    sensitivity: frozenset[str] | None = None
    """The sensitivity labels of what the block holds (ADR-0033); ``None``: not stamped."""


Role = Literal["user", "assistant"]
"""Who a ``HistoryMessage`` is from: the asker (``user``) or the agent (``assistant``)."""


@dataclass(frozen=True, slots=True)
class HistoryMessage:
    """One earlier message of a conversation the request replays (ADR-0041 point 9).

    An adapter that speaks in messages sends each one as its own message, in order, before the
    request's own (rendered) message, so a prefix cache that matches whole messages hits on them;
    one that takes a single prompt joins them into it. A message is replayed verbatim: one changed
    byte ends the cache hit at that message. ``sources`` names what the text was made from
    (copied-content provenance, #448); ``sensitivity`` its labels (ADR-0033), ``None``: not
    stamped, which counts as every sensitive label.
    """

    role: Role
    text: str
    sensitivity: frozenset[str] | None = None
    sources: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.role not in ("user", "assistant"):
            raise ValueError(f"HistoryMessage.role must be user or assistant, not {self.role!r}")


@dataclass(frozen=True, slots=True)
class Attachment:
    """A file travelling with the request (an image, a PDF, a text document; spec §13.3).

    Exactly one of ``data`` (inline bytes) and ``uri`` (a reference the agent can fetch) is set.
    """

    name: str
    mime_type: str
    data: bytes | None = None
    uri: str | None = None
    sensitivity: frozenset[str] | None = None
    """The sensitivity labels of the file (ADR-0033); ``None``: not stamped."""

    def __post_init__(self) -> None:
        if (self.data is None) == (self.uri is None):
            raise ValueError("Attachment requires exactly one of data or uri")


@dataclass(frozen=True, slots=True)
class TextShape:
    """The answer is free text."""


@dataclass(frozen=True, slots=True)
class JsonShape:
    """The answer is JSON matching ``schema`` (a JSON Schema, e.g. ``model_json_schema()``)."""

    schema: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class OptionsShape:
    """The answer names exactly one of ``options`` (the System-1 shape): >= 2, unique.

    ``abstain`` names the option that means "no choice" (#155): the engine declines instead of
    guessing, and the answer says so (``AskAnswer.abstained``). It is one of ``options``, so the
    closed set stays closed and a model cannot invent an extra label; the Core decides what an
    abstention means for its task (a rule, an escalation), never HyperAgent (ADR-0028 §7).
    """

    options: tuple[str, ...]
    abstain: str | None = None

    def __post_init__(self) -> None:
        if len(self.options) < 2:
            raise ValueError("OptionsShape.options must contain at least two options")
        if len(set(self.options)) != len(self.options):
            raise ValueError("OptionsShape.options must be unique")
        if self.abstain is not None and self.abstain not in self.options:
            raise ValueError("OptionsShape.abstain must be one of options")


AnswerShape = TextShape | JsonShape | OptionsShape


@dataclass(frozen=True, slots=True)
class ToolSpec:
    """A tool the agent may propose using (missions only): name, description, argument schema."""

    name: str
    description: str
    schema: Mapping[str, Any]


Effort = Literal["low", "medium", "high"]
"""How hard a reasoning engine should think before it answers (``AskBudget.effort``)."""

DEFAULT_ASK_SECONDS = 120.0
"""The per-ask wall limit when the deployment configures none (``--agent-timeout``, #564)."""


@dataclass(frozen=True, slots=True)
class AskBudget:
    """Limits for one ask: wall seconds, and tokens / cost / effort where the adapter can apply
    them.

    ``max_seconds`` is the one wall bound of the ask (spec §15). ``None`` leaves it to the
    deployment: the call policy applies ``DEFAULT_ASK_SECONDS``, or the longer limit
    ``--agent-timeout`` configures, so a slow model can be given more time without changing every
    task. A task that needs its own bound — a dispatch's envelope, the connection test — sets it
    and keeps it. ``max_tokens`` bounds the answer's output, a reasoning model's hidden reasoning
    included (#688): an answer cut off at it is re-asked once, shorter, and then fails as an
    ``AnswerShapeError``, so a cut answer is never applied. ``effort`` asks a reasoning engine to
    think less or more (``reasoning_effort``, Codex's ``model_reasoning_effort``, Claude Code's
    ``--effort``); ``None`` leaves the engine's own setting. An engine that takes neither
    ignores them.
    """

    max_seconds: float | None = None
    max_tokens: int | None = None
    max_cost_usd: float | None = None
    effort: Effort | None = None
    thinking: bool | None = None
    """Optional OpenAI-compatible thinking switch; None keeps the provider default (#857)."""


class LiveInputSource(Protocol):
    """The mailbox an ask reads while it runs: input that arrives after it was asked (#279).

    Missions puts a message here while the attempt runs (the content of
    ``hyper_agent.ports.harness.LiveInput``) and an engine that can keep its session's input
    open takes it with :meth:`take`, writes it into the running conversation and lets the model
    answer it. ``take`` waits until a message arrives and returns ``None`` once no more will:
    the ask is over. An adapter that cannot stream leaves the mailbox alone, and delivery to it
    is refused, so the caller keeps the input for the mission's next authorized turn
    (ADR-0044 §6.2).
    """

    async def take(self) -> str | None:
        """The next message for the running session, or ``None`` when the ask ended."""

    def close(self) -> None:
        """End the mailbox: nothing more is accepted and a waiting reader wakes to ``None``.

        The session's answer ends it, not the ask: a message accepted after the engine answered
        is one no turn of that session would ever run."""

    def taken(self) -> tuple[str, ...]:
        """What this mailbox has handed out so far, oldest first.

        A session that failed is asked again as a new one, and the input the failed session had
        already taken has to reach that one; what it left queued is still there to be read."""


@dataclass(frozen=True, slots=True)
class AskRequest:
    """One question to an agent.

    ``task`` is the routing key (``ingest.gate``, ``command.decide``, ``mission.run``, ...);
    ``instructions`` the shared preamble plus the task framing; ``question`` the specific ask;
    ``context`` the labelled blocks; ``shape`` what the answer must look like. ``history`` is an
    ordered conversation sent before the request's own message (ADR-0041 point 9); empty, the
    request is exactly what it was without it.
    """

    task: str
    instructions: str
    question: str
    shape: AnswerShape
    context: tuple[ContextBlock, ...] = ()
    attachments: tuple[Attachment, ...] = ()
    tools: tuple[ToolSpec, ...] = ()
    budget: AskBudget = AskBudget()
    deadline: datetime | None = None
    sensitivity: frozenset[str] | None = None
    """The union of the labels of everything that informed the request, instructions and
    question included (ADR-0028 decision 8, ADR-0033): the engine must be cleared for all of
    them. ``None``: not stamped, which counts as every sensitive label (``trust.request_labels``).
    """
    history: tuple[HistoryMessage, ...] = ()
    shape_in_instructions: bool = False
    """The caller has already put the shape instruction (``shape_instruction`` of ``shape``) in
    ``instructions``, so the rendered body closes with a short pointer to it instead of repeating
    it (ADR-0041 Amendment 1, #1009)."""
    space: str | None = None
    """The space this ask belongs to, when its caller has one (§20 A06, §18.3).

    A converse turn happens in one of the owner's spaces. This is routing metadata no adapter
    renders, and it is deliberately *not* part of the replay key (``ask_request_key``): folding a
    space into that key would invalidate every recorded answer for a fact the model never saw.
    ``None`` means the caller named none — a mission dispatch, a trim pass — which is stated rather
    than guessed.

    Nothing consumes this field any more. §18.3 asked the shadow store and its profile to keep one
    space's samples out of another's count, and §8.3.4 cancelled that comparison along with the
    store (#1767), so the samples it held, the profiles it fed and the sampling that filled it are
    gone. The field is kept because callers still state it and a replay key must not shift under a
    recorded answer, not because a reader remains."""
    money: MoneyTerms | None = None
    """The S2 ledger identity and ceilings this ask's paid attempts are admitted under (#157).

    ``None``: the ask is not S2 monetary work (System-1 asks have no money budget, ADR-0028 §5;
    replay, fake and uncapped asks spend nothing), and the engine edge reserves nothing. When it
    is set, every physical attempt is reserved before it is sent and settled afterwards."""
    correlation: str | None = None
    """The asker's own name for this question, opaque to HyperAgent (#160).

    The Core sets it where it knows which decision the answer belongs to. Nothing sends it to an
    engine and nothing routes on it; a shadow run carries it onto the record, so the outcome that
    later answers that decision can join the question (``ShadowLog.attach_outcomes``). A replayed
    or retried ask keeps it, so the join survives a re-run."""
    live: LiveInputSource | None = None
    """Input that arrives while the ask runs (#279, ADR-0029 decision 5).

    Set only for a mission attempt whose harness declared live input; ``None`` everywhere else,
    and then no message reaches the engine mid-ask. An adapter that cannot stream ignores it and
    the ask is exactly what it was without it."""
    progress: ExecutionProgress | None = field(default=None, compare=False, repr=False)
    """In-memory diagnostics only; never rendered or used as evidence of successful work.

    Excluded from equality, ``repr`` and the frozen dataclass's hash: it is mutable transport
    state, not part of the ask's identity (review F3)."""


@dataclass(frozen=True, slots=True)
class AskAnswer:
    """The agent's answer in the requested shape, with provenance (invariant 9) and usage.

    Exactly the field matching the request's shape is set: ``text`` for a ``TextShape``,
    ``json`` for a ``JsonShape`` (already validated against the schema), ``options`` (a
    probability per option) for an ``OptionsShape``. ``calibrated`` follows invariant 10: a
    model's own confidence is never calibrated. ``calls`` counts the model calls made (a re-ask
    after a shape failure is a second call). ``abstained`` is set when the engine chose the
    option ``OptionsShape.abstain`` names (#155): the probabilities still describe the answer,
    but the engine declined to decide, and the Core applies its own rule for that task.
    """

    text: str | None
    json: Any | None
    options: Mapping[str, float] | None
    calibrated: bool
    provenance: ModelProvenance
    usage: Usage
    calls: int = 1
    abstained: bool = False


class Agent(Protocol):
    """The agent port: ``name`` identifies the adapter; ``ask`` answers one request.

    An agent behind the trust check (``adapters.agents.trust``) refuses a request whose labels
    its engine is not cleared for with ``NotClearedError`` (permanent) before sending anything.
    Adapters raise ``TransientInferenceError`` for a failure worth retrying (timeout, 429, 5xx,
    a dropped connection) and ``PermanentInferenceError`` otherwise; an answer that still breaks
    its shape after the one re-ask raises ``AnswerShapeError`` (permanent).
    """

    @property
    def name(self) -> str: ...

    async def ask(self, request: AskRequest) -> AskAnswer: ...
