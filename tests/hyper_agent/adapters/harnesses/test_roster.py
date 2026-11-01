"""The dispatch roster: ``choose`` and ``RosterHarness`` (#855) — fake agents only, no CLI run."""

import logging
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

import pytest

from ppma.core.mission_control.framing import MISSION_ANSWER_SCHEMA, MISSION_FRAMING
from ppma.hyper_agent.adapters.harnesses import roster
from ppma.hyper_agent.adapters.harnesses.roster import (
    Candidate,
    Choice,
    FallbackEngine,
    RosterHarness,
    _at_or_above,
    _model_for,
    _model_tier,
    _model_tier_info,
    _preferred,
    choose,
    clear_detected_tiers,
    engine_of,
    get_detected_tier,
    parse_parameter_tier,
    record_detected_tier,
)
from ppma.hyper_agent.adapters.harnesses.workspace import WorkspaceHarness
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest
from ppma.hyper_agent.ports.harness import (
    Budget,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    Harness,
)
from ppma.hyper_agent.ports.money import MoneyPolicy
from ppma.hyper_agent.ports.trust import EngineTrust, TrustLevel
from ppma.hyper_agent.ports.types import EngineIdentity, ModelProvenance, Usage

CLOUD = EngineTrust.of(TrustLevel.CLOUD)
LOCAL = EngineTrust.of(TrustLevel.LOCAL)


def _cli(
    kind: str,
    *,
    checked_in: bool = True,
    available: bool = True,
    trust: EngineTrust = LOCAL,
    model: str | None = None,
    models: tuple[str, ...] = (),
    tier: int | None = None,
    detected_tier: int | None = None,
    model_tiers: Mapping[str, int] | None = None,
    detected_model_tiers: Mapping[str, int] | None = None,
) -> Candidate:
    return Candidate(
        id=kind,
        kind=kind,
        available=available,
        checked_in=checked_in,
        workspace=True,
        trust=trust,
        model=model,
        models=models,
        tier=tier,
        detected_tier=detected_tier,
        model_tiers=model_tiers or {},
        detected_model_tiers=detected_model_tiers or {},
    )


def _openai(
    agent_id: str = "main",
    *,
    checked_in: bool = True,
    available: bool = True,
    trust: EngineTrust = CLOUD,
    model: str | None = "slot-model",
    agent: Agent | None = None,
    tier: int | None = None,
    detected_tier: int | None = None,
) -> Candidate:
    return Candidate(
        id=agent_id,
        kind="openai",
        available=available,
        checked_in=checked_in,
        workspace=False,
        trust=trust,
        model=model,
        agent=agent if agent is not None else RecordingAgent("unused"),
        tier=tier,
        detected_tier=detected_tier,
    )


class RecordingAgent:
    """A stand-in engine: answers the mission ask and records what it was asked."""

    def __init__(self, label: str) -> None:
        self.label = label
        self.requests: list[AskRequest] = []

    @property
    def name(self) -> str:
        return self.label

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.requests.append(request)
        return AskAnswer(
            text=None,
            json={
                "outcome": "completed",
                "report": f"ran on {self.label}",
                "evidence": [],
                "proposed": {"commands": [], "plan": None},
            },
            options=None,
            calibrated=False,
            provenance=ModelProvenance(adapter=self.label, model=None, at=datetime.now(UTC)),
            usage=Usage(),
        )


class StubCliAgent:
    """Stand-in for ``CliAgent``: records how the roster built it, answers like an engine."""

    built: ClassVar[list["StubCliAgent"]] = []

    def __init__(
        self,
        kind: str,
        *,
        model: str | None = None,
        clock: object = None,
        hidden: object = (),
        files: object = None,
        command: str | None = None,
        run: object = None,
        sandbox: object = None,
        cwd: Path | None = None,
        workspace: bool = False,
    ) -> None:
        self.kind = kind
        self.model = model
        self.cwd = cwd
        self.workspace = workspace
        self.inner = RecordingAgent(f"cli-{kind}")
        StubCliAgent.built.append(self)

    @property
    def name(self) -> str:
        return self.inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        return await self.inner.ask(request)


class FixedSource:
    """A roster source the test mutates between runs (a check-in without a restart)."""

    def __init__(self, candidates: list[Candidate]) -> None:
        self.candidates = candidates

    async def dispatch_candidates(self) -> list[Candidate]:
        return list(self.candidates)


class StubHarness:
    """The fallback: records the envelope and answers like today's main-agent ask."""

    def __init__(self) -> None:
        self.ran: list[DispatchEnvelope] = []

    @property
    def name(self) -> str:
        return "stub"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        self.ran.append(envelope)
        return _result(envelope, "fallback ran")


class NamedHarness(StubHarness):
    """A fallback that already names its engine: the roster must not overwrite it."""

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        return replace(await super().run(envelope), engine="its-own", trust_generation=7)


def _result(envelope: DispatchEnvelope, report: str) -> DispatchResult:
    return DispatchResult(
        dispatch_id=envelope.dispatch_id,
        outcome=DispatchOutcome.COMPLETED,
        report=report,
        evidence=(),
        artifacts=(),
        log="",
        proposed_delta=None,
        usage=Usage(),
        provenance=ModelProvenance(adapter="stub", model=None, at=datetime.now(UTC)),
    )


def _envelope(
    *,
    difficulty: str = "medium",
    sensitivity: frozenset[str] | None = frozenset({"general"}),
    workspace: Path | None = None,
) -> DispatchEnvelope:
    return DispatchEnvelope(
        dispatch_id="dispatch-1",
        goal="G",
        completion_criteria=(),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=60),
        deadline=None,
        stop_conditions=(),
        workspace=workspace or Path("/tmp/dispatch-1"),
        sensitivity=sensitivity,
        difficulty=difficulty,
        instructions=MISSION_FRAMING,
        answer_schema=MISSION_ANSWER_SCHEMA,
    )


# ------------------------------------------------------------------ choose


@pytest.mark.parametrize(
    ("difficulty", "model", "effort"),
    [("easy", "haiku", "low"), ("medium", "sonnet", "medium"), ("hard", "opus", "high")],
)
def test_choose_maps_claude_code_model_and_effort_by_difficulty(
    difficulty: str, model: str, effort: str
) -> None:
    choice = choose([_cli("claude-code")], difficulty, frozenset({"general"}))
    assert choice is not None
    assert (choice.kind, choice.model, choice.effort) == ("claude-code", model, effort)
    assert engine_of(choice) == f"claude-code:{model}"


def test_choose_returns_none_when_nothing_is_checked_in() -> None:
    assert choose([_cli("claude-code", checked_in=False)], "hard", None) is None
    assert choose([], "hard", None) is None


def test_choose_skips_unavailable_candidates() -> None:
    candidates = [_cli("claude-code", available=False), _openai()]
    choice = choose(candidates, "hard", frozenset({"general"}))
    assert choice is not None
    assert choice.kind == "openai"
    assert choose([_cli("claude-code", available=False)], "hard", None) is None


@pytest.mark.parametrize("difficulty", ["easy", "medium", "hard"])
def test_choose_prefers_a_workspace_cli_over_an_openai_engine(difficulty: str) -> None:
    choice = choose([_openai(), _cli("codex")], difficulty, frozenset({"general"}))
    assert choice is not None
    assert choice.kind == "codex"


@pytest.mark.parametrize("difficulty", ["medium", "hard"])
def test_choose_prefers_claude_code_then_codex_then_opencode(difficulty: str) -> None:
    candidates = [_cli("opencode"), _cli("codex"), _cli("claude-code")]
    for expected in ("claude-code", "codex", "opencode"):
        choice = choose(candidates, difficulty, frozenset({"general"}))
        assert choice is not None
        assert choice.kind == expected
        candidates = [item for item in candidates if item.id != expected]


def test_choose_easy_prefers_opencode_over_codex_over_claude_code() -> None:
    candidates = [_cli("claude-code"), _cli("codex"), _cli("opencode")]
    for expected in ("opencode", "codex", "claude-code"):
        choice = choose(candidates, "easy", frozenset({"general"}))
        assert choice is not None
        assert choice.kind == expected
        candidates = [item for item in candidates if item.id != expected]


