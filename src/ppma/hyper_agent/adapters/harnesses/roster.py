"""The dispatch roster harness: one checked-in engine per dispatch, chosen by difficulty (#855).

HyperAgent owns the choice (ADR-0028): the Core judges how hard the work is
(``DispatchEnvelope.difficulty``) and never names an engine, model or vendor. ``choose`` picks
among the source's candidates — detected CLIs and configured ``openai`` slots, each one the
owner checked in — by difficulty, workspace capability and trust (``EngineTrust``; the existing
check, never reimplemented here). ``RosterHarness`` then runs the dispatch on the chosen engine:
a workspace-capable CLI in the mission's workspace (Claude Code through the same tool-using
agent ``wiring.mission_harness`` builds, codex and opencode as a ``CliAgent`` under the mission
sandbox, both injected by bootstrap), an ``openai`` slot as one ``mission.run`` ask of its own
agent. With no candidate the fallback harness (today's ``AskHarness`` over the main agent)
answers, so a roster with nothing checked in changes nothing.

The engine that ran is recorded on the result (``engine``), and the provenance names the agent
that answered.
"""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from pathlib import Path
from typing import Protocol, cast

from ppma.hyper_agent.adapters.agents._media import FileResolver
from ppma.hyper_agent.adapters.agents._sandbox import Sandboxer
from ppma.hyper_agent.adapters.agents.cli_agents import CliAgent, CliKind
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.adapters.harnesses.ask import AskHarness
from ppma.hyper_agent.adapters.harnesses.workspace import WorkspaceHarness
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest, Effort
from ppma.hyper_agent.ports.harness import DispatchEnvelope, DispatchResult, Harness
from ppma.hyper_agent.ports.trust import SENSITIVE, EngineTrust

CLI_KINDS = ("claude-code", "codex", "opencode")
"""The CLI kinds the roster may run; their ids are the kind names themselves."""

_EFFORT: dict[str, Effort] = {"easy": "low", "medium": "medium", "hard": "high"}
"""The reasoning effort each difficulty asks of the chosen engine (#688)."""

_CLI_ORDER = {
    "hard": ("claude-code", "codex", "opencode"),
    "medium": ("claude-code", "codex", "opencode"),
    "easy": ("opencode", "codex", "claude-code"),
}
"""Which CLI a difficulty prefers; an ``openai`` slot is always tried after every CLI."""

_CLAUDE_MODELS = {"easy": "haiku", "medium": "sonnet", "hard": "opus"}
"""The model aliases a difficulty picks for Claude Code missions."""

_EASY_MODELS = ("flash", "mini", "lite", "haiku", "small")
_HARD_MODELS = ("pro", "max", "opus", "plus", "large")
"""Name fragments an easy (small) or hard (large) opencode model is preferred by."""


@dataclass(frozen=True, slots=True)
class Candidate:
    """One dispatch agent as the roster source reports it (a detected CLI or an openai slot).

    ``agent`` is the slot's own agent for an ``openai`` candidate, already behind its trust
    check; a CLI candidate is built per dispatch instead. ``model`` is the configured model a
    candidate keeps (codex and openai); ``models`` are the CLI's listed models (opencode).
    """

    id: str
    kind: str
    available: bool
    checked_in: bool
    workspace: bool
    trust: EngineTrust
    model: str | None = None
    models: tuple[str, ...] = ()
    agent: Agent | None = None


@dataclass(frozen=True, slots=True)
class Choice:
    """The engine the roster picked for one dispatch."""

    id: str
    kind: str
    model: str | None
    """The model to run; ``None`` leaves the CLI's own default (its config or alias)."""
    effort: Effort | None


class RosterSource(Protocol):
    """What the roster harness reads per dispatch: the current candidates, checked in or not."""

    async def dispatch_candidates(self) -> Sequence[Candidate]: ...


