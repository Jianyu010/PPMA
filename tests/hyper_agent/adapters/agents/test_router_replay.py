"""#773 §20 A02/A03: what replay does when the router, not a bare agent, is asking.

Replay is the mode that says "no network", and the router is the one piece that decides there will
be a second ask. The two only work together if the recorded key survives what the router does to a
request — it stamps a per-attempt ``deadline`` — and if a miss stays a miss: ``ReplayMiss`` is a
permanent failure, so a target with no recording is not an outage to cover with the other target,
and there is no live engine behind either of them to fall back to.

A02 is the two directions with both tapes present: whichever target the switch puts first answers
from its own tape, the other is never asked, and neither wrapped agent reaches the engine it was
handed (the stand-in there would fail the test if it were called). A03 is the half with a tape
missing: the foreground ask fails with ``ReplayMiss`` rather than falling back.

The comparison legs this file also pinned are gone with the feature they exercised (§8.3.4): there
is no pair store left to offer a replayed answer to, so a replay can neither settle nor fail as one.

Offline by construction: every leg is a cassette wrapper; no socket and no provider is involved.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.local_router import LocalRouterAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore, ReplayMiss
from ppma.hyper_agent.ports.ask import (
    Agent,
    AskAnswer,
    AskBudget,
    AskRequest,
    TextShape,
)
from ppma.hyper_agent.ports.settings import (
    LocalEngineView,
    RoutingSettings,
    RoutingView,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage

NOW = datetime(2026, 10, 24, 10, 0, tzinfo=UTC)


def _clock() -> datetime:
    return NOW


def _request() -> AskRequest:
    return AskRequest(
        task="converse.reply",
        instructions="reply",
        question="hello",
        shape=TextShape(),
        budget=AskBudget(max_seconds=30),
    )


class Engine:
    """The agent behind a cassette: it fails the test if replay ever reaches it."""

    def __init__(self) -> None:
        self.calls = 0

    @property
    def name(self) -> str:
        return "engine"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.calls += 1
        raise AssertionError("replay must answer from the tape, not by calling an engine")


class Other:
    """A target that would answer if it were asked at all, so a wrong switch cannot pass."""

    def __init__(self) -> None:
        self.seen: list[AskRequest] = []

    @property
    def name(self) -> str:
        return "other"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.seen.append(request)
        return AskAnswer(
            text="the other target answered",
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(adapter="other", model="other", at=NOW),
            usage=Usage(input_tokens=1, output_tokens=1),
        )


def _store(path: Path, mode: Literal["record", "replay"]) -> CassetteStore:
    return CassetteStore.open(path, mode=mode)


def _tape(path: Path, text: str) -> None:
    """Record one answer for the router's request, so a replay of the same ask hits it."""
    recorder = ReplayAgent(
        _store(path, "record"), FakeAgent({"converse.reply": text}), clock=_clock
    )
    asyncio.run(recorder.ask(_request()))
    assert path.exists()


def _replay(path: Path) -> tuple[ReplayAgent, Engine]:
    """A replay agent over ``path`` with an engine behind it that must never be reached."""
    engine = Engine()
    return ReplayAgent(_store(path, "replay"), engine, clock=_clock), engine


def _view(*, enabled: bool) -> RoutingView:
    return RoutingView(
        settings=RoutingSettings(
            enabled=enabled,
            max_target_switches=1,
            interactive_deadline_seconds=30.0,
        ),
        local=LocalEngineView(
            deployment_mode="external",
            base_url="http://127.0.0.1:11434/v1",
            model="qwen3:4b",
        ),
        api_ready=True,
    )


def _router(api: Agent, local: Agent, *, enabled: bool) -> LocalRouterAgent:
    return LocalRouterAgent(
        api,
        lambda: local,
        state=lambda: _view(enabled=enabled),
        clock=_clock,
    )


@pytest.mark.parametrize(
    ("enabled", "answered"), [(True, "the local said this"), (False, "the api said this")]
)
def test_each_direction_answers_from_its_own_tape(
    tmp_path: Path, enabled: bool, answered: str
) -> None:
    """A02: at either end the preferred target replays, the other is never asked, nothing is live.

    The tape is keyed on the request without its deadline, so the per-attempt slice the router adds
    still finds the recording; a key that included the bound would make replay impossible through
    the router, which is the failure this pins.
    """
    _tape(tmp_path / "api.json", "the api said this")
    _tape(tmp_path / "local.json", "the local said this")
    api, api_engine = _replay(tmp_path / "api.json")
    local, local_engine = _replay(tmp_path / "local.json")

    answer = asyncio.run(_router(api, local, enabled=enabled).ask(_request()))

    assert answer.text == answered
    assert answer.provenance.adapter == "replay:fake", "the reply is the recorded one, marked"
    # Whichever was second was never asked, so its engine was never in reach either.
    assert (api_engine.calls, local_engine.calls) == (0, 0)


def test_a_target_with_no_tape_is_a_miss_rather_than_a_reason_to_fall_back(
    tmp_path: Path,
) -> None:
    """A03: a replay target that never recorded this ask fails as a miss; the other one stays out.

    ``ReplayMiss`` is permanent (§22: a missing recording is not an outage), so the router must not
    treat it as a reason to ask the other target, and there is no live engine behind either wrapper
    that could answer instead. The tape-less wrapper is the *first* target (local, with the switch
    on), which is the leg that could otherwise hand its failure to the API.
    """
    spare = Other()
    router = _router(spare, _replay(tmp_path / "local.json")[0], enabled=True)
    with pytest.raises(ReplayMiss):
        asyncio.run(router.ask(_request()))
    assert spare.seen == [], "a missing tape is not an outage to cover with the other target"
