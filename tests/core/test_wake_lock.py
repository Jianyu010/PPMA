"""The space's wake lock: a trigger that joins a running wake is never left behind (#355)."""

import asyncio
from dataclasses import dataclass
from typing import Any

import pytest

from ppma.core.facade import WAKE_ROUNDS
from ppma.core.triggers import BACKGROUND, SurfaceChangedTrigger
from tests.api import system_helpers as v0


@dataclass(frozen=True)
class _Round:
    """A wake round's result as the facade reads it: here, one that queued no dispatch."""

    mission_work: bool = False
    released: tuple[()] = ()

    def dispatches(self) -> tuple[()]:
        return ()


@pytest.mark.anyio
async def test_a_trigger_joining_during_the_last_round_still_runs(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from ppma.hyper_agent.adapters.agents.fake import FakeAgent

    async with v0.v0_backend(tmp_path, FakeAgent(clock=v0.utcnow)) as app:
        core = app.state.core
        rounds: list[int] = []
        joined = False

        async def run(space: str, *, trigger: str, extra: Any = None) -> Any:
            nonlocal joined
            rounds.append(len(rounds) + 1)
            await asyncio.sleep(0)
            if len(rounds) == WAKE_ROUNDS and not joined:
                joined = True
                await core.handle(
                    SurfaceChangedTrigger(v0.SPACE, ("surface/wake/x",), v0.utcnow(), 0),
                    BACKGROUND,
                )
                return _Round()
            return _Round() if len(rounds) < WAKE_ROUNDS else None

        monkeypatch.setattr(core._wake, "run", run)
        await core.handle(
            SurfaceChangedTrigger(v0.SPACE, ("surface/wake/a",), v0.utcnow(), 0), BACKGROUND
        )
        assert len(rounds) == WAKE_ROUNDS + 1, "the joined trigger got its own round"


@pytest.mark.anyio
async def test_a_control_committed_in_an_earlier_round_still_wakes_delivery(
    tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The last round's empty result must not erase an earlier round's Mission work (#1569 F1)."""
    from ppma.hyper_agent.adapters.agents.fake import FakeAgent

    async with v0.v0_backend(tmp_path, FakeAgent(clock=v0.utcnow)) as app:
        core = app.state.core
        rounds: list[int] = []

        async def run(space: str, *, trigger: str, extra: Any = None) -> Any:
            rounds.append(len(rounds) + 1)
            await asyncio.sleep(0)
            # A control is committed in round 1; later rounds have nothing left to send.
            return _Round(mission_work=len(rounds) == 1) if len(rounds) < WAKE_ROUNDS else None

        monkeypatch.setattr(core._wake, "run", run)
        handled = await core.handle(
            SurfaceChangedTrigger(v0.SPACE, ("surface/wake/a",), v0.utcnow(), 0), BACKGROUND
        )
        assert len(rounds) == WAKE_ROUNDS
        assert handled.mission_work, "the outbox wake from round 1 was lost"