def test_choose_excludes_a_candidate_whose_trust_does_not_clear_the_sensitivity() -> None:
    cloud = _cli("claude-code", trust=CLOUD)
    # A named sensitive label the engine is not cleared for...
    assert choose([cloud], "hard", frozenset({"health"})) is None
    # ...and an unstamped envelope, which counts as every sensitive label.
    assert choose([cloud], "hard", None) is None
    local = _cli("claude-code", trust=LOCAL)
    assert choose([local], "hard", frozenset({"health", "personal"})) is not None
    cleared = _openai(trust=LOCAL)
    assert choose([cloud, cleared], "hard", frozenset({"financial"})) is not None


def test_choose_keeps_the_configured_model_for_codex_and_openai() -> None:
    choice = choose([_cli("codex", model="cfg-model")], "easy", frozenset({"general"}))
    assert choice is not None
    assert choice.model == "cfg-model"
    assert engine_of(choice) == "codex:cfg-model"
    choice = choose([_openai(model="slot-model")], "hard", frozenset({"general"}))
    assert choice is not None
    assert engine_of(choice) == "openai@main:slot-model"


@pytest.mark.parametrize(
    ("difficulty", "models", "expected"),
    [
        ("easy", ("vendor/big-pro", "vendor/flash-mini"), "vendor/flash-mini"),
        ("easy", ("vendor/x-lite", "vendor/flash", "vendor/small"), "vendor/x-lite"),
        ("hard", ("vendor/flash-mini", "vendor/gpt-pro"), "vendor/gpt-pro"),
        ("hard", ("vendor/a", "vendor/b-max"), "vendor/b-max"),
        ("medium", ("vendor/pro", "vendor/mini"), "vendor/pro"),
        ("easy", ("vendor/none-match",), None),
        ("hard", ("vendor/none-match",), None),
        ("easy", (), None),
        ("hard", (), None),
    ],
)
def test_choose_picks_the_opencode_model_by_name(
    difficulty: str, models: tuple[str, ...], expected: str | None
) -> None:
    choice = choose([_cli("opencode", models=models)], difficulty, frozenset({"general"}))
    assert choice is not None
    assert choice.model == expected
    if expected is None and models:
        assert choice.effort_unmet is True


def test_choose_reads_an_unreadable_difficulty_as_medium() -> None:
    choice = choose([_cli("claude-code")], "brutal", frozenset({"general"}))
    assert choice is not None
    assert (choice.model, choice.effort) == ("sonnet", "medium")
    assert choose([_cli("claude-code")], "brutal", frozenset({"general"})) == choose(
        [_cli("claude-code")], "medium", frozenset({"general"})
    )


# ------------------------------------------------------------- the Worker preference
def _engine(kind: str, model: str | None = None, generation: int = 0) -> tuple[str, int]:
    """A preferred engine identity, and the trust generation recorded beside it (#1054)."""
    return (f"{kind}:{model}" if model else kind), generation


def test_choose_keeps_the_worker_engine_and_model_when_it_qualifies() -> None:
    preferred = _engine("claude-code", "sonnet", LOCAL.generation)
    choice = choose([_cli("claude-code")], "medium", frozenset({"general"}), *preferred)
    assert choice is not None
    assert (choice.kind, choice.model, choice.trust_generation) == (
        "claude-code",
        "sonnet",
        LOCAL.generation,
    )
    # Effort follows the new dispatch even when the engine and model are kept.
    easier = choose([_cli("claude-code")], "easy", frozenset({"general"}), *preferred)
    assert easier is not None
    assert (easier.model, easier.effort) == ("sonnet", "low")


def test_choose_keeps_a_stronger_model_for_an_easier_dispatch() -> None:
    preferred = _engine("claude-code", "opus", LOCAL.generation)
    choice = choose([_cli("claude-code")], "easy", frozenset({"general"}), *preferred)
    assert choice is not None
    assert (choice.model, choice.effort) == ("opus", "low")


def test_choose_refuses_a_preference_whose_engine_is_unavailable_or_unchecked() -> None:
    preferred = _engine("claude-code", "sonnet", LOCAL.generation)
    # Not checked in: the roster picks from what is left.
    candidates = [_cli("claude-code", checked_in=False), _cli("codex")]
    choice = choose(candidates, "medium", frozenset({"general"}), *preferred)
    assert choice is not None
    assert choice.kind == "codex"
    # Unavailable: same.
    candidates = [_cli("claude-code", available=False), _openai()]
    choice = choose(candidates, "medium", frozenset({"general"}), *preferred)
    assert choice is not None
    assert choice.kind == "openai"
    # Nothing usable: the preference cannot conjure an engine.
    assert choose([_cli("claude-code", checked_in=False)], "medium", None, *preferred) is None


def test_choose_refuses_a_preference_not_cleared_for_the_dispatch_labels() -> None:
    preferred = _engine("claude-code", "sonnet", CLOUD.generation)
    candidates = [_cli("claude-code", trust=CLOUD), _cli("codex", trust=LOCAL)]
    choice = choose(candidates, "medium", frozenset({"health"}), *preferred)
    assert choice is not None
    assert choice.kind == "codex", "the cleared engine wins over the uncleared preference"


def test_choose_refuses_a_preferred_model_below_the_difficulty_tier() -> None:
    preferred = _engine("claude-code", "haiku", LOCAL.generation)
    choice = choose([_cli("claude-code")], "hard", frozenset({"general"}), *preferred)
    assert choice is not None
    assert (choice.model, choice.effort) == ("opus", "high")


def test_a_hard_dispatch_is_never_downgraded_to_keep_a_worker() -> None:
    candidates = [_cli("claude-code"), _cli("codex"), _cli("opencode", models=("vendor/pro",))]
    for kind, model in (("opencode", "vendor/pro"), ("codex", None), ("claude-code", "sonnet")):
        preferred = _engine(kind, model, LOCAL.generation)
        choice = choose(candidates, "hard", frozenset({"general"}), *preferred)
        assert choice is not None
        assert choice.kind == "claude-code", f"{kind} is a lower kind for a hard dispatch"
        assert choice.model == "opus"


def test_choose_refuses_a_preference_whose_trust_generation_changed() -> None:
    changed = LOCAL.generation + 1
    preferred = _engine("claude-code", "sonnet", changed)
    choice = choose([_cli("claude-code")], "medium", frozenset({"general"}), *preferred)
    assert choice is not None
    assert choice.trust_generation == LOCAL.generation
    # The engine kind is unchanged, so the roster's own pick is the same; only the generation
    # moved, which the Core reports as a trust reset.
    assert choice.model == "sonnet"


def test_choose_ignores_a_preference_with_an_unknown_engine() -> None:
    choice = choose(
        [_cli("claude-code")], "medium", frozenset({"general"}), *_engine("ghost", "x", 0)
    )
    assert choice is not None
    assert choice.kind == "claude-code"


def test_choose_keeps_the_slot_that_runs_the_preferred_model() -> None:
    """Two slots of one kind: the preference is the one that runs its model, not the first."""
    candidates = [_openai("a", model="m1"), _openai("b", model="m2")]
    preferred = _engine("openai", "m2", CLOUD.generation)
    choice = choose(candidates, "easy", frozenset({"general"}), *preferred)
    assert choice is not None
    assert (choice.id, choice.model) == ("b", "m2")


def test_choose_keeps_the_slot_a_worker_ran_on_when_two_slots_share_a_model() -> None:
    """Two openai slots with one model: the engine string names the slot, so the kept one is the
    slot the Worker ran on, not the first listed (#1052 F1)."""
    candidates = [_openai("a", model="m"), _openai("b", model="m")]
    ran = choose([candidates[1]], "easy", frozenset({"general"}))
    assert ran is not None
    assert engine_of(ran) == "openai@b:m"
    choice = choose(candidates, "easy", frozenset({"general"}), engine_of(ran), CLOUD.generation)
    assert choice is not None
    assert (choice.id, choice.model) == ("b", "m")