def choose(
    candidates: Sequence[Candidate], difficulty: str, sensitivity: frozenset[str] | None
) -> Choice | None:
    """Pick the engine for one dispatch: checked in, available, trusted, then by difficulty.

    Workspace-capable CLIs come before ``openai`` URL engines; among the CLIs, ``hard`` and
    ``medium`` prefer claude-code over codex over opencode and ``easy`` the reverse. The model
    follows the difficulty (Claude Code aliases; opencode by name from its listed models; codex
    and openai keep their configured one; a model pinned for Claude Code by ``--agent-model``
    wins) and the effort with it. An unreadable difficulty is
    ``medium``. Deterministic.
    """
    level = difficulty if difficulty in _EFFORT else "medium"
    labels = SENSITIVE if sensitivity is None else frozenset(sensitivity)
    usable = [
        candidate
        for candidate in candidates
        if candidate.checked_in
        and candidate.available
        and not candidate.trust.missing(labels)
        and (candidate.kind in CLI_KINDS or candidate.kind == "openai")
    ]
    order = {kind: rank for rank, kind in enumerate(_CLI_ORDER[level])}
    ranked = sorted(
        usable,
        key=lambda candidate: (
            (0, order[candidate.kind])
            if candidate.workspace and candidate.kind in order
            else (1, 0)
        ),
    )
    if not ranked:
        return None
    picked = ranked[0]
    return Choice(
        id=picked.id,
        kind=picked.kind,
        model=_model_for(picked, level),
        effort=_EFFORT[level],
    )


def _model_for(candidate: Candidate, level: str) -> str | None:
    if candidate.kind == "claude-code":
        # A model the owner pinned for this engine (``--agent-model``) wins over the alias.
        return candidate.model or _CLAUDE_MODELS[level]
    if candidate.kind == "opencode":
        return _opencode_model(candidate.models, level)
    return candidate.model


def _opencode_model(models: tuple[str, ...], level: str) -> str | None:
    """The model an opencode dispatch runs: preferred by name, else the first listed."""
    if not models:
        return None
    markers = _EASY_MODELS if level == "easy" else _HARD_MODELS if level == "hard" else ()
    if markers:
        for model in models:
            if any(marker in model.lower() for marker in markers):
                return model
    return models[0]


def engine_of(choice: Choice) -> str:
    """The engine string a dispatch result records: ``<kind>[:<model>] effort=<e>``."""
    model = f":{choice.model}" if choice.model else ""
    effort = f" effort={choice.effort}" if choice.effort else ""
    return f"{choice.kind}{model}{effort}"


class EffortAgent:
    """The chosen agent with the dispatch's reasoning effort pinned on every ask."""

    def __init__(self, inner: Agent, effort: Effort | None) -> None:
        self._inner = inner
        self._effort = effort

    @property
    def name(self) -> str:
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        if self._effort is None:
            return await self._inner.ask(request)
        budget = replace(request.budget, effort=self._effort)
        return await self._inner.ask(replace(request, budget=budget))


