"""Agent-harness port (ARCHITECTURE.md §2, 03 Agent Module; ADR-0008).

The ``Harness`` runs a bounded, goal-oriented dispatch in an isolated sandbox and returns a staged
result. A ``DispatchResult`` is a PROPOSAL — it is never authoritative state and stays pending until
the Epistemic Core reviews it (AGENTS.md invariant 4: agents propose, never commit).
"""

import inspect
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol, cast

from ppma.hyper_agent.ports.ask import HistoryMessage
from ppma.hyper_agent.ports.types import ExecutionProgress, ModelProvenance, Usage


@dataclass(frozen=True, slots=True)
class Budget:
    """Spending limits for one dispatch run (wall clock, cost, tokens)."""

    max_wall_seconds: int
    max_cost_usd: float | None = None
    max_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class ContextItem:
    """Read-only context handed to the dispatch (a statement id or resource uri + content)."""

    ref: str
    content: str
    sensitivity: frozenset[str] | None = None
    """The sensitivity labels of the item (ADR-0033); ``None``: not stamped."""


@dataclass(frozen=True, slots=True)
class DispatchEnvelope:
    """Everything the harness needs to run one bounded dispatch (ARCHITECTURE.md §2, 03).

    ``tool_scope`` lists the tools the worker may use (empty = none); ``workspace`` is the only
    directory the harness may write to. ``deadline`` is timezone-aware UTC. ``instructions`` and
    ``answer_schema`` are the Core's framing and answer contract (ADR-0028 decision 4): the
    harness renders and enforces them, and owns neither.
    """

    dispatch_id: str
    goal: str
    completion_criteria: tuple[str, ...]
    context: tuple[ContextItem, ...]
    tool_scope: tuple[str, ...]
    budget: Budget
    deadline: datetime | None
    stop_conditions: tuple[str, ...]
    workspace: Path
    sensitivity: frozenset[str] | None = None
    """The union of the labels of everything the dispatch was decided on (ADR-0033): the
    harness's engine must be cleared for all of them; ``None`` counts as every sensitive one."""
    difficulty: str = "medium"
    """How hard the work is for an agent (``easy`` / ``medium`` / ``hard``), the Core's judgement
    (#855): HyperAgent picks the engine, model and effort by it. An unreadable value is
    ``medium``. Never names an engine or vendor."""
    transcript: tuple[HistoryMessage, ...] = ()
    """A Worker's checkpoint, replayed in order before the newest input (ADR-0041 points 2 and
    9): each message verbatim, with its own labels and sources. The mission receives it only
    through the envelope (invariant 4). Empty: a fresh mission, rendered as before."""
    preferred_engine: str | None = None
    """The engine identity the Worker's last mission ran on, copied from its partition (ADR-0041
    point 7): an opaque string the roster produced. The roster keeps that engine and model when
    it still qualifies, so a Worker's transcript keeps its cache; the Core never interprets it.
    ``None``: no Worker, or none has run yet."""
    preferred_trust_generation: int | None = None
    """The trust generation the Worker's partition recorded beside ``preferred_engine`` (ADR-0041
    point 7). It travels separately because it is not part of the engine's identity: the roster
    keeps the preference only when the generation is unchanged, and the Core compares it apart
    from the engine so a re-pin of the same engine reads as ``trust``, an engine switch as
    ``model`` (#1054). ``None``: no Worker, or none has run yet."""
    work: str | None = None
    """The Worker key this dispatch runs on — ``code://github/<owner>/<repo>/issues|pulls/<n>``,
    else ``entry:<id>`` — copied from the Core's request, as the envelope carries every other
    Core-decided value. The harness does not interpret it; the layer that prepares the workspace
    reads it to stage the work's owner-approved local checkout (#862). ``None``: no work key."""
    space: str = ""
    """The Space the Core granted this dispatch in, copied from its request (#157): the ledger
    keys one dispatch's money on it, so an attempt is charged to the Space and day whose ceiling
    admitted it. The harness never interprets it. Empty: the envelope was built outside the
    Core's dispatch path, and none of its paid attempts is reserved for."""
    instructions: str = ""
    """The Core's framing for this mission (prompts doc §8; ADR-0028 decision 4, #763): what the
    task is, that its answer is only a proposal, and what to report. A harness renders it as the
    ask's instructions and adds no task or domain text of its own; a harness may append a
    statement of its own sandbox or tools (``WorkspaceHarness`` adds the workspace rule). Empty:
    the Core supplied no framing, and a harness fails the dispatch closed rather than invent one."""
    progress: ExecutionProgress | None = field(default=None, compare=False, repr=False)
    """Worker-owned transport observations, shared with the harness for timeout diagnostics.

    Excluded from equality, ``repr`` and the frozen dataclass's hash: the value is mutable
    diagnostics, not part of the envelope's identity, and hashing it would make every
    ``DispatchEnvelope`` unhashable once a run attaches it (review F3)."""
    answer_schema: Mapping[str, Any] | None = None
    """The Core's JSON-schema answer contract for this mission (ADR-0028 decision 4, #763): the
    ``ports.mission.MissionAnswer`` shape, advertised to the engine so it answers in that shape.
    The harness parses the answer with the same shared model the schema is derived from, so the
    advertised contract and the validation cannot drift; a harness extends the schema only with a
    field of its own capability (``WorkspaceHarness`` adds ``artifacts``), never with task or
    domain text. ``None``: not supplied, so the harness uses the shared model's schema."""