def test_choose_does_not_keep_an_engine_that_cannot_run_the_preferred_model() -> None:
    """A model the engine no longer lists is no preference: the roster picks as usual."""
    candidates = [_cli("claude-code"), _cli("opencode", models=("vendor/other",))]
    preferred = _engine("opencode", "vendor/gone", LOCAL.generation)
    choice = choose(candidates, "medium", frozenset({"general"}), *preferred)
    assert choice is not None
    assert (choice.kind, choice.model) == ("claude-code", "sonnet")


# ------------------------------------------------------------------ RosterHarness


def _harness(
    source: FixedSource,
    *,
    claude_calls: list[tuple[Path, str | None]] | None = None,
    fallback: StubHarness | None = None,
    repos: tuple[str, ...] = (),
    code: bool = False,
    money: MoneyPolicy | None = None,
) -> tuple[RosterHarness, StubHarness]:
    stub = fallback if fallback is not None else StubHarness()
    calls = claude_calls if claude_calls is not None else []

    def claude(workspace: Path, model: str | None) -> Agent:
        calls.append((workspace, model))
        return RecordingAgent("claude-code")

    harness = RosterHarness(
        source,
        stub,
        clock=lambda: datetime.now(UTC),
        claude=claude,
        cli_sandbox=lambda kind, workspace: lambda argv, hidden, *, environ: tuple(argv),
        hidden=(),
        repos=repos,
        code=code,
        money=money,
    )
    return harness, stub


@pytest.mark.anyio
async def test_roster_runs_a_claude_code_dispatch_in_its_workspace(tmp_path: Path) -> None:
    claude_calls: list[tuple[Path, str | None]] = []
    source = FixedSource([_cli("claude-code")])
    harness, fallback = _harness(source, claude_calls=claude_calls)
    envelope = _envelope(difficulty="easy", workspace=tmp_path)
    result = await harness.run(envelope)
    assert (result.engine, result.trust_generation) == ("claude-code:haiku", LOCAL.generation)
    assert (result.model, result.trust_generation) == ("haiku", LOCAL.generation)
    assert result.report == "ran on claude-code"
    assert result.provenance.adapter == "workspace:claude-code", "the agent that ran is named"
    assert claude_calls == [(tmp_path, "haiku")]
    assert not fallback.ran