class RosterHarness:
    """Runs each dispatch on the engine the roster picks for its difficulty (#855)."""

    def __init__(
        self,
        source: RosterSource,
        fallback: Harness,
        *,
        clock: Callable[[], datetime],
        claude: Callable[[Path, str | None], Agent],
        cli_sandbox: Callable[[str, Path], Sandboxer],
        hidden: Sequence[Path] = (),
        files: FileResolver | None = None,
        wrap: Callable[[Agent], Agent] = lambda agent: agent,
    ) -> None:
        """``claude`` builds the bare tool-using Claude Code agent of a workspace and model
        (``wiring.mission_agent_for``); ``cli_sandbox`` the mission sandbox of a codex or
        opencode workspace. ``wrap`` adds what every mission agent gets (the call tally)."""
        self._source = source
        self._fallback = fallback
        self._clock = clock
        self._claude = claude
        self._cli_sandbox = cli_sandbox
        self._hidden = tuple(hidden)
        self._files = files
        self._wrap = wrap

    @property
    def name(self) -> str:
        """The harness id recorded in provenance."""
        return "roster"

    async def capabilities(self, sensitivity: frozenset[str]) -> str:
        """Describe possible tools without assuming the decide and dispatch labels agree.

        A later dispatch can include additional sensitive sources (#861). Enumerate
        their possible labels and use the same chooser as run(). A capability is
        unconditional only if every resulting engine has that ability. The fallback
        harness has its own tools and clearance; it is not necessarily text-only.
        """
        candidates = await self._source.dispatch_candidates()
        labels_by_mission = [frozenset(sensitivity)]
        for extra in sorted(SENSITIVE - sensitivity):
            labels_by_mission += [labels | {extra} for labels in labels_by_mission]

        levels: list[str] = []
        for difficulty in ("easy", "medium", "hard"):
            outcomes: set[str] = set()
            for labels in labels_by_mission:
                choice = choose(candidates, difficulty, labels)
                picked = next(
                    (item for item in candidates if choice is not None and item.id == choice.id),
                    None,
                )
                if picked is None:
                    if isinstance(self._fallback, WorkspaceHarness):
                        ability = (
                            "no checked-in engine qualifies; the fallback can read and edit "
                            "workspace files (subject to its own clearance), but not run commands"
                        )
                    elif isinstance(self._fallback, AskHarness):
                        ability = (
                            "no checked-in engine qualifies; text-only fallback can research "
                            "and draft, but not edit files or run commands"
                        )
                    else:
                        ability = (
                            "no checked-in engine qualifies; fallback tools are unspecified"
                        )
                elif not picked.workspace or picked.kind == "openai":
                    ability = "can research and draft only; no file editing or commands"
                elif picked.kind == "claude-code":
                    ability = "can read and edit files; no command execution"
                else:
                    ability = "can read and edit files and run commands"
                outcomes.add(ability)
            if len(outcomes) == 1:
                description = next(iter(outcomes))
            else:
                description = (
                    "depends on mission sensitivity ("
                    + "; ".join(sorted(outcomes))
                    + "); the selected tool capability is not guaranteed until dispatch"
                )
            levels.append(f"{difficulty}: {description}")
        return (
            f"Mission capabilities by difficulty: {'; '.join(levels)}. "
            "Mission selection rechecks sensitivity and availability at dispatch. "
            "Mission workspaces start empty: no repository checkout, GitHub credentials "
            "or access to the owner's files is implied. "
            "A mission's result is a proposal for Core review."
        )

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        """Run the dispatch on the chosen engine, or the fallback when nothing is checked in.

        The roster is read per dispatch, so a check-in applies to the next one without a
        restart; the chosen engine and effort are recorded on the result.
        """
        candidates = await self._source.dispatch_candidates()
        choice = choose(candidates, envelope.difficulty, envelope.sensitivity)
        if choice is None:
            return await self._fallback.run(envelope)
        candidate = next((item for item in candidates if item.id == choice.id), None)
        if candidate is None:
            return await self._fallback.run(envelope)
        result = await self._harness_for(choice, candidate, envelope).run(envelope)
        return replace(result, engine=engine_of(choice))

    def _harness_for(
        self, choice: Choice, candidate: Candidate, envelope: DispatchEnvelope
    ) -> Harness:
        """A workspace harness for a CLI (file tools, artifacts), one ask for an openai slot."""
        agent = self._agent_for(choice, candidate, envelope)
        if candidate.kind == "openai":
            return AskHarness(agent, clock=self._clock)
        return WorkspaceHarness(lambda workspace: agent, clock=self._clock)

    def _agent_for(self, choice: Choice, candidate: Candidate, envelope: DispatchEnvelope) -> Agent:
        """The chosen engine as one agent: built for this dispatch, behind its trust check."""
        agent: Agent
        if candidate.kind == "claude-code":
            agent = ClearedAgent(self._claude(envelope.workspace, choice.model), candidate.trust)
        elif candidate.kind in ("codex", "opencode"):
            agent = ClearedAgent(
                CliAgent(
                    cast(CliKind, candidate.kind),
                    model=choice.model,
                    clock=self._clock,
                    hidden=self._hidden,
                    files=self._files,
                    cwd=envelope.workspace,
                    workspace=True,
                    sandbox=self._cli_sandbox(candidate.kind, envelope.workspace),
                ),
                candidate.trust,
            )
        elif candidate.agent is not None:
            # An openai slot's agent already sits behind its own trust check (ADR-0033 d. 6).
            agent = candidate.agent
        else:
            raise ValueError(f"dispatch candidate {candidate.id!r} has no agent")
        return self._wrap(EffortAgent(agent, choice.effort))