class DispatchOutcome(StrEnum):
    """How a dispatch ended."""

    COMPLETED = "completed"
    FAILED = "failed"
    STOPPED = "stopped"
    BUDGET_EXCEEDED = "budget_exceeded"
    TIMED_OUT = "timed_out"


@dataclass(frozen=True, slots=True)
class Artifact:
    """A produced file. ``path`` is relative to the dispatch's workspace."""

    path: Path
    mime_type: str | None
    description: str


@dataclass(frozen=True, slots=True)
class DispatchResult:
    """A staged dispatch outcome — a PROPOSAL, not authoritative state (AGENTS.md invariant 4).

    ``proposed_delta`` is the state change the worker suggests; the Epistemic Core reviews it
    before anything is committed.
    """

    dispatch_id: str
    outcome: DispatchOutcome
    report: str
    evidence: tuple[str, ...]
    artifacts: tuple[Artifact, ...]
    log: str
    proposed_delta: Mapping[str, Any] | None
    usage: Usage
    provenance: ModelProvenance
    engine: str | None = None
    """The engine a roster harness chose and ran (``"<kind>[@<slot>][:<model>]"``, #855; the
    slot only where it is not the kind; effort and the trust generation are deliberately left
    out, so a difficulty change or a re-pin of the same engine is no engine change). ``None``
    when no choice was made — a roster names its fallback engine too (#1054). The provenance
    names the agent that answered."""
    model: str | None = None
    """The model the chosen engine ran (ADR-0041 point 7), the roster's half of the partition's
    engine-and-model reset test. ``None``: no choice, or the engine's own default."""
    trust_generation: int = 0
    """The chosen engine's trust generation (ADR-0041 point 7): the Core resets the Worker when
    it changes on the engine and model the Worker already held, since the new trust may not cover
    the transcript it holds; a different engine or model is a ``model`` reset first."""
    report_for_worker: str | None = None
    """What the mission did and found, at most about 200 words, for the next mission on the same
    work (ADR-0041 point 2): a proposal the Core reviews before it enters a Worker's transcript.
    Never raw tool output. ``None``: not given (an older result, or no answer)."""
    handoff_note: str | None = None
    """The facts and next steps the next mission on this work needs (ADR-0041 point 2): only a
    note the Core accepts replaces the Worker's. ``None``: not given."""
    handoff_applied: bool | None = None
    """Whether the earlier work the mission was given (a handoff note or a Worker's transcript)
    applied to its task; ``False`` is topic drift (ADR-0041 point 8). ``None``: none was given."""
    sent_input: str | None = None
    """The exact body the mission's request ended with (``NOW`` included): an agent that speaks
    in messages sends it as the last user message, so a Worker keeps it verbatim and the next
    mission's request extends this one (ADR-0041 Amendment 1, #1009); a single-prompt agent saw
    it as its prompt's body. ``None``: not known, or nothing was sent."""


class Harness(Protocol):
    """Runs one bounded dispatch in a sandbox.

    ``name`` identifies the harness (e.g. ``"claude_code"``, ``"fake"``).
    """

    @property
    def name(self) -> str: ...

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult: ...


@dataclass(frozen=True, slots=True)
class LiveInput:
    """One Core-authorized input for a dispatch that is already running (ADR-0029 point 5).

    ``delivery_key`` is Missions' stable at-least-once key ``(task_id, event_id, input_kind)``:
    a harness that already took this key must ignore the redelivery. ``content`` is the resolved
    text of the event, so a harness reads no PPMA state. ``sensitivity`` is the union of the
    event's labels, which the harness renders like its request's labels (ADR-0033); ``None``:
    not stamped.
    """

    delivery_key: tuple[str, str, str]
    content: str
    sensitivity: frozenset[str] | None = None


class LiveInputHarness(Protocol):
    """A harness that accepts input for a dispatch it is running, declared and never inferred.

    Missions reads ``supports_live_input`` before it declares the ``inject`` execution
    capability (ADR-0044 §6.5). ``deliver`` returns ``False`` when the dispatch is not running
    here or the engine could not take the message; Missions then keeps the input pending for
    the next Core-authorized turn (§6.2), and the redelivery carries the same ``delivery_key``.
    """

    @property
    def supports_live_input(self) -> bool: ...

    async def deliver(self, dispatch_id: str, message: LiveInput) -> bool: ...


def live_input_of(harness: object) -> LiveInputHarness | None:
    """``harness`` as a live-input channel, or ``None`` when it does not declare one.

    The declaration is a value the harness carries, not the presence of a ``deliver`` method:
    ADR-0044 §6.5 refuses to infer a capability from "it has a run()", and a harness that only
    runs must keep failing closed. ``True`` itself opts in: a declaration written as a method is
    a bound method, which is truthy whatever it would return, and reading that as consent would
    hand live input to an engine that never took it.
    """
    if getattr(harness, "supports_live_input", False) is not True:
        return None
    if not inspect.iscoroutinefunction(getattr(harness, "deliver", None)):
        return None
    return cast(LiveInputHarness, harness)
