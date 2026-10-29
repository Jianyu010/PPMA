"""The mission harness's live-input mailbox (ADR-0029 decision 5, #279).

A harness that declares the capability hands each running dispatch a mailbox its engine's ask
reads from, so an input the Core authorized while the attempt runs reaches the same session
instead of waiting for the mission's next turn. Delivery is accepted only while an engine is
actually reading: a harness that declares nothing, an ask that has not started and one that has
already returned all refuse it, and the caller keeps the input for a later authorized turn
(ADR-0044 §6.2).
"""

import asyncio
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from ppma.core.mission_control.framing import MISSION_ANSWER_SCHEMA, MISSION_FRAMING
from ppma.hyper_agent.adapters.harnesses import roster as roster_module
from ppma.hyper_agent.adapters.harnesses._live import LiveChannel
from ppma.hyper_agent.adapters.harnesses.roster import Candidate, RosterHarness
from ppma.hyper_agent.adapters.harnesses.workspace import WorkspaceHarness
from ppma.hyper_agent.ports import (
    Budget,
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    ModelProvenance,
    Usage,
)
from ppma.hyper_agent.ports.ask import Agent, AskAnswer, AskRequest
from ppma.hyper_agent.ports.harness import LiveInput
from ppma.hyper_agent.ports.trust import EngineTrust, TrustLevel

NOW = datetime(2026, 10, 28, 9, 0, tzinfo=UTC)
DISPATCH = "d-live"


def _clock() -> datetime:
    return NOW


def _message(text: str = "the build is green again") -> LiveInput:
    return LiveInput((DISPATCH, "e-1", "event"), text)


def _envelope(workspace: Path) -> DispatchEnvelope:
    return DispatchEnvelope(
        dispatch_id=DISPATCH,
        goal="take the new evidence",
        completion_criteria=(),
        context=(),
        tool_scope=(),
        budget=Budget(max_wall_seconds=60),
        deadline=None,
        stop_conditions=(),
        workspace=workspace,
        sensitivity=frozenset({"general"}),
        instructions=MISSION_FRAMING,
        answer_schema=MISSION_ANSWER_SCHEMA,
    )


def _answer(payload: dict[str, Any] | None = None) -> AskAnswer:
    return AskAnswer(
        text=None,
        json=payload if payload is not None else {"outcome": "completed", "report": "ok"},
        options=None,
        calibrated=False,
        provenance=ModelProvenance(adapter="probe", model=None, at=NOW),
        usage=Usage(),
    )


class _LiveAgent:
    """An agent that reads its mailbox the way a streaming engine does: before it answers."""

    name = "probe"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.took: list[str | None] = []

    async def ask(self, request: AskRequest) -> AskAnswer:
        assert request.live is not None, "a live harness hands the ask its mailbox"
        self.started.set()
        self.took.append(await request.live.take())
        return _answer()


class _PlainAgent:
    """An agent that ignores the mailbox, as an engine without streaming input does."""

    name = "plain"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.started.set()
        await self.release.wait()
        return _answer()


def _factory(agent: Agent):  # type: ignore[no-untyped-def]
    def agent_for(_workspace: Path) -> Agent:
        return agent

    return agent_for


class _PlainCodex:
    """An engine that runs the dispatch but streams nothing (opencode)."""

    name = "opencode"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def ask(self, request: AskRequest) -> AskAnswer:
        assert request.live is None, "an engine that cannot stream is handed no mailbox"
        self.started.set()
        await self.release.wait()
        return _answer()


class _CodexDispatch:
    """A codex dispatch: its app server's ``turn/steer`` reads the mailbox while it runs (#279)."""

    name = "codex"

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.took: list[str | None] = []

    async def ask(self, request: AskRequest) -> AskAnswer:
        assert request.live is not None, "a codex dispatch takes live input"
        self.started.set()
        self.took.append(await request.live.take())
        return _answer()


class _Source:
    """A roster with one checked-in engine of ``kind``."""

    def __init__(self, kind: str) -> None:
        self._kind = kind

    async def dispatch_candidates(self) -> list[Candidate]:
        return [
            Candidate(
                id=self._kind,
                kind=self._kind,
                available=True,
                checked_in=True,
                workspace=True,
                trust=EngineTrust.of(TrustLevel.LOCAL),
            )
        ]


class _NotChosen:
    """The fallback: this dispatch must reach an engine, not fall back."""

    name = "fallback"

    async def run(self, envelope: DispatchEnvelope) -> DispatchResult:
        raise AssertionError("the roster picked its candidate")


def _sandbox(
    argv: Sequence[str], hidden: Sequence[Path], *, environ: Mapping[str, str]
) -> tuple[str, ...]:
    return tuple(argv)


def _roster(kind: str, agent: Agent, *, live: bool) -> RosterHarness:
    return RosterHarness(
        _Source(kind),
        _NotChosen(),
        clock=_clock,
        claude=lambda _workspace, _model: agent,
        cli_sandbox=lambda _kind, _workspace: _sandbox,
        live=live,
    )


@pytest.mark.anyio
async def test_a_declared_harness_hands_an_input_to_the_ask_that_is_running(
    tmp_path: Path,
) -> None:
    agent = _LiveAgent()
    harness = WorkspaceHarness(_factory(agent), clock=_clock, live=True)
    running = asyncio.create_task(harness.run(_envelope(tmp_path)))
    await agent.started.wait()

    delivered = await harness.deliver(DISPATCH, _message())

    result = await running
    assert delivered is True
    assert agent.took == ["the build is green again"]
    assert result.outcome is DispatchOutcome.COMPLETED


