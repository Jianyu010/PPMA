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
answers, so a roster with nothing checked in changes nothing, but that run names its engine too
(``FallbackEngine``), so a Worker records it like any other (ADR-0041 point 7, #1054). A dispatch
routed to a Worker carries its engine as ``DispatchEnvelope.preferred_engine`` beside its trust
generation; ``choose`` keeps it when it still qualifies, so the Worker's cached transcript
survives (ADR-0041 point 7).

The engine that ran is recorded on the result (``engine``, ``model`` and ``trust_generation``),
and the provenance names the agent that answered.

A dispatch that carries a hard cost ceiling (#2118) is only offered to an engine that bounds what
one attempt is billed: the others would refuse it at their own edge before sending anything
(``UnverifiableBudgetError``, ``calls == 0``), so dropping them here turns a knowable budget
refusal into the outcome it is instead of a mission failure, and a dispatch no checked-in engine
can serve is reported as ``BUDGET_EXCEEDED`` without being sent at all.
"""

import logging
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Protocol, cast

from ppma.hyper_agent.adapters.agents._media import FileResolver
from ppma.hyper_agent.adapters.agents._sandbox import Sandboxer
from ppma.hyper_agent.adapters.agents.cli_agents import CliAgent, CliKind
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.adapters.harnesses.ask import AskHarness
from ppma.hyper_agent.adapters.harnesses.workspace import WorkspaceHarness
from ppma.hyper_agent.ports import (
    DispatchOutcome,
    ModelProvenance,
    Usage,
)
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest, Effort
from ppma.hyper_agent.ports.harness import (
    DispatchEnvelope,
    DispatchResult,
    Harness,
    LiveInput,
    live_input_of,
)
from ppma.hyper_agent.ports.money import MoneyPolicy
from ppma.hyper_agent.ports.trust import SENSITIVE, EngineTrust
from ppma.hyper_agent.ports.types import EngineIdentity

logger = logging.getLogger(__name__)

CLI_KINDS = ("claude-code", "codex", "opencode")
"""The CLI kinds the roster may run; their ids are the kind names themselves."""

JIUWENSWARM_KIND = "jiuwenswarm-a2a"
"""A JiuwenSwarm gateway as a text-only dispatch engine: one A2A ``SendMessage`` per mission.

Such a candidate carries its own harness (``Candidate.harness``), built by bootstrap with the
gateway's bounded transport and the slot's current trust; the roster never builds one here.
"""

_URL_KINDS = ("openai", JIUWENSWARM_KIND)
"""The URL-addressed kinds the roster may run after every workspace CLI; text-only in effect."""

_BOUNDED_ATTEMPT_KINDS = frozenset({"openai"})
"""Kinds whose one dispatch is one provider request that reports what it cost (#2118).

The same claim the adapter makes at its own edge (``bounded_attempt`` in
``agents/_hard_money.refuse_unverified_hard_cost``): ``openai_compat`` passes ``True``; Claude
Code, the codex and opencode CLIs and the JiuwenSwarm gateway pass ``False``, because one dispatch
of theirs is an unbounded sequence of paid turns or reports no cost at all. It lives by the
candidate rather than inside the adapters because the roster has to know it *before* choosing.
"""


def _a2a_can_serve(envelope: DispatchEnvelope) -> bool:
    """Whether a JiuwenSwarm gateway may be offered this dispatch (#807).

    The A2A harness refuses a tool scope (the remote cannot run PPMA tools), a stop condition
    (nothing on the remote can observe one) and a hard token or cost budget (remote usage is
    unknown). Offering a candidate that always refuses would fail a mission another checked-in
    engine could have answered, so the roster drops it before the choice instead.
    """
    return not (
        envelope.tool_scope
        or envelope.stop_conditions
        or envelope.budget.max_tokens is not None
        or envelope.budget.max_cost_usd is not None
    )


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

_LEVEL_TIER = {"easy": 0, "medium": 1, "hard": 2}
"""The model tier a difficulty asks for: a kept Worker engine's model must reach it."""

_EASY_MODELS = ("flash", "mini", "lite", "haiku", "small")
_HARD_MODELS = ("pro", "max", "opus", "plus", "large")
"""Name fragments an easy (small) or hard (large) opencode model is preferred by."""


@dataclass(frozen=True, slots=True)
class Candidate:
    """One dispatch agent as the roster source reports it (a detected CLI or an openai slot).

    ``agent`` is the slot's own agent for an ``openai`` candidate, already behind its trust
    check; a CLI candidate is built per dispatch instead. ``model`` is the configured model a
    candidate keeps (codex and openai); ``models`` are the CLI's listed models (opencode);
    ``harness`` is the candidate's dispatch harness when it cannot be built as an agent
    (``jiuwenswarm-a2a``), already carrying its own trust check.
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
    harness: Harness | None = None
    tier: int | None = None
    """Owner-declared capability tier (0=easy, 1=medium, 2=hard), or None if no claim (#2126)."""
    detected_tier: int | None = None
    """Runtime-detected tier (0=easy, 1=medium, 2=hard) from parameter size or geometry."""
    model_tiers: Mapping[str, int] = field(default_factory=dict)
    """Declared capability tiers per model name (for multi-model CLIs like opencode)."""
    detected_model_tiers: Mapping[str, int] = field(default_factory=dict)
    """Detected capability tiers per model name."""

    @property
    def bounds_one_attempt_cost(self) -> bool:
        """Whether one dispatch on this engine is one billed request that reports its cost.

        A fact about the kind, not about a check-in, so it is derived here rather than stored on
        every candidate a source reports. An engine that does not bound one attempt cannot honour
        a hard cost ceiling: its adapter refuses the dispatch before sending rather than run up a
        bill nobody reserved for, which is why the roster reads this before choosing (#2118).
        """
        return self.kind in _BOUNDED_ATTEMPT_KINDS


@dataclass(frozen=True, slots=True)
class Choice:
    """The engine the roster picked for one dispatch."""

    id: str
    kind: str
    model: str | None
    """The model to run; ``None`` leaves the CLI's own default (its config or alias)."""
    effort: Effort | None
    trust_generation: int = 0
    """The chosen engine's trust generation (ADR-0041 point 7), recorded on the result."""
    tier_source: str | None = None
    """How the model tier was determined: 'declared', 'detected', 'name-guess', or None."""
    effort_unmet: bool = False
    """True when the chosen engine/model could not honour the requested difficulty (#2126)."""


_MAX_DETECTED_TIERS = 100
_DETECTED_TIERS_LOCK = threading.Lock()
_DETECTED_TIERS: dict[str, int] = {}
"""Runtime-detected tiers keyed by EngineIdentity.key, ensuring model swaps re-detect (#2126)."""


def record_detected_tier(identity: EngineIdentity | str, tier: int | None) -> None:
    """Record a detected tier for an engine identity."""
    key = identity.key if isinstance(identity, EngineIdentity) else identity
    with _DETECTED_TIERS_LOCK:
        if tier is not None:
            if len(_DETECTED_TIERS) >= _MAX_DETECTED_TIERS and key not in _DETECTED_TIERS:
                # Evict oldest entry to prevent unbounded memory growth (#2126 F8, F11)
                first_key = next(iter(_DETECTED_TIERS))
                _DETECTED_TIERS.pop(first_key, None)
            _DETECTED_TIERS[key] = tier
        else:
            _DETECTED_TIERS.pop(key, None)


def get_detected_tier(identity: EngineIdentity | str) -> int | None:
    """Retrieve a previously detected tier for an engine identity."""
    key = identity.key if isinstance(identity, EngineIdentity) else identity
    with _DETECTED_TIERS_LOCK:
        return _DETECTED_TIERS.get(key)


def clear_detected_tiers() -> None:
    """Clear all detected tier entries (for testing and catalog resets, #2126 F8, F11)."""
    with _DETECTED_TIERS_LOCK:
        _DETECTED_TIERS.clear()


def parse_parameter_tier(parameter_size: str | int | float | None) -> int | None:
    """Map a parameter size (e.g. '7B', '14B', '32B', '70B') to tier 0, 1, or 2 (#2126).

    0 (easy / small): < 10B
    1 (medium): 10B .. < 50B
    2 (hard / large): >= 50B
    """
    if parameter_size is None or isinstance(parameter_size, bool):
        return None
    if isinstance(parameter_size, (int, float)):
        billions = float(parameter_size) / 1e9 if parameter_size > 1e6 else float(parameter_size)
    elif isinstance(parameter_size, str):
        raw = parameter_size.strip().upper()
        if not raw:
            return None
        multiplier = 1.0
        if raw.endswith("B"):
            multiplier = 1.0
            val = raw[:-1].strip()
        elif raw.endswith("M"):
            multiplier = 0.001
            val = raw[:-1].strip()
        elif raw.endswith("K"):
            multiplier = 0.000001
            val = raw[:-1].strip()
        else:
            val = raw
        try:
            billions = float(val) * multiplier
        except (ValueError, TypeError):
            return None
    else:
        return None

    if billions < 0:
        return None
    if billions < 10.0:
        return 0
    if billions >= 50.0:
        return 2
    return 1


@dataclass(frozen=True, slots=True)
class FallbackEngine:
    """The engine a run the fallback harness answers is recorded as (#1054).

    The fallback is not one of the roster's candidates, so it names itself: ``fallback`` when it
    is the main agent, or the one engine it is configured as (bootstrap passes that). ``model``
    is the model it runs, where one engine names it. ``trust_generation`` is the fallback
    route's pin, zero when it is not a single pinned engine. A Worker records this like any
    roster engine, so a switch between the fallback and a roster engine resets it with reason
    ``model`` (ADR-0041 point 7).
    """

    kind: str = "fallback"
    slot: str | None = None
    """The slot, when the kind names more than one engine (an ``openai`` slot); ``None`` when
    the kind is the identity, as a CLI's is."""
    model: str | None = None
    trust_generation: int = 0

    @property
    def engine(self) -> str:
        """The engine identity, in the roster's own form: ``<kind>[@<slot>][:<model>]``."""
        slot = f"@{self.slot}" if self.slot and self.slot != self.kind else ""
        model = f":{self.model}" if self.model else ""
        return f"{self.kind}{slot}{model}"


def _can_serve(envelope: DispatchEnvelope, candidate: Candidate, *, cost_admitted: bool) -> bool:
    """Whether this candidate may be offered this dispatch at all (#807, #2118).

    ``_a2a_can_serve``'s rule for the gateway, plus the money rule every kind shares: with a hard
    cost ceiling on the dispatch, an engine that cannot bound one attempt refuses it at its own
    edge before sending (``UnverifiableBudgetError`` with ``calls == 0``). That refusal is
    knowable here, before the engine is chosen, so the candidate is dropped rather than walked
    into. ``cost_admitted`` is whether the deployment can state the ledger's terms for this
    dispatch at all — the same question ``MissionHarness._terms`` answers when it builds the ask;
    without terms even an engine that bounds one attempt must refuse.
    """
    if candidate.kind == JIUWENSWARM_KIND and not _a2a_can_serve(envelope):
        return False
    if envelope.budget.max_cost_usd is None:
        return True
    return cost_admitted and candidate.bounds_one_attempt_cost


class RosterSource(Protocol):
    """What the roster harness reads per dispatch: the current candidates, checked in or not."""

    async def dispatch_candidates(self) -> Sequence[Candidate]: ...


def usable_candidates(
    candidates: Sequence[Candidate], sensitivity: frozenset[str] | None
) -> list[Candidate]:
    """The candidates ``choose`` may pick from: checked in, available, cleared, known kind (#2118).

    Named and shared rather than inlined, so the refusal in ``run`` asks the same question the
    choice does (review F1): a candidate this drops is never chosen, so it must not be able to
    keep a capped dispatch from being refused either — that mismatch sent the capped envelope to
    the fallback, and a trust mismatch was reported as a cost refusal.
    """
    labels = SENSITIVE if sensitivity is None else frozenset(sensitivity)
    return [
        candidate
        for candidate in candidates
        if candidate.checked_in
        and candidate.available
        and not candidate.trust.missing(labels)
        and (candidate.kind in CLI_KINDS or candidate.kind in _URL_KINDS)
    ]


def choose(
    candidates: Sequence[Candidate],
    difficulty: str,
    sensitivity: frozenset[str] | None,
    preferred_engine: str | None = None,
    preferred_trust_generation: int | None = None,
) -> Choice | None:
    """Pick the engine for one dispatch: checked in, available, trusted, then by difficulty.

    Workspace-capable CLIs come before ``openai`` URL engines; among the CLIs, ``hard`` and
    ``medium`` prefer claude-code over codex over opencode and ``easy`` the reverse. The model
    follows the difficulty (Claude Code aliases; opencode by name from its listed models; codex
    and openai keep their configured one; a model pinned for Claude Code by ``--agent-model``
    wins) and the effort with it. An unreadable difficulty is
    ``medium``. Deterministic.

    ``preferred_engine`` is the opaque identity the Worker's last mission recorded, and
    ``preferred_trust_generation`` the pin it recorded beside it (#855, #1054, ADR-0041 point
    7). When that engine is still checked in, available, cleared for ``sensitivity``, at its old
    generation and its kind and model are at or above ``difficulty``'s tier, the roster keeps it
    (and its model) so the Worker's cache survives; a hard dispatch is never downgraded to keep
    a Worker. Otherwise the roster picks exactly as before and the Worker resets. Effort always
    follows the new dispatch.
    """
    level = difficulty if difficulty in _EFFORT else "medium"
    usable = usable_candidates(candidates, sensitivity)
    preferred = _preferred(usable, level, preferred_engine, preferred_trust_generation)
    if preferred is not None:
        return preferred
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
    model = _model_for(picked, level)
    tier, tier_source = _model_tier_info(picked.kind, model, picked)
    return Choice(
        id=picked.id,
        kind=picked.kind,
        model=model,
        effort=_EFFORT[level],
        trust_generation=picked.trust.generation,
        tier_source=tier_source if model is not None else None,
        effort_unmet=_is_effort_unmet(level, model, tier, picked),
    )


def _is_effort_unmet(
    level: str,
    model: str | None,
    tier: int | None,
    candidate: Candidate | None = None,
) -> bool:
    """Whether the chosen model fails to honour the requested effort (#2126)."""
    # When no model was chosen: unmet if selection failed among listed models;
    # unpinned/default engine without listed models has no basis to judge (#2126 F5).
    if model is None:
        return bool(candidate is not None and candidate.models)
    if level == "hard":
        return tier is None or tier < 2
    if level == "medium":
        return tier is not None and tier < 1
    if level == "easy":
        # A stronger model honours low effort; only a selection failure is unmet (#2126 F2).
        return False
    return False


def _preferred(
    usable: Sequence[Candidate],
    level: str,
    preferred_engine: str | None,
    preferred_trust_generation: int | None,
) -> Choice | None:
    """The choice that keeps ``preferred_engine``, or ``None`` to pick as usual (ADR-0041 p. 7).

    Kept only when a usable engine of that kind runs exactly that model at the same trust
    generation, and that model is at or above ``level``'s tier: a kept engine whose model would
    change is no keep, so the usual pick decides."""
    if not preferred_engine:
        return None
    kind, slot, model, legacy = _parse_engine(preferred_engine)
    generation = preferred_trust_generation if preferred_trust_generation is not None else legacy
    for candidate in usable:
        if candidate.kind != kind or _kept_model(candidate, model) != model:
            continue
        if slot is not None and candidate.id != slot:
            continue  # another slot of that kind: its endpoint shares no cache with the Worker
        if generation is not None and generation != candidate.trust.generation:
            continue  # the engine's trust changed: its transcript must be re-checked, so reset
        if not _at_or_above(candidate, model, usable, level):
            return None
        tier, tier_source = _model_tier_info(candidate.kind, model, candidate)
        return Choice(
            id=candidate.id,
            kind=kind,
            model=model,
            effort=_EFFORT[level],
            trust_generation=candidate.trust.generation,
            tier_source=tier_source if model is not None else None,
            effort_unmet=_is_effort_unmet(level, model, tier, candidate),
        )
    return None


def _parse_engine(engine: str) -> tuple[str, str | None, str | None, int | None]:
    """Split an engine identity back into kind, slot, model and any legacy generation.

    The slot is named only where it is not the kind (an ``openai`` slot). A `` trust=<n>``
    suffix that an earlier version stored is returned rather than merely dropped: the
    generation now travels beside the identity (#1054), and a dispatch record written by the
    previous build carries it only in the string, so the keep's pin check still sees it.
    """
    head, sep, tail = engine.rpartition(" trust=")
    legacy = int(tail) if sep and tail.isdigit() else None
    named = head if legacy is not None else engine
    name, _, model = named.partition(":")
    kind, _, slot = name.partition("@")
    return kind, (slot or None), (model or None), legacy


def _at_or_above(
    candidate: Candidate, model: str | None, usable: Sequence[Candidate], level: str
) -> bool:
    """Whether keeping ``candidate`` at ``model`` would not downgrade ``level`` (ADR-0041 p. 7)."""
    if not candidate.workspace and any(item.workspace for item in usable):
        return False  # never trade a workspace engine for a URL-only one
    if level == "hard":
        order = _CLI_ORDER["hard"]
        best = min(
            (order.index(item.kind) for item in usable if item.kind in order), default=len(order)
        )
        if candidate.kind in order and order.index(candidate.kind) > best:
            return False  # a hard dispatch is never downgraded to a lower kind

    required_tier = _LEVEL_TIER[level]
    cand_tier, _ = _model_tier_info(candidate.kind, model, candidate)

    # 1. Known candidate tier:
    if cand_tier is not None:
        return cand_tier >= required_tier

    # 2. Candidate tier is None ("no claim"):
    # treats None as "no basis to compare" — must not force a model change,
    # and must not claim a keep either (#2126).
    for other in usable:
        if other.id == candidate.id:
            continue
        if not other.workspace and any(item.workspace for item in usable):
            continue
        if level == "hard":
            order = _CLI_ORDER["hard"]
            best = min(
                (order.index(item.kind) for item in usable if item.kind in order),
                default=len(order),
            )
            if other.kind in order and order.index(other.kind) > best:
                continue
        other_model = _model_for(other, level)
        other_tier, _ = _model_tier_info(other.kind, other_model, other)
        if other_tier is not None and other_tier >= required_tier:
            return False

    return True


def _matches_candidate_tier(candidate: Candidate, model: str | None) -> bool:
    """Whether candidate-level tier applies to model (#2126 F14).

    When a candidate lists multiple models, candidate-level tier only describes candidate.model;
    it must not smear across arbitrary unpinned models.
    """
    if not candidate.models:
        return model == candidate.model or candidate.model is None
    if len(candidate.models) == 1:
        return model == candidate.models[0] or model == candidate.model or candidate.model is None
    return model == candidate.model


def _model_tier_info(
    kind: str,
    model: str | None,
    candidate: Candidate | None = None,
) -> tuple[int | None, str]:
    """Return (tier, source) where source is 'declared', 'detected', 'name-guess', or 'none'.

    Precedence (#2126):
    1. Declared tier (candidate.model_tiers, or candidate.tier)
    2. Detected tier (candidate.detected_model_tiers, candidate.detected_tier,
       or _DETECTED_TIERS cache keyed by EngineIdentity)
    3. Name-based heuristic / known aliases ('name-guess'):
       - claude-code: haiku=0, sonnet=1, opus=2
       - others: _EASY_MODELS (0), _HARD_MODELS (2)
       - if neither matches: (None, 'none') — 'no claim'.
    """
    # 1. Declared tier
    if candidate is not None:
        if model and model in candidate.model_tiers:
            return candidate.model_tiers[model], "declared"
        if candidate.tier is not None and _matches_candidate_tier(candidate, model):
            return candidate.tier, "declared"

    # 2. Detected tier
    if candidate is not None:
        if model and model in candidate.detected_model_tiers:
            return candidate.detected_model_tiers[model], "detected"
        if candidate.detected_tier is not None and _matches_candidate_tier(candidate, model):
            return candidate.detected_tier, "detected"

    identity_key = EngineIdentity(provider=kind, model=model).key
    cached = get_detected_tier(identity_key)
    if cached is None and model:
        cached = get_detected_tier(EngineIdentity(provider="ollama", model=model).key)
    if cached is not None:
        return cached, "detected"

    # 3. Guess / name table
    if kind == "claude-code":
        if model == "haiku":
            return 0, "name-guess"
        if model == "opus":
            return 2, "name-guess"
        if model == "sonnet":
            return 1, "name-guess"
        if model:
            low = any(marker in model.lower() for marker in _EASY_MODELS)
            high = any(marker in model.lower() for marker in _HARD_MODELS)
            if high and not low:
                return 2, "name-guess"
            if low and not high:
                return 0, "name-guess"
            return 1, "name-guess"
        return 1, "name-guess"

    if model:
        low = any(marker in model.lower() for marker in _EASY_MODELS)
        high = any(marker in model.lower() for marker in _HARD_MODELS)
        if high and not low:
            return 2, "name-guess"
        if low and not high:
            return 0, "name-guess"

    return None, "none"


def _model_tier(
    kind: str,
    model: str | None,
    candidate: Candidate | None = None,
) -> int | None:
    """A 0/1/2 tier (easy/medium/hard) or None ('no claim') for a model name (#2126)."""
    tier, _ = _model_tier_info(kind, model, candidate)
    return tier


def _kept_model(candidate: Candidate, preferred: str | None) -> str | None:
    """The model ``candidate`` would run to keep ``preferred``: a pinned or configured one wins,
    an opencode model only while it is still listed, a Claude Code alias as it was."""
    if candidate.kind == "claude-code":
        return candidate.model or preferred
    if candidate.kind == "opencode":
        return preferred if preferred in candidate.models else None
    return candidate.model


def _model_for(candidate: Candidate, level: str) -> str | None:
    if candidate.kind == "claude-code":
        # A model the owner pinned for this engine (``--agent-model``) wins over the alias.
        return candidate.model or _CLAUDE_MODELS[level]
    if candidate.kind == "opencode":
        return _opencode_model(candidate, level)
    return candidate.model


def _opencode_model(
    candidate: Candidate | Sequence[str],
    level: str,
) -> str | None:
    """The model an opencode dispatch runs: matching the difficulty tier (#2126).

    Returns None when the candidate's models cannot honour the requested effort.
    """
    models = candidate.models if isinstance(candidate, Candidate) else tuple(candidate)
    cand = candidate if isinstance(candidate, Candidate) else None
    if not models:
        return None

    # An explicit CLI mission model overrides tier-based selection (#2126 F15)
    if cand is not None and cand.model and cand.model in models:
        return cand.model

    target_tier = _LEVEL_TIER[level]
    # 1. Exact tier match
    for model in models:
        tier, _ = _model_tier_info("opencode", model, cand)
        if tier == target_tier:
            return model

    if level == "hard":
        return None

    if level == "medium":
        # 2. Prefer a capable model with tier >= 1 before an unmarked model (#2126 F4)
        for model in models:
            tier, _ = _model_tier_info("opencode", model, cand)
            if tier is not None and tier >= 1:
                return model
        # 3. Fall back to an unmarked model (no claim)
        for model in models:
            tier, _ = _model_tier_info("opencode", model, cand)
            if tier is None:
                return model
        # If only tier 0 models are present, medium cannot be honoured
        return None

    if level == "easy":
        # A stronger model honours low effort; accept lowest-tier known model (#2126 F9)
        known = [
            (t, m) for m in models if (t := _model_tier_info("opencode", m, cand)[0]) is not None
        ]
        return min(known, key=lambda item: item[0])[1] if known else None

    return None


def engine_of(choice: Choice) -> str:
    """The engine identity a dispatch result records and a partition keeps: kind, the slot where
    it is not the kind (two ``openai`` slots may run one model), and the model. Never the effort
    (it follows each dispatch) and never the trust generation: the latter travels beside the
    identity, so the Core reports a re-pin as ``trust`` and an engine switch as ``model``
    (ADR-0041 point 7, #1054)."""
    slot = f"@{choice.id}" if choice.id != choice.kind else ""
    model = f":{choice.model}" if choice.model else ""
    return f"{choice.kind}{slot}{model}"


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
        fallback_engine: FallbackEngine | Callable[[], FallbackEngine] | None = None,
        repos: Sequence[str] = (),
        code: bool = False,
        money: MoneyPolicy | None = None,
        live: bool = False,
    ) -> None:
        """``claude`` builds the bare tool-using Claude Code agent of a workspace and model
        (``wiring.mission_agent_for``); ``cli_sandbox`` the mission sandbox of a codex or
        opencode workspace. ``wrap`` adds what every mission agent gets (the call tally).
        ``fallback_engine`` names the engine a fallback run is recorded as (#1054): the default
        is the main agent, so bootstrap passes the one engine it knows where it is known. A
        callable is read before each fallback run, so a configured main engine whose model or
        trust changes at runtime is recorded as the engine it then is. ``repos`` are the
        ``owner/name`` repositories the owner approved for checkout (#862): a mission whose work
        names one gets its tracked revision staged at ``repo/`` in its workspace. ``code`` (owner
        opt-in, ``PPMA_MISSION_CODE=on``) stages that checkout as a shallow clone with its own
        ``.git`` so the mission can commit locally; native tools do not require a checkout. It still
        holds no credentials and cannot push. ``money`` is the owner's admission policy, handed
        to the harness this one makes for a dispatch so its ask carries the ledger's terms
        (#157). ``live`` declares the deployment's live input (#279): a dispatch on a streaming
        engine (Claude Code, or codex through its app server) takes a message while it runs, and
        one on an engine that streams nothing refuses it, so the Core keeps the input for the
        mission's next turn (ADR-0044 §6.2)."""
        self._source = source
        self._fallback = fallback
        if isinstance(fallback_engine, FallbackEngine):
            self._fallback_engine: Callable[[], FallbackEngine] = lambda: fallback_engine
        else:
            self._fallback_engine = fallback_engine or FallbackEngine
        self._clock = clock
        self._claude = claude
        self._cli_sandbox = cli_sandbox
        self._hidden = tuple(hidden)
        self._files = files
        self._wrap = wrap
        self._repos = tuple(repos)
        self._code = code
        self._money = money
        self._live = live
        self._running: dict[str, Harness] = {}

    @property
    def name(self) -> str:
        """The harness id recorded in provenance."""
        return "roster"

    @property
    def supports_live_input(self) -> bool:
        """Whether this deployment offers live input while a dispatch runs (#279).

        Declared for the deployment rather than read from the engine, because the roster picks
        the engine per dispatch and the owner's check-ins change at runtime: an input is offered
        to whatever engine is running. A dispatch on an engine that streams (Claude Code, or
        codex through its app server's ``turn/steer``) takes it; one on an opencode CLI, a
        text-only slot or the fallback refuses it, and the Core keeps the input pending for the
        mission's next turn (ADR-0044 §6.2).
        """
        return self._live

    async def deliver(self, dispatch_id: str, message: LiveInput) -> bool:
        """Forward one live input to the harness running that dispatch, if it takes one."""
        target = live_input_of(self._running.get(dispatch_id))
        if target is None:
            return False
        return await target.deliver(dispatch_id, message)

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
                            "workspace files"
                        )
                        if self._fallback.runs_commands:
                            ability += (
                                " and run commands; native web tools are withheld when the "
                                "dispatch carries health, financial or personal labels"
                            )
                        ability += " (subject to its own clearance)"
                        ability += (
                            " and, in an approved repository, run commands and commit locally"
                            if self._code and self._repos and self._fallback.runs_commands
                            else ""
                        )
                    elif isinstance(self._fallback, AskHarness):
                        ability = (
                            "no checked-in engine qualifies; text-only fallback can research "
                            "and draft, but not edit files or run commands"
                        )
                    else:
                        ability = "no checked-in engine qualifies; fallback tools are unspecified"
                    missing = sorted(
                        {
                            label
                            for item in candidates
                            if item.checked_in and item.available
                            for label in item.trust.missing(labels)
                        }
                    )
                    if missing:
                        ability += (
                            "; checked-in engines need data authorization for "
                            + ", ".join(missing)
                            + " in Dispatch agents > Data permissions"
                        )
                elif not picked.workspace or picked.kind in _URL_KINDS:
                    ability = "can research and draft only; no file editing or commands"
                elif picked.kind == "claude-code":
                    ability = (
                        "can read and edit files and run commands; native web tools are available "
                        "where the selected engine supports them and the dispatch carries no "
                        "health, financial or personal label"
                    )
                else:
                    ability = "can read and edit files and run commands"
                outcomes.add(ability)
            if len(outcomes) == 1:
                description = next(iter(outcomes))
            else:
                description = (
                    "depends on mission sensitivity ("
                    + ") OR (".join(sorted(outcomes))
                    + "); the selected tool capability is not guaranteed until dispatch"
                )
            levels.append(f"{difficulty}: {description}")
        checked_in = [item for item in candidates if item.checked_in and item.available]
        # Code mode's paragraph says what an engine with the tools may do in the checkout: file
        # access needs a workspace engine (a text-only fallback has none, #1466 F7), and commands
        # needs one that runs commands (#1466 F6). Which engine a dispatch selects is the level
        # hints' subject, so this paragraph promises an engine, not every dispatch.
        workspace_engines = [
            item for item in checked_in if item.workspace and item.kind not in _URL_KINDS
        ]
        fallback_workspace = isinstance(self._fallback, WorkspaceHarness)
        reads = bool(workspace_engines) or fallback_workspace
        commands = bool(workspace_engines) or (
            isinstance(self._fallback, WorkspaceHarness) and self._fallback.runs_commands
        )
        cost_note = (
            " No checked-in engine bounds what one attempt is billed, so a mission that carries a "
            "hard cost ceiling is refused before anything is sent; an API slot can serve one."
            if checked_in and not any(item.bounds_one_attempt_cost for item in checked_in)
            else ""
        )
        checkout = (
            " A mission whose work names an owner-approved repository starts with a shallow "
            "clone at `repo/` that has its own `.git` and no remote; an engine with shell tools "
            "may run commands there and make local commits on a `mission/...` branch, and PPMA "
            "collects its commits and diff as artifacts for review. It holds no credentials, so "
            "it cannot push or open a pull request. Approved repositories: "
            f"{', '.join(self._repos)}."
            if self._repos and self._code and commands
            else " A mission whose work names an owner-approved repository starts with a shallow "
            "clone at `repo/` that has its own `.git` and no remote, which an engine with "
            "workspace tools may read and edit; no engine this deployment can dispatch to runs "
            "commands, so it cannot run tests or commit locally. It holds no credentials. "
            f"Approved repositories: {', '.join(self._repos)}."
            if self._repos and self._code and reads
            else " A mission whose work names an owner-approved repository starts with a shallow "
            "clone at `repo/` that has its own `.git` and no remote, but no engine this "
            "deployment can dispatch to can read or edit it. It holds no credentials. Approved "
            f"repositories: {', '.join(self._repos)}."
            if self._repos and self._code
            else " A mission whose work names an owner-approved repository starts with that "
            "repository's tracked files staged at `repo/`, which it may read and edit; it holds "
            "no Git history or credentials; existing history and automatic patch collection "
            "require code checkout mode. Publication requires separate owner approval. Approved "
            f"repositories: {', '.join(self._repos)}."
            if self._repos
            else " Mission workspaces start empty: no repository checkout, GitHub credentials "
            "or access to the owner's files is implied."
        )
        return (
            f"{'; '.join(levels)}. "
            "These are current runtime capabilities; historical capability failures do not "
            "override this live roster. "
            "Mission selection rechecks sensitivity and availability at dispatch. "
            "When file editing is available, a mission can create a new file from supplied "
            "context and return it as a task artifact. The host copies returned files into "
            "PPMA's persistent artifact store for Core review before cleaning up the workspace. "
            "Saving a task artifact does not require a repository checkout, a file-writing "
            "app connector, or access to the owner's folders. Saving to an arbitrary owner "
            "folder is a separate capability and is not implied."
            f"{checkout}{cost_note} "
            "A mission's result is a proposal for Core review."
        )

    def _admits_cost(self, envelope: DispatchEnvelope) -> bool:
        """Whether this deployment can state the ledger's terms for this dispatch (#2118).

        The same question ``MissionHarness._terms`` answers when it builds the ask, asked one
        step earlier so the roster can tell whether a capped dispatch has an engine that can
        honour it. No policy, an envelope that names no Space, or a ceiling the ledger cannot
        read all leave ``request.money`` ``None``, and a live adapter then refuses the capped
        attempt before it sends. Predicted, never enforced here: the engine edge's own refusal
        is unchanged.
        """
        if self._money is None:
            return False
        terms = self._money.terms(
            space=envelope.space,
            dispatch_id=envelope.dispatch_id,
            dispatch_ceiling_usd=envelope.budget.max_cost_usd,
        )
        return terms is not None

    def _refused_for_cost(
        self, envelope: DispatchEnvelope, *, cost_admitted: bool
    ) -> DispatchResult:
        """A dispatch no checked-in engine can serve, reported as the budget refusal it is (#2118).

        Nothing is sent: the Core's rule-based fallback (ADR-0028 §7) sees a budget-class outcome
        and decides what a ceiling means — drop it, ask the owner — where ``FAILED`` would have
        recorded a model failure against an engine that was never asked. The engine named is the
        fallback's, the same one ``_fallback_run`` records, so a Worker attributes the refusal to
        the engine the owner would otherwise have had.
        """
        why = (
            "no checked-in engine can bound one attempt"
            if cost_admitted
            else "this deployment states no ledger terms for this Space and Dispatch"
        )
        named = self._fallback_engine()
        return DispatchResult(
            dispatch_id=envelope.dispatch_id,
            outcome=DispatchOutcome.BUDGET_EXCEEDED,
            report="",
            evidence=(),
            artifacts=(),
            log=f"a hard cost ceiling is set and {why}; nothing was sent",
            proposed_delta=None,
            usage=Usage(),
            provenance=ModelProvenance(adapter=self.name, model=None, at=self._clock()),
            engine=named.engine,
            model=named.model,
            trust_generation=named.trust_generation,
        )

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        """Run the dispatch on the chosen engine, or the fallback when nothing is checked in.

        The roster is read per dispatch, so a check-in applies to the next one without a
        restart; the chosen engine and effort are recorded on the result. A dispatch with a hard
        cost ceiling is only offered to engines that can honour it (#2118), and one no checked-in
        engine can serve is a budget refusal, not a failed mission.
        """
        candidates = await self._source.dispatch_candidates()
        cost_admitted = self._admits_cost(envelope)
        # The same set the choice is made from, so "nothing can serve this" means exactly that and
        # not "an engine the choice would have discarded exists" (review F1). A candidate that is
        # unchecked, unavailable or uncleared for this sensitivity is not one the roster would have
        # sent this dispatch to, so it neither keeps the refusal from firing nor causes one.
        usable = usable_candidates(candidates, envelope.sensitivity)
        # A text-only A2A engine cannot be granted a tool scope, obey a stop condition or enforce
        # a hard token budget (#807 review F3), and no engine without a bounded attempt can honour
        # a hard cost ceiling (#2118): both are refusals at send time, so neither is a candidate
        # for this dispatch in the first place.
        servable = [
            item for item in usable if _can_serve(envelope, item, cost_admitted=cost_admitted)
        ]
        if (
            envelope.budget.max_cost_usd is not None
            and not servable
            and any(item.kind != JIUWENSWARM_KIND for item in usable)
        ):
            # An engine the roster would otherwise have chosen and sent to refuses this dispatch
            # at its own edge before sending, so there is nothing to send. Reported as the budget
            # outcome it is, for the Core's rule-based fallback (ADR-0028 §7) to decide instead
            # of recording a model failure (#2118). A text-only gateway is not in this count:
            # #807's rule already excludes it and routes the fallback, and a dispatch with a
            # ceiling has always reached a text-only deployment that way.
            return self._refused_for_cost(envelope, cost_admitted=cost_admitted)
        choice = choose(
            servable,
            envelope.difficulty,
            envelope.sensitivity,
            envelope.preferred_engine,
            envelope.preferred_trust_generation,
        )
        if choice is None:
            return await self._fallback_run(envelope)
        candidate = next((item for item in servable if item.id == choice.id), None)
        if candidate is None:
            return await self._fallback_run(envelope)
        if choice.effort_unmet:
            logger.info(
                "roster: dispatch %s requested %s effort but chosen engine %s (model=%s, "
                "tier_source=%s) cannot honour it; effort unmet",
                envelope.dispatch_id,
                envelope.difficulty,
                engine_of(choice),
                choice.model,
                choice.tier_source,
            )
        else:
            logger.info(
                "roster: dispatch %s engine %s (model=%s, tier_source=%s) chosen for %s effort",
                envelope.dispatch_id,
                engine_of(choice),
                choice.model,
                choice.tier_source,
                envelope.difficulty,
            )
        if envelope.progress is not None:
            envelope.progress.engine = engine_of(choice)
        result = await self._ran(self._harness_for(choice, candidate, envelope), envelope)
        return replace(
            result,
            engine=engine_of(choice),
            model=choice.model,
            trust_generation=choice.trust_generation,
        )

    async def _ran(self, harness: Harness, envelope: DispatchEnvelope) -> DispatchResult:
        """Run this dispatch's harness, reachable by ``deliver`` while it runs (#279)."""
        self._running[envelope.dispatch_id] = harness
        try:
            return await harness.run(envelope)
        finally:
            self._running.pop(envelope.dispatch_id, None)

    async def _fallback_run(self, envelope: DispatchEnvelope) -> DispatchResult:
        """The fallback's answer, with the engine it ran on recorded (#1054).

        A fallback run names no engine of its own, so a Worker would keep its last engine and
        never count the switch. Naming it here makes the write-back and the ``model`` reset see
        it; a fallback that names an engine itself is left alone.
        """
        # Read before the run, not after: a live settings change landing during a minutes-long
        # mission must not rename the engine that actually answered (#1054 F3).
        named = self._fallback_engine()
        if envelope.progress is not None:
            envelope.progress.engine = named.engine
        result = await self._ran(self._fallback, envelope)
        if result.engine is not None:
            return result
        return replace(
            result,
            engine=named.engine,
            model=named.model,
            trust_generation=named.trust_generation,
        )

    def _harness_for(
        self, choice: Choice, candidate: Candidate, envelope: DispatchEnvelope
    ) -> Harness:
        """A workspace harness for a CLI (file tools, artifacts), one ask for an openai slot."""
        if candidate.harness is not None:
            # A JiuwenSwarm dispatch is the candidate's own A2A harness, trust check included.
            return candidate.harness
        agent = self._agent_for(choice, candidate, envelope)
        if candidate.kind == "openai":
            return AskHarness(agent, clock=self._clock, money=self._money)
        # Claude Code streams input into the running turn, and codex takes it through the app
        # server's ``turn/steer`` (#279); an opencode CLI declares nothing, so its input waits
        # for the mission's next turn (ADR-0044 §6.2).
        return WorkspaceHarness(
            lambda workspace: agent,
            clock=self._clock,
            money=self._money,
            live=self._live and candidate.kind in ("claude-code", "codex"),
            # Every CLI candidate runs in the workspace with its own tools (shell included);
            # an openai slot never reaches this branch.
            runs_commands=True,
        )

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