@pytest.mark.anyio
async def test_roster_runs_codex_and_opencode_dispatches_as_workspace_clis(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    StubCliAgent.built.clear()
    monkeypatch.setattr(roster, "CliAgent", StubCliAgent)
    envelope = _envelope(difficulty="hard", workspace=tmp_path)
    harness, _fallback = _harness(FixedSource([_cli("codex")]))
    result = await harness.run(envelope)
    assert (result.engine, result.trust_generation) == ("codex", LOCAL.generation)
    assert result.report == "ran on cli-codex"
    (built,) = StubCliAgent.built
    assert (built.kind, built.cwd, built.workspace, built.model) == ("codex", tmp_path, True, None)

    StubCliAgent.built.clear()
    source = FixedSource([_cli("opencode", models=("vendor/mini", "vendor/pro"))])
    harness, _fallback = _harness(source)
    envelope = _envelope(difficulty="easy", workspace=tmp_path)
    result = await harness.run(envelope)
    assert (result.engine, result.trust_generation) == (
        "opencode:vendor/mini",
        LOCAL.generation,
    )
    (built,) = StubCliAgent.built
    assert (built.kind, built.cwd, built.workspace) == ("opencode", tmp_path, True)
    assert built.model == "vendor/mini"


@pytest.mark.anyio
async def test_roster_runs_an_openai_slot_as_one_ask_of_its_agent() -> None:
    agent = RecordingAgent("slot-engine")
    source = FixedSource([_openai(agent=agent, model="slot-model")])
    harness, fallback = _harness(source)
    result = await harness.run(_envelope(difficulty="medium"))
    assert (result.engine, result.trust_generation) == (
        "openai@main:slot-model",
        CLOUD.generation,
    )
    assert result.report == "ran on slot-engine"
    assert result.provenance.adapter == "ask:slot-engine"
    assert not fallback.ran


@pytest.mark.anyio
async def test_roster_pins_the_chosen_effort_on_the_mission_ask() -> None:
    agent = RecordingAgent("slot-engine")
    source = FixedSource([_openai(agent=agent)])
    harness, _fallback = _harness(source)
    await harness.run(_envelope(difficulty="hard"))
    assert agent.requests[0].budget.effort == "high"


@pytest.mark.anyio
async def test_roster_falls_back_when_no_candidate_is_checked_in() -> None:
    source = FixedSource([_cli("claude-code", checked_in=False), _openai(checked_in=False)])
    harness, fallback = _harness(source)
    envelope = _envelope(difficulty="medium")
    result = await harness.run(envelope)
    # #1054: the fallback names its engine, so a Worker records the run and resets on a switch.
    assert (result.engine, result.model, result.trust_generation) == ("fallback", None, 0)
    assert result.report == "fallback ran"
    assert fallback.ran == [envelope]


@pytest.mark.anyio
async def test_a_fallback_run_names_the_engine_it_is_configured_as() -> None:
    """Bootstrap knows the fallback is one engine (``--agent claude-code``); it says so."""
    source = FixedSource([])
    stub = StubHarness()
    harness = RosterHarness(
        source,
        stub,
        clock=lambda: datetime.now(UTC),
        claude=lambda workspace, model: RecordingAgent("unused"),
        cli_sandbox=lambda kind, workspace: lambda argv, hidden, *, environ: tuple(argv),
        fallback_engine=FallbackEngine(
            kind="claude-code", model="opus", trust_generation=LOCAL.generation
        ),
    )
    result = await harness.run(_envelope(difficulty="hard"))
    assert (result.engine, result.model, result.trust_generation) == (
        "claude-code:opus",
        "opus",
        LOCAL.generation,
    )
    assert result.report == "fallback ran"


@pytest.mark.anyio
async def test_a_callable_fallback_engine_is_read_before_each_run() -> None:
    """The configured main engine can change at runtime (#1054 F2): each run names the current."""
    engines = iter(
        [
            FallbackEngine(kind="claude-code", model="sonnet", trust_generation=1),
            FallbackEngine(kind="claude-code", model="opus", trust_generation=2),
        ]
    )
    harness = RosterHarness(
        FixedSource([]),
        StubHarness(),
        clock=lambda: datetime.now(UTC),
        claude=lambda workspace, model: RecordingAgent("unused"),
        cli_sandbox=lambda kind, workspace: lambda argv, hidden, *, environ: tuple(argv),
        fallback_engine=lambda: next(engines),
    )
    first = await harness.run(_envelope(difficulty="medium"))
    second = await harness.run(_envelope(difficulty="medium"))
    assert (first.engine, first.model, first.trust_generation) == (
        "claude-code:sonnet",
        "sonnet",
        1,
    )
    assert (second.engine, second.model, second.trust_generation) == (
        "claude-code:opus",
        "opus",
        2,
    )


@pytest.mark.anyio
async def test_a_fallback_run_records_the_engine_configured_before_it_started() -> None:
    """A live settings change mid-mission must not rename the engine that answered (#1054 F3)."""
    current = [FallbackEngine(kind="claude-code", model="sonnet", trust_generation=1)]

    class Switching(StubHarness):
        async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
            result = await super().run(envelope)
            current[0] = FallbackEngine(kind="claude-code", model="opus", trust_generation=2)
            return result

    harness = RosterHarness(
        FixedSource([]),
        Switching(),
        clock=lambda: datetime.now(UTC),
        claude=lambda workspace, model: RecordingAgent("unused"),
        cli_sandbox=lambda kind, workspace: lambda argv, hidden, *, environ: tuple(argv),
        fallback_engine=lambda: current[0],
    )
    result = await harness.run(_envelope(difficulty="medium"))
    assert (result.engine, result.model, result.trust_generation) == (
        "claude-code:sonnet",
        "sonnet",
        1,
    )


def test_a_fallback_openai_slot_keeps_its_slot_in_the_identity() -> None:
    assert FallbackEngine(kind="openai", slot="main", model="m").engine == "openai@main:m"
    assert FallbackEngine(kind="claude-code", slot="claude-code").engine == "claude-code"


@pytest.mark.anyio
async def test_a_fallback_that_names_its_own_engine_keeps_it() -> None:
    source = FixedSource([])
    result = await RosterHarness(
        source,
        NamedHarness(),
        clock=lambda: datetime.now(UTC),
        claude=lambda workspace, model: RecordingAgent("unused"),
        cli_sandbox=lambda kind, workspace: lambda argv, hidden, *, environ: tuple(argv),
    ).run(_envelope(difficulty="medium"))
    assert (result.engine, result.trust_generation) == ("its-own", 7)


@pytest.mark.anyio
async def test_a_check_in_reaches_the_next_dispatch_without_a_restart() -> None:
    source = FixedSource([_cli("claude-code", checked_in=False)])
    harness, fallback = _harness(source)
    first = await harness.run(_envelope(difficulty="medium"))
    assert first.report == "fallback ran"
    source.candidates = [replace(source.candidates[0], checked_in=True)]
    second = await harness.run(_envelope(difficulty="medium"))
    assert second.report == "ran on claude-code"
    assert (second.engine, second.trust_generation) == ("claude-code:sonnet", LOCAL.generation)
    assert len(fallback.ran) == 1


@pytest.mark.anyio
async def test_roster_does_not_send_to_an_engine_that_is_not_cleared(tmp_path: Path) -> None:
    """``choose`` excludes a candidate whose trust does not clear the envelope's sensitivity,
    so the fallback answers and nothing is sent to an uncleared engine (ADR-0033)."""
    claude_calls: list[tuple[Path, str | None]] = []
    source = FixedSource([_cli("claude-code", trust=CLOUD)])
    harness, fallback = _harness(source, claude_calls=claude_calls)
    envelope = _envelope(difficulty="medium", sensitivity=frozenset({"health"}))
    result = await harness.run(envelope)
    assert result.report == "fallback ran"
    assert claude_calls == []
    assert fallback.ran == [envelope]

    # A local engine is cleared for every sensitive label and runs the dispatch.
    source.candidates = [_cli("claude-code", trust=LOCAL)]
    result = await harness.run(
        _envelope(difficulty="medium", sensitivity=frozenset({"health"}), workspace=tmp_path)
    )
    assert result.report == "ran on claude-code"
    assert len(fallback.ran) == 1


def test_engine_of_formats_kind_model_and_effort() -> None:
    choice = Choice(id="codex", kind="codex", model=None, effort="medium")
    assert engine_of(choice) == "codex"
    choice = Choice(id="x", kind="openai", model="m", effort="high", trust_generation=7)
    assert engine_of(choice) == "openai@x:m"


def test_a_pinned_claude_code_model_wins_over_the_difficulty_alias() -> None:
    """#860 review F7: ``--agent-model`` still reaches missions under ``--agent claude-code``."""
    for difficulty in ("easy", "medium", "hard"):
        choice = choose(
            [_cli("claude-code", model="claude-pinned")], difficulty, frozenset({"general"})
        )
        assert choice is not None
        assert choice.model == "claude-pinned"


@pytest.mark.anyio
async def test_decide_capabilities_follow_check_in_and_are_vendor_free() -> None:
    source = FixedSource([_cli("codex", checked_in=False), _openai()])
    harness, _ = _harness(source)
    # The decide hint must not promise workspace tools from an unchecked CLI or from
    # an engine that could be refused if the dispatch adds unknown sensitive sources.
    no_workspace = await harness.capabilities(frozenset({"general"}))
    assert "depends on mission sensitivity" in no_workspace
    assert "can research and draft only" in no_workspace

    source.candidates = [_cli("claude-code"), _openai()]
    files_only = await harness.capabilities(frozenset({"general"}))
    assert "easy: can read and edit files and run commands; native web tools" in files_only
    assert "hard: can read and edit files and run commands; native web tools" in files_only
    assert "persistent artifact store" in files_only
    assert "historical capability failures" in files_only
    assert "does not require a repository checkout" in files_only

    source.candidates = [_cli("opencode")]
    shell = await harness.capabilities(frozenset({"general"}))
    assert "medium: can read and edit files and run commands" in shell
    assert "no repository checkout" in shell
    assert "proposal for Core review" in shell
    assert not shell.startswith("Mission capabilities")
    for statement in (no_workspace, files_only, shell):
        for vendor in ("claude-code", "codex", "opencode", "openai"):
            assert vendor not in statement

    source.candidates = [_cli("codex", checked_in=False)]
    assert "no checked-in engine qualifies" in await harness.capabilities(frozenset({"general"}))


@pytest.mark.anyio
async def test_decide_capabilities_name_the_approved_repositories() -> None:
    """#862: the decide hint tells the Commander what a mission can check out, and no more."""
    source = FixedSource([_cli("claude-code")])
    harness, _ = _harness(source, repos=("owner/repo",))
    hint = await harness.capabilities(frozenset({"general"}))
    assert "owner-approved repository" in hint
    assert "`repo/`" in hint
    assert "owner/repo" in hint
    assert "no Git history or credentials" in hint
    plain, _ = _harness(FixedSource([_cli("claude-code")]))
    without = await plain.capabilities(frozenset({"general"}))
    assert "owner/repo" not in without
    assert "workspaces start empty" in without


@pytest.mark.anyio
async def test_code_capabilities_advertise_local_commits_but_no_push() -> None:
    """#1466: the hint follows the owner's opt-in; read-only checkout stays the default."""
    source = FixedSource([_cli("claude-code")])
    harness, _ = _harness(source, repos=("owner/repo",), code=True)
    hint = await harness.capabilities(frozenset({"general"}))
    assert "shallow clone" in hint
    assert "and make local commits on a `mission/" in hint
    assert "cannot push" in hint

    read_only, _ = _harness(FixedSource([_cli("claude-code")]), repos=("owner/repo",))
    plain = await read_only.capabilities(frozenset({"general"}))
    assert "can read and edit files and run commands" in plain
    assert "no Git history or credentials" in plain
    assert "run commands and make local commits" not in plain


@pytest.mark.anyio
async def test_code_capabilities_name_the_fallback_as_command_capable() -> None:
    harness = RosterHarness(
        FixedSource([]),
        WorkspaceHarness(
            lambda workspace: RecordingAgent("x"),
            clock=lambda: datetime.now(UTC),
            runs_commands=True,
        ),
        clock=lambda: datetime.now(UTC),
        claude=lambda workspace, model: RecordingAgent("claude-code"),
        cli_sandbox=lambda kind, workspace: lambda argv, hidden, *, environ: tuple(argv),
        repos=("owner/repo",),
        code=True,
    )
    hint = await harness.capabilities(frozenset({"general"}))
    assert "in an approved repository, run commands and commit locally" in hint


@pytest.mark.anyio
async def test_a_fallback_that_declares_no_commands_is_not_advertised_as_one() -> None:
    """#1466 F3: the hint follows the harness's declared ability, not its class."""
    harness = RosterHarness(
        FixedSource([]),
        WorkspaceHarness(lambda workspace: RecordingAgent("x"), clock=lambda: datetime.now(UTC)),
        clock=lambda: datetime.now(UTC),
        claude=lambda workspace, model: RecordingAgent("claude-code"),
        cli_sandbox=lambda kind, workspace: lambda argv, hidden, *, environ: tuple(argv),
    )
    hint = await harness.capabilities(frozenset({"general"}))
    assert "the fallback can read and edit workspace files (subject to its own clearance)" in hint
    assert "run commands" not in hint


@pytest.mark.anyio
async def test_code_capabilities_do_not_promise_commands_without_a_command_engine() -> None:
    """#1466 F6: the checkout paragraph follows the same declared ability as the level hints."""
    harness = RosterHarness(
        FixedSource([]),
        WorkspaceHarness(lambda workspace: RecordingAgent("x"), clock=lambda: datetime.now(UTC)),
        clock=lambda: datetime.now(UTC),
        claude=lambda workspace, model: RecordingAgent("claude-code"),
        cli_sandbox=lambda kind, workspace: lambda argv, hidden, *, environ: tuple(argv),
        repos=("owner/repo",),
        code=True,
    )
    hint = await harness.capabilities(frozenset({"general"}))
    assert "shallow clone" in hint
    assert "cannot run tests or commit locally" in hint
    assert "make local commits on a `mission/" not in hint


@pytest.mark.anyio
async def test_code_capabilities_do_not_promise_file_access_without_a_workspace_engine() -> None:
    """#1466 F7: a text-only fallback cannot read the checkout the hint describes."""
    from ppma.hyper_agent.adapters.harnesses.ask import AskHarness

    harness = RosterHarness(
        FixedSource([]),
        AskHarness(RecordingAgent("text"), clock=lambda: datetime.now(UTC)),
        clock=lambda: datetime.now(UTC),
        claude=lambda workspace, model: RecordingAgent("claude-code"),
        cli_sandbox=lambda kind, workspace: lambda argv, hidden, *, environ: tuple(argv),
        repos=("owner/repo",),
        code=True,
    )
    hint = await harness.capabilities(frozenset({"general"}))
    assert "shallow clone" in hint
    assert "no engine this deployment can dispatch to can read or edit it" in hint
    assert "may read and edit" not in hint


@pytest.mark.anyio
async def test_decide_capabilities_report_the_chosen_engine_at_each_difficulty() -> None:
    # #1466: both native CLI engines can execute; only advertise their actual capabilities.
    source = FixedSource([_cli("claude-code"), _cli("codex")])
    harness, _ = _harness(source)
    hint = await harness.capabilities(frozenset({"general"}))
    assert "easy: can read and edit files and run commands" in hint
    assert "medium: can read and edit files and run commands; native web tools" in hint
    assert "hard: can read and edit files and run commands; native web tools" in hint
    assert "medium: can read and edit files and run commands" in hint


@pytest.mark.anyio
async def test_decide_capabilities_do_not_advertise_unavailable_or_uncleared_engines() -> None:
    source = FixedSource(
        [
            _cli("codex", available=False),
            _cli("opencode", trust=CLOUD),
            _openai(trust=LOCAL),
        ]
    )
    harness, _ = _harness(source)
    assert "can research and draft only" in await harness.capabilities(frozenset({"health"}))
    source.candidates = [_cli("opencode", trust=CLOUD)]
    assert "no checked-in engine qualifies" in await harness.capabilities(frozenset({"health"}))

    # F2: even when decide has only general labels, a subsequent dispatch could have
    # sensitivity=None (all-sensitive). Capabilities must be conditional, not guaranteed.
    conditional = await harness.capabilities(frozenset({"general"}))
    assert "depends on mission sensitivity" in conditional
    assert "the selected tool capability is not guaranteed until dispatch" in conditional
    assert "can read and edit files and run commands" in conditional
    source.candidates = [_cli("opencode", trust=LOCAL)]
    assert "run commands" in await harness.capabilities(frozenset({"general"}))


@pytest.mark.anyio
async def test_decide_capabilities_qualify_the_engine_when_clearances_change_ranking() -> None:
    # F4: with only general data, a file-only CLI wins; for sensitive data,
    # that CLI is excluded and a command-capable CLI wins instead.
    source = FixedSource([_cli("claude-code", trust=CLOUD), _cli("codex", trust=LOCAL)])
    harness, _ = _harness(source)
    hint = await harness.capabilities(frozenset({"general"}))
    assert "medium: depends on mission sensitivity" in hint
    assert "can read and edit files and run commands; native web tools" in hint
    assert "can read and edit files and run commands" in hint
    assert "the selected tool capability is not guaranteed until dispatch" in hint
    assert ") OR (" in hint
    assert "medium: can read and edit files and run commands" not in hint


@pytest.mark.anyio
async def test_decide_capabilities_describe_each_configured_fallback() -> None:
    # F5: a checked-in CLI may be excluded while a workspace fallback still
    # has file tools. The URL fallback has no workspace tools.
    from ppma.hyper_agent.adapters.harnesses.ask import AskHarness
    from ppma.hyper_agent.adapters.harnesses.workspace import WorkspaceHarness
    from ppma.hyper_agent.ports.harness import Harness

    source = FixedSource([_cli("claude-code", trust=CLOUD)])

    def now() -> datetime:
        return datetime.now(UTC)

    def with_fallback(fallback: Harness) -> RosterHarness:
        return RosterHarness(
            source,
            fallback,
            clock=now,
            claude=lambda workspace, model: RecordingAgent("unused"),
            cli_sandbox=lambda kind, workspace: lambda argv, hidden, *, environ: tuple(argv),
        )

    workspace = WorkspaceHarness(lambda path: RecordingAgent("workspace"), clock=now)
    workspace_hint = await with_fallback(workspace).capabilities(frozenset({"health"}))
    assert "fallback can read and edit workspace files" in workspace_hint
    assert "subject to its own clearance" in workspace_hint
    # #1466 F3: this factory wraps an agent with no tools, so no command claim is made.
    assert "run commands" not in workspace_hint

    url_only = AskHarness(RecordingAgent("url"), clock=now)
    url_hint = await with_fallback(url_only).capabilities(frozenset({"health"}))
    assert "text-only fallback can research and draft" in url_hint


@pytest.mark.anyio
async def test_a_follow_up_stays_on_the_worker_model(tmp_path: Path) -> None:
    """#1006 done-when: the envelope's preference reaches the roster and the result names it."""
    claude_calls: list[tuple[Path, str | None]] = []
    harness, _fallback = _harness(FixedSource([_cli("claude-code")]), claude_calls=claude_calls)
    preferred, generation = _engine("claude-code", "opus", LOCAL.generation)
    envelope = replace(
        _envelope(difficulty="easy", workspace=tmp_path),
        preferred_engine=preferred,
        preferred_trust_generation=generation,
    )
    result = await harness.run(envelope)
    assert claude_calls == [(tmp_path, "opus")]
    assert result.engine == preferred, "the same engine: the Core sees no engine change"
    assert (result.model, result.trust_generation) == ("opus", LOCAL.generation)


@pytest.mark.anyio
async def test_an_engine_stored_with_a_trust_suffix_still_names_the_same_engine(
    tmp_path: Path,
) -> None:
    """An older Worker stored `` trust=<n>`` inside the string; the roster reads past it."""
    claude_calls: list[tuple[Path, str | None]] = []
    harness, _fallback = _harness(FixedSource([_cli("claude-code")]), claude_calls=claude_calls)
    envelope = replace(
        _envelope(difficulty="medium", workspace=tmp_path),
        preferred_engine="claude-code:sonnet trust=1763445118",
        preferred_trust_generation=LOCAL.generation,
    )
    result = await harness.run(envelope)
    assert claude_calls == [(tmp_path, "sonnet")]
    assert (result.engine, result.model) == ("claude-code:sonnet", "sonnet")


def test_a_legacy_generation_in_the_engine_string_still_gates_the_keep() -> None:
    """A dispatch record from the previous build carries the pin only in the string (#1054 F4)."""
    kept = choose(
        [_cli("claude-code")],
        "easy",
        frozenset({"general"}),
        f"claude-code:opus trust={LOCAL.generation}",
        None,
    )
    assert kept is not None
    assert kept.model == "opus"
    moved = choose(
        [_cli("claude-code")],
        "easy",
        frozenset({"general"}),
        f"claude-code:opus trust={LOCAL.generation - 1}",
        None,
    )
    assert moved is not None
    assert moved.model == "haiku", "the pin moved: the roster does not keep the old engine"


# ------------------------------------------------------------------ a JiuwenSwarm candidate (#807)


def _a2a(*, checked_in: bool = True, harness: Harness | None = None) -> Candidate:
    return Candidate(
        id="main",
        kind=roster.JIUWENSWARM_KIND,
        available=True,
        checked_in=checked_in,
        workspace=False,
        trust=CLOUD,
        harness=harness if harness is not None else StubHarness(),
    )


@pytest.mark.anyio
async def test_a_jiuwenswarm_candidate_runs_through_its_own_harness(tmp_path: Path) -> None:
    own = StubHarness()
    harness, fallback = _harness(FixedSource([_a2a(harness=own)]))
    result = await harness.run(_envelope(workspace=tmp_path))
    assert len(own.ran) == 1, "the candidate's A2A harness answered, not a workspace CLI"
    assert fallback.ran == []
    assert result.engine == "jiuwenswarm-a2a@main"
    assert result.report == "fallback ran"  # the stub's own wording


@pytest.mark.anyio
async def test_a_jiuwenswarm_candidate_is_text_only_in_the_capability_hint() -> None:
    harness, _fallback = _harness(FixedSource([_a2a()]))
    hint = await harness.capabilities(frozenset({"general"}))
    assert "can research and draft only; no file editing or commands" in hint


@pytest.mark.anyio
async def test_a_mission_with_a_tool_scope_never_routes_to_a2a(tmp_path: Path) -> None:
    own = StubHarness()
    harness, fallback = _harness(FixedSource([_a2a(harness=own)]))
    result = await harness.run(replace(_envelope(workspace=tmp_path), tool_scope=("mail.send",)))
    assert own.ran == [], "a text-only engine is not offered a tool scope"
    assert len(fallback.ran) == 1
    assert result.report == "fallback ran"


@pytest.mark.anyio
@pytest.mark.parametrize(
    "changes",
    [
        {"stop_conditions": ("stop after the first tool call",)},
        {"budget": Budget(max_wall_seconds=60, max_tokens=100)},
        {"budget": Budget(max_wall_seconds=60, max_cost_usd=0.5)},
    ],
)
async def test_a_mission_a2a_always_refuses_never_routes_to_a2a(
    tmp_path: Path, changes: dict[str, Any]
) -> None:
    """A stop condition or a hard budget is refused at send time, so it is filtered first."""
    own = StubHarness()
    harness, fallback = _harness(FixedSource([_a2a(harness=own)]))
    result = await harness.run(replace(_envelope(workspace=tmp_path), **changes))
    assert own.ran == [], "a candidate that always refuses is not offered the dispatch"
    assert len(fallback.ran) == 1
    assert result.report == "fallback ran"


# ------------------------------------------------- a hard cost ceiling (#2118)

POLICY = MoneyPolicy(daily_ceiling_micro_usd=2_000_000, attempt_ceiling_micro_usd=20_000)
"""The owner's admission policy: with it, an ``openai`` ask can reserve a bounded attempt."""


def _harness_with_money(source: FixedSource) -> tuple[RosterHarness, StubHarness]:
    """The roster with the owner's policy configured, as bootstrap hands it one (#157)."""
    return _harness(source, money=POLICY)


def _with_money(source: FixedSource) -> RosterHarness:
    harness, _fallback = _harness_with_money(source)
    return harness


def _costed(difficulty: str = "medium", **changes: Any) -> DispatchEnvelope:
    """A dispatch of the conservative form the Core uses for an unattended Worker."""
    return replace(
        _envelope(difficulty=difficulty, **changes),
        space="space-1",
        budget=Budget(max_wall_seconds=60, max_cost_usd=0.5),
    )


def test_only_an_openai_slot_bounds_what_one_attempt_is_billed() -> None:
    assert _openai().bounds_one_attempt_cost
    for kind in (*roster.CLI_KINDS, roster.JIUWENSWARM_KIND):
        assert not Candidate(
            id=kind, kind=kind, available=True, checked_in=True, workspace=True, trust=LOCAL
        ).bounds_one_attempt_cost


@pytest.mark.anyio
async def test_a_capped_dispatch_goes_to_the_engine_that_can_bound_it() -> None:
    """Acceptance (#2118): ``claude-code`` is not chosen while a money-termed slot is available."""
    agent = RecordingAgent("slot-engine")
    source = FixedSource([_cli("claude-code"), _openai(agent=agent)])
    harness = _with_money(source)
    result = await harness.run(_costed())

    assert result.engine == "openai@main:slot-model"
    assert result.report == "ran on slot-engine"
    assert len(agent.requests) == 1
    assert agent.requests[0].money is not None, "the ask carried the ledger's terms"


@pytest.mark.anyio
async def test_a_capped_dispatch_no_cli_can_bound_is_refused_without_a_send() -> None:
    """Acceptance (#2118): with only CLIs checked in, nothing is asked and the outcome is budget."""
    agent = RecordingAgent("never-asked")
    source = FixedSource([_cli("claude-code"), _cli("codex"), _cli("opencode")])
    harness, fallback = _harness_with_money(source)
    result = await harness.run(_costed())

    assert result.outcome is DispatchOutcome.BUDGET_EXCEEDED
    assert result.log == (
        "a hard cost ceiling is set and no checked-in engine can bound one attempt; nothing was "
        "sent"
    )
    assert result.usage == Usage(), "nothing was spent, so nothing is claimed as reported"
    assert result.provenance.adapter == "roster"
    assert agent.requests == []
    assert fallback.ran == [], "the fallback is not sent either: the Core decides"
    assert result.engine == "fallback", "the engine the Core should attribute the refusal to"


@pytest.mark.anyio
async def test_without_ledger_terms_a_capped_dispatch_is_refused_before_a_send() -> None:
    """A deployment with no policy admits no capped mission, even on a slot that bounds one."""
    agent = RecordingAgent("never-asked")
    harness, fallback = _harness(FixedSource([_openai(agent=agent)]))
    result = await harness.run(_costed())

    assert result.outcome is DispatchOutcome.BUDGET_EXCEEDED
    assert "no ledger terms" in result.log
    assert agent.requests == []
    assert fallback.ran == []


@pytest.mark.anyio
async def test_without_a_ceiling_a_cli_is_chosen_exactly_as_before() -> None:
    """Acceptance (#2118): no cap, no change — even with a policy configured."""
    source = FixedSource([_cli("claude-code"), _openai()])
    harness = _with_money(source)
    result = await harness.run(_envelope(difficulty="medium"))
    assert result.engine == "claude-code:sonnet"


@pytest.mark.anyio
async def test_an_empty_roster_still_falls_back_under_a_cost_ceiling() -> None:
    """Nothing checked in is the fallback's case, as it always was (#2118 review)."""
    harness, fallback = _harness_with_money(FixedSource([]))
    result = await harness.run(_costed())
    assert result.report == "fallback ran"
    assert len(fallback.ran) == 1


@pytest.mark.anyio
async def test_an_unchecked_cli_does_not_make_a_capped_dispatch_a_refusal() -> None:
    """A candidate nobody checked in is not an engine the roster would have sent to."""
    harness, fallback = _harness_with_money(FixedSource([_cli("claude-code", checked_in=False)]))
    result = await harness.run(_costed())
    assert result.outcome is DispatchOutcome.COMPLETED
    assert len(fallback.ran) == 1


@pytest.mark.anyio
async def test_a_slot_the_choice_would_discard_does_not_defeat_the_refusal() -> None:
    """#2118 review F1: the refusal asks the same question the choice does.

    An ``openai`` slot that nobody checked in can bound one attempt on paper, but ``choose``
    never picks it. Counting it as servable made the capped dispatch fall through to the
    fallback, which then refuses at its own edge and records a model failure against an engine
    that was never asked.
    """
    agent = RecordingAgent("never-asked")
    source = FixedSource([_cli("claude-code"), _openai(agent=agent, checked_in=False)])
    harness, fallback = _harness_with_money(source)
    result = await harness.run(_costed())

    assert result.outcome is DispatchOutcome.BUDGET_EXCEEDED
    assert agent.requests == []
    assert fallback.ran == [], "the capped envelope is not handed to the fallback"


@pytest.mark.anyio
async def test_a_slot_uncleared_for_the_sensitivity_does_not_defeat_the_refusal() -> None:
    """#2118 review F1: an uncleared slot is one the choice discards, so it is not servable."""
    source = FixedSource(
        [
            _cli("claude-code"),
            _openai(checked_in=True, trust=EngineTrust.of(TrustLevel.CLOUD)),
        ]
    )
    harness, fallback = _harness_with_money(source)
    result = await harness.run(_costed(sensitivity=frozenset({"personal"})))

    assert result.outcome is DispatchOutcome.BUDGET_EXCEEDED
    assert fallback.ran == []


@pytest.mark.anyio
async def test_a_cli_uncleared_for_the_sensitivity_is_not_a_cost_refusal() -> None:
    """#2118 review F1: a trust mismatch is not a ceiling no engine can honour.

    The only checked-in engine cannot see this dispatch's labels, so ``choose`` picks nothing and
    the fallback answers — as it did before the ceiling existed. Reporting BUDGET_EXCEEDED here
    blamed the cost ceiling for a trust decision.
    """
    cloud_cli = _cli("claude-code", trust=EngineTrust.of(TrustLevel.CLOUD))
    harness, fallback = _harness_with_money(FixedSource([cloud_cli]))
    result = await harness.run(_costed(sensitivity=frozenset({"personal"})))

    assert result.outcome is DispatchOutcome.COMPLETED
    assert len(fallback.ran) == 1


@pytest.mark.anyio
async def test_a_text_only_gateway_keeps_its_fallback_route_under_a_ceiling() -> None:
    """#807's rule already excludes it and the fallback answers; #2118 does not change that."""
    own = StubHarness()
    harness, fallback = _harness_with_money(FixedSource([_a2a(harness=own)]))
    result = await harness.run(_costed())
    assert own.ran == []
    assert len(fallback.ran) == 1
    assert result.outcome is DispatchOutcome.COMPLETED


@pytest.mark.anyio
async def test_capabilities_name_the_ceiling_a_cli_roster_cannot_honour() -> None:
    cli_only = _with_money(FixedSource([_cli("claude-code")]))
    hint = await cli_only.capabilities(frozenset({"general"}))
    assert "No checked-in engine bounds what one attempt is billed" in hint

    mixed = _with_money(FixedSource([_cli("claude-code"), _openai()]))
    assert "No checked-in engine bounds" not in await mixed.capabilities(frozenset({"general"}))


# ------------------------------------------------------------- Issue #2126 tier detection
@pytest.mark.parametrize(
    ("model", "markers_tier", "detected", "declared", "expected_tier", "expected_source"),
    [
        # Name-only: markers match
        ("vendor/foo-mini", 0, None, None, 0, "name-guess"),
        ("vendor/foo-pro", 2, None, None, 2, "name-guess"),
        # Name-only: unmarked family has no claim (None)
        ("qwen2.5-coder:32b", None, None, None, None, "none"),
        ("deepseek-chat", None, None, None, None, "none"),
        # Detected wins over name-guess
        ("vendor/foo-mini", 0, 1, None, 1, "detected"),
        ("vendor/foo-pro", 2, 0, None, 0, "detected"),
        ("qwen2.5-coder:32b", None, 1, None, 1, "detected"),
        # Declared wins over detected AND name-guess
        ("vendor/foo-mini", 0, 0, 2, 2, "declared"),
        ("vendor/foo-pro", 2, 2, 0, 0, "declared"),
        ("qwen2.5-coder:32b", None, 1, 2, 2, "declared"),
    ],
)
def test_model_tier_precedence_matrix(
    model: str,
    markers_tier: int | None,
    detected: int | None,
    declared: int | None,
    expected_tier: int | None,
    expected_source: str,
) -> None:
    candidate = _cli(
        "opencode",
        tier=declared,
        detected_tier=detected,
        models=(model,),
    )
    tier, source = _model_tier_info("opencode", model, candidate)
    assert tier == expected_tier
    assert source == expected_source
    assert _model_tier("opencode", model, candidate) == expected_tier


def test_declared_tier_wins_over_claude_aliases() -> None:
    """Claude Code's alias map is replaced by declared tier when one exists (#2126 §4)."""
    assert _model_tier("claude-code", "haiku") == 0
    assert _model_tier_info("claude-code", "haiku")[1] == "name-guess"

    declared_candidate = _cli("claude-code", model="haiku", tier=2)
    assert _model_tier("claude-code", "haiku", declared_candidate) == 2
    assert _model_tier_info("claude-code", "haiku", declared_candidate) == (2, "declared")


def test_declared_tier_wins_over_name_in_choose() -> None:
    """Acceptance criterion: declared tier 2 wins over name table for hard dispatch."""
    candidate = _cli(
        "opencode",
        models=("vendor/test-mini",),
        model_tiers={"vendor/test-mini": 2},
    )
    choice = choose([candidate], "hard", frozenset({"general"}))
    assert choice is not None
    assert choice.model == "vendor/test-mini"
    assert choice.tier_source == "declared"
    assert choice.effort_unmet is False


def test_unmarked_model_resolves_to_none_and_records_effort_unmet() -> None:
    """Acceptance criterion: unmarked model does not resolve to models[0] for hard dispatch."""
    candidate = _cli("opencode", models=("vendor/unmarked-model",))
    assert _model_for(candidate, "hard") is None

    choice = choose([candidate], "hard", frozenset({"general"}))
    assert choice is not None
    assert choice.model is None
    assert choice.effort_unmet is True
    assert choice.tier_source is None


def test_parse_parameter_tier() -> None:
    """Parameter size strings map to capability tiers 0 (<10B), 1 (10-50B), and 2 (>=50B)."""
    assert parse_parameter_tier("500M") == 0
    assert parse_parameter_tier("1.5B") == 0
    assert parse_parameter_tier("7B") == 0
    assert parse_parameter_tier("8B") == 0
    assert parse_parameter_tier("14B") == 1
    assert parse_parameter_tier("32.5B") == 1
    assert parse_parameter_tier("70B") == 2
    assert parse_parameter_tier("405B") == 2
    assert parse_parameter_tier("671B") == 2
    assert parse_parameter_tier(None) is None
    assert parse_parameter_tier("") is None
    assert parse_parameter_tier("unparseable") is None


def test_detected_tier_is_keyed_to_engine_identity_so_swap_redetects() -> None:
    """Acceptance criterion: detected tier keyed to EngineIdentity, swap re-detects."""
    identity_a = EngineIdentity(provider="ollama", model="qwen2.5:72b")
    record_detected_tier(identity_a, 2)
    assert get_detected_tier(identity_a) == 2

    # Query with identity A sees tier 2 detected
    assert _model_tier_info("ollama", "qwen2.5:72b") == (2, "detected")

    # Swapping model to llama3.2:3b uses a different identity; old tier is not leaked
    identity_b = EngineIdentity(provider="ollama", model="llama3.2:3b")
    assert get_detected_tier(identity_b) is None
    assert _model_tier_info("ollama", "llama3.2:3b") == (None, "none")

    # Clean up
    record_detected_tier(identity_a, None)


@pytest.mark.parametrize(
    ("preferred_tier", "challenger_tier", "level", "expect_keep"),
    [
        # Both sides tier=None: does not force a model change
        (None, None, "hard", True),
        (None, None, "medium", True),
        (None, None, "easy", True),
        # Preferred tier=None, challenger meets required tier: changes (preferred cannot claim keep)
        (None, 2, "hard", False),
        (None, 1, "medium", False),
        (None, 0, "easy", False),
        # Preferred meets required tier, challenger tier=None: keeps
        (2, None, "hard", True),
        (1, None, "medium", True),
        (0, None, "easy", True),
        # Preferred is below required tier: downgrade refused, resets (changes)
        (1, None, "hard", False),
        (0, None, "hard", False),
        (0, None, "medium", False),
        # Preferred tier=None, challenger is below required tier for hard: keeps
        (None, 1, "hard", True),
    ],
)
def test_preferred_keep_change_matrix_with_tier_none_on_both_sides(
    preferred_tier: int | None,
    challenger_tier: int | None,
    level: str,
    expect_keep: bool,
) -> None:
    """Test plan: _preferred keep/change matrix with tier=None on both sides (#2126)."""
    pref_candidate = _openai("slot-a", model="model-a", tier=preferred_tier)
    challenger_candidate = _openai("slot-b", model="model-b", tier=challenger_tier)
    usable = [pref_candidate, challenger_candidate]

    assert _at_or_above(pref_candidate, "model-a", usable, level) is expect_keep

    preferred_engine_str = "openai@slot-a:model-a"
    choice = _preferred(usable, level, preferred_engine_str, CLOUD.generation)
    if expect_keep:
        assert choice is not None
        assert choice.id == "slot-a"
        assert choice.model == "model-a"
    else:
        assert choice is None


@pytest.mark.anyio
async def test_roster_harness_logs_tier_source_and_effort_unmet(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Acceptance criterion: decision source is visible per dispatch in log (#2126)."""
    caplog.set_level(logging.INFO)
    candidate = _openai(
        agent_id="slot-unmarked",
        model="unmarked-model",
        agent=RecordingAgent("openai"),
    )
    harness, _ = _harness(FixedSource([candidate]))
    result = await harness.run(_envelope(difficulty="hard"))

    assert result.outcome is DispatchOutcome.COMPLETED
    assert any("effort unmet" in record.message for record in caplog.records)
    assert any("tier_source=none" in record.message for record in caplog.records)


def test_f2_effort_unmet_false_for_easy_with_stronger_model() -> None:
    """Finding F2: A stronger model honours low effort without unmet flag."""
    choice2 = choose([_openai("s1", model="model-pro", tier=2)], "easy", frozenset())
    assert choice2 is not None
    assert choice2.effort_unmet is False

    choice1 = choose([_openai("s1", model="model-mid", tier=1)], "easy", frozenset())
    assert choice1 is not None
    assert choice1.effort_unmet is False


def test_f4_opencode_medium_prefers_capable_model_over_models_0() -> None:
    """Finding F4: opencode medium prefers capable model before unmarked and models[0]."""
    cand = _cli(
        "opencode",
        models=("vendor/mini", "vendor/pro"),
        model_tiers={"vendor/mini": 0, "vendor/pro": 2},
    )
    assert _model_for(cand, "medium") == "vendor/pro"
    choice = choose([cand], "medium", frozenset())
    assert choice is not None
    assert choice.model == "vendor/pro"
    assert choice.effort_unmet is False

    # Also prefers capable tier 2 over unmarked listed first
    cand_unmarked_first = _cli(
        "opencode",
        models=("vendor/unmarked", "vendor/pro"),
        model_tiers={"vendor/pro": 2},
    )
    assert _model_for(cand_unmarked_first, "medium") == "vendor/pro"

    cand_small_only = _cli(
        "opencode",
        models=("vendor/mini-1", "vendor/mini-2"),
        model_tiers={"vendor/mini-1": 0, "vendor/mini-2": 0},
    )
    assert _model_for(cand_small_only, "medium") is None
    choice_small = choose([cand_small_only], "medium", frozenset())
    assert choice_small is not None
    assert choice_small.model is None
    assert choice_small.effort_unmet is True


def test_f5_codex_cli_without_pinned_model_does_not_fail_effort() -> None:
    """Finding F5: codex CLI without pinned model does not falsely report effort unmet."""
    cand = _cli("codex", model=None)
    choice_easy = choose([cand], "easy", frozenset())
    assert choice_easy is not None
    assert choice_easy.effort_unmet is False

    choice_hard = choose([cand], "hard", frozenset())
    assert choice_hard is not None
    assert choice_hard.effort_unmet is False


def test_f9_easy_accepts_stronger_opencode_model() -> None:
    """Finding F9: An easy opencode dispatch accepts the lowest-tier known model."""
    cand = _cli(
        "opencode",
        models=("vendor/pro",),
        model_tiers={"vendor/pro": 2},
    )
    assert _model_for(cand, "easy") == "vendor/pro"
    choice = choose([cand], "easy", frozenset())
    assert choice is not None
    assert choice.model == "vendor/pro"
    assert choice.effort_unmet is False

    cand_two = _cli(
        "opencode",
        models=("vendor/pro", "vendor/mid"),
        model_tiers={"vendor/pro": 2, "vendor/mid": 1},
    )
    # Picks lowest-tier known (tier 1 over tier 2)
    assert _model_for(cand_two, "easy") == "vendor/mid"


def test_f11_record_detected_tier_thread_safety() -> None:
    """Finding F11: Concurrent access to detected tiers cache does not raise."""
    import concurrent.futures

    clear_detected_tiers()
    with concurrent.futures.ThreadPoolExecutor(max_workers=8) as pool:
        futures = [
            pool.submit(record_detected_tier, f"engine-{i % 150}", i % 3) for i in range(500)
        ]
        for f in concurrent.futures.as_completed(futures):
            f.result()
    assert len(roster._DETECTED_TIERS) <= roster._MAX_DETECTED_TIERS
    clear_detected_tiers()


def test_f12_parse_parameter_tier_rejects_booleans() -> None:
    """Finding F12: Booleans are rejected by parse_parameter_tier."""
    assert parse_parameter_tier(True) is None
    assert parse_parameter_tier(False) is None
    assert parse_parameter_tier("7B") == 0
    assert parse_parameter_tier(7_000_000_000) == 0


def test_f8_detected_tiers_cache_bounding_and_clear() -> None:
    """Finding F8: _DETECTED_TIERS is bounded and evicts oldest, clear_detected_tiers resets."""
    clear_detected_tiers()
    for i in range(120):
        record_detected_tier(f"test-engine-{i}", i % 3)
    assert len(roster._DETECTED_TIERS) <= roster._MAX_DETECTED_TIERS
    assert get_detected_tier("test-engine-0") is None  # Evicted
    assert get_detected_tier("test-engine-119") is not None  # Retained
    clear_detected_tiers()
    assert len(roster._DETECTED_TIERS) == 0


def test_f14_candidate_tier_not_applied_to_unpinned_models_in_multi_model_cli() -> None:
    """Finding F14: Candidate.tier is not smeared to all models in multi-model CLI."""
    cand = Candidate(
        id="opencode",
        kind="opencode",
        available=True,
        checked_in=True,
        workspace=True,
        trust=LOCAL,
        models=("vendor/alpha", "vendor/beta"),
        tier=2,
        model=None,
    )
    tier_info = _model_tier_info("opencode", "vendor/alpha", cand)
    assert tier_info != (2, "declared")
    assert roster._opencode_model(cand, "hard") is None


def test_f15_opencode_pinned_model_preferred_over_tier_scan() -> None:
    """Finding F15: An explicit model pinned for opencode is preferred over tier-based scan."""
    cand = Candidate(
        id="opencode",
        kind="opencode",
        available=True,
        checked_in=True,
        workspace=True,
        trust=LOCAL,
        models=("vendor/alpha", "vendor/beta"),
        model="vendor/alpha",
    )
    assert roster._opencode_model(cand, "hard") == "vendor/alpha"


def test_f17_detected_tier_local_fallback_and_end_to_end_choose() -> None:
    """Finding F17: Detected tier recorded under 'ollama' is resolved by choose()."""
    clear_detected_tiers()
    try:
        record_detected_tier(EngineIdentity(provider="ollama", model="qwen2.5:72b"), 2)
        cand = Candidate(
            id="main",
            kind="openai",
            available=True,
            checked_in=True,
            workspace=False,
            trust=LOCAL,
            model="qwen2.5:72b",
            agent=RecordingAgent("main"),
        )
        choice = choose([cand], "hard", frozenset())
        assert choice is not None
        assert choice.id == "main"
        assert choice.tier_source == "detected"
        assert choice.effort_unmet is False
    finally:
        clear_detected_tiers()