@pytest.mark.anyio
async def test_a_harness_that_declares_no_live_input_refuses_the_delivery(
    tmp_path: Path,
) -> None:
    agent = _PlainAgent()
    harness = WorkspaceHarness(_factory(agent), clock=_clock)
    running = asyncio.create_task(harness.run(_envelope(tmp_path)))
    await agent.started.wait()

    delivered = await harness.deliver(DISPATCH, _message())
    agent.release.set()
    await running

    assert harness.supports_live_input is False
    assert delivered is False


@pytest.mark.anyio
async def test_a_delivery_no_running_ask_reads_is_refused(tmp_path: Path) -> None:
    """Nothing invents an attachment: only a running engine's own read accepts an input."""
    agent = _LiveAgent()
    harness = WorkspaceHarness(_factory(agent), clock=_clock, live=True)

    assert harness.supports_live_input is True
    assert await harness.deliver(DISPATCH, _message()) is False, "no ask has started"
    assert await harness.deliver("another-dispatch", _message()) is False

    running = asyncio.create_task(harness.run(_envelope(tmp_path)))
    await agent.started.wait()
    assert await harness.deliver(DISPATCH, _message()) is True
    await running
    assert await harness.deliver(DISPATCH, _message()) is False, "the ask has returned"


@pytest.mark.anyio
async def test_a_delivery_between_reads_is_refused_rather_than_swallowed() -> None:
    """An engine that is not waiting for input now will never read what was queued for it.

    The window is real: the runner cancels its reader and returns, and the harness closes the
    mailbox only after the answer is parsed, all of which are points where another task runs. A
    delivery accepted there would be reported delivered and never run, so it is refused and the
    Core keeps it for the next turn (ADR-0044 §6.2).
    """
    channel = LiveChannel()
    reading = asyncio.create_task(channel.take())
    await asyncio.sleep(0)  # the reader is now waiting

    assert channel.deliver("first") is True
    assert await reading == "first"
    assert channel.deliver("second") is False, "no reader is waiting for it"


@pytest.mark.anyio
async def test_a_roster_dispatch_on_a_streaming_engine_takes_the_input(tmp_path: Path) -> None:
    """The roster builds a harness per dispatch; the input reaches the one that is running."""
    agent = _LiveAgent()
    harness = _roster("claude-code", agent, live=True)
    running = asyncio.create_task(harness.run(_envelope(tmp_path)))
    await asyncio.wait_for(agent.started.wait(), 10)

    delivered = await harness.deliver(DISPATCH, _message())

    await running
    assert harness.supports_live_input is True
    assert delivered is True
    assert agent.took == ["the build is green again"]


@pytest.mark.anyio
async def test_a_roster_dispatch_on_an_engine_that_cannot_stream_refuses_the_input(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An opencode dispatch declares nothing itself, so the Core keeps the input pending for the
    mission's next turn (ADR-0044 §6.2) instead of losing it."""
    agent = _PlainCodex()
    monkeypatch.setattr(roster_module, "CliAgent", lambda *args, **kwargs: agent)
    harness = _roster("opencode", agent, live=True)
    running = asyncio.create_task(harness.run(_envelope(tmp_path)))
    await asyncio.wait_for(agent.started.wait(), 10)

    delivered = await harness.deliver(DISPATCH, _message())
    agent.release.set()
    await running

    assert harness.supports_live_input is True, "the deployment takes live input on some engines"
    assert delivered is False, "this dispatch's engine cannot"


@pytest.mark.anyio
async def test_a_roster_dispatch_on_codex_is_handed_the_mailbox(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex takes input through its app server's ``turn/steer`` (#279), so its dispatch declares
    the mailbox and an input delivered while it runs is taken rather than kept pending."""
    agent = _CodexDispatch()
    monkeypatch.setattr(roster_module, "CliAgent", lambda *args, **kwargs: agent)
    harness = _roster("codex", agent, live=True)
    running = asyncio.create_task(harness.run(_envelope(tmp_path)))
    await asyncio.wait_for(agent.started.wait(), 10)

    delivered = await harness.deliver(DISPATCH, _message())
    result = await running

    assert delivered is True
    assert agent.took == ["the build is green again"]
    assert result.outcome is DispatchOutcome.COMPLETED


@pytest.mark.anyio
async def test_a_roster_that_declares_nothing_takes_nothing(tmp_path: Path) -> None:
    agent = _PlainAgent()
    harness = _roster("claude-code", agent, live=False)
    running = asyncio.create_task(harness.run(_envelope(tmp_path)))
    await asyncio.wait_for(agent.started.wait(), 10)

    delivered = await harness.deliver(DISPATCH, _message())
    agent.release.set()
    await running

    assert harness.supports_live_input is False
    assert delivered is False


@pytest.mark.anyio
async def test_a_roster_delivery_to_an_idle_dispatch_is_refused(tmp_path: Path) -> None:
    """Nothing is queued for a dispatch that is not running here: the Core redelivers."""
    harness = _roster("claude-code", _LiveAgent(), live=True)

    assert await harness.deliver(DISPATCH, _message()) is False
    assert await harness.deliver("another-dispatch", _message()) is False
