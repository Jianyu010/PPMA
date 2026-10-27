"""#773 §20 A02/A03: what replay does when the router, not a bare agent, is asking.

Replay is the mode that says "no network", and the router is the one piece that decides there will
be a second ask. The two only work together if the recorded key survives what the router does to a
request — it stamps a per-attempt ``deadline`` — and if a miss stays a miss: ``ReplayMiss`` is a
permanent failure, so a target with no recording is not an outage to cover with the other target,
and there is no live engine behind either of them to fall back to.

A02 is the two directions with both tapes present: whichever end of the dial is first answers from
its own tape, the other is never asked, and neither wrapped agent reaches the engine it was handed
(the stand-in there would fail the test if it were called). A03 is the half with a tape missing: the
foreground ask fails with ``ReplayMiss`` rather than falling back, and a comparison leg in replay
settles from its own tape when the ask is on it and as that miss when it is not.

One behaviour this file pinned down rather than assumed: **replay draws no comparison pair at all.**
§18 draws by the id of the request that was answered, and a replayed answer's provenance is the
recorded one, which has none, so the draw is skipped and counted as ``unnamed`` — not silently, and
not as "the dice said no".

Offline by construction: every leg is a cassette wrapper; no socket and no provider is involved.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import pytest

from ppma.hyper_agent.adapters.agents.fake import FakeAgent
from ppma.hyper_agent.adapters.agents.local_router import LocalRouterAgent
from ppma.hyper_agent.adapters.agents.replay import ReplayAgent
from ppma.hyper_agent.adapters.agents.shadow_pairs import STORED, ShadowPairs
from ppma.hyper_agent.adapters.replay.cassette import CassetteStore, ReplayMiss
from ppma.hyper_agent.ports.ask import (
    Agent,
    AskAnswer,
    AskBudget,
    AskRequest,
    TextShape,
)
from ppma.hyper_agent.ports.errors import TransientInferenceError
from ppma.hyper_agent.ports.settings import (
    LocalEngineView,
    RoutingSettings,
    RoutingView,
    ShadowSettings,
)
from ppma.hyper_agent.ports.shadow_pair import ShadowPair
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


def _pairs() -> ShadowPairs:
    """A pair store on this file's clock, so a pair stamped at ``NOW`` never ages out mid-test.

    The store forgets a pair a day after it was drawn, and ``NOW`` is one fixed moment from
    2026-10-24. Left on its default clock the store would compare that moment with the day the
    suite happens to run: the file passed while the real date was still inside the following day,
    then failed every run afterwards as the pairs expired between the shadow's ask and the
    promotion that hands its answer back. ``test_shadow_pairs.py::_store`` documents the same trap.
    """
    return ShadowPairs(clock=_clock)


def _view(*, strictness: int) -> RoutingView:
    return RoutingView(
        settings=RoutingSettings(
            enabled=True,
            strictness=strictness,
            max_target_switches=1,
            interactive_deadline_seconds=30.0,
            shadow=ShadowSettings(enabled=True, warmup_sample_rate=1.0, steady_sample_rate=1.0),
        ),
        local=LocalEngineView(
            deployment_mode="external",
            base_url="http://127.0.0.1:11434/v1",
            model="qwen3:4b",
        ),
        api_ready=True,
    )


def _router(
    api: Agent, local: Agent, *, strictness: int, shadow: ShadowPairs | None = None
) -> LocalRouterAgent:
    return LocalRouterAgent(
        api,
        lambda: local,
        state=lambda: _view(strictness=strictness),
        clock=_clock,
        shadow=shadow,
        cohort_seed="test-cohort",
    )


@pytest.mark.parametrize(
    ("dial", "answered"), [(0, "the local said this"), (100, "the api said this")]
)
def test_each_direction_answers_from_its_own_tape(tmp_path: Path, dial: int, answered: str) -> None:
    """A02: at either end the preferred target replays, the other is never asked, nothing is live.

    The tape is keyed on the request without its deadline, so the per-attempt slice the router adds
    still finds the recording; a key that included the bound would make replay impossible through
    the router, which is the failure this pins.
    """
    _tape(tmp_path / "api.json", "the api said this")
    _tape(tmp_path / "local.json", "the local said this")
    api, api_engine = _replay(tmp_path / "api.json")
    local, local_engine = _replay(tmp_path / "local.json")

    answer = asyncio.run(_router(api, local, strictness=dial).ask(_request()))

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
    that could answer instead.
    """
    spare = Other()
    router = _router(_replay(tmp_path / "api.json")[0], spare, strictness=99)
    with pytest.raises(ReplayMiss):
        asyncio.run(router.ask(_request()))
    assert spare.seen == [], "a missing tape is not an outage to cover with the other target"


def test_a_replay_answer_draws_no_shadow_and_says_why(tmp_path: Path) -> None:
    """A03: replay draws no comparison pair, because a recorded answer carries no request id.

    §18 draws a pair by the id of the request that was answered, and it needs that id to dedupe
    (H10). A replayed answer's provenance is the recorded one, which has no request id, so nothing
    is drawn — and the skip is counted under a word, so a diagnostics page can tell "replay" apart
    from "the dice said no" instead of showing an unexplained zero.
    """
    _tape(tmp_path / "api.json", "the api said this")
    api, api_engine = _replay(tmp_path / "api.json")
    local, local_engine = _replay(tmp_path / "local.json")

    async def scenario() -> tuple[AskAnswer, ShadowPairs]:
        store = _pairs()
        answer = await _router(api, local, strictness=99, shadow=store).ask(_request())
        await store.idle()
        return answer, store

    answer, store = asyncio.run(scenario())
    assert answer.text == "the api said this"
    assert answer.provenance.request_id is None, "the recorded provenance carries no request id"
    assert store.records() == ()
    assert store.counts().skips == {"unnamed": 1}
    assert (api_engine.calls, local_engine.calls) == (0, 0)


def _pair(request: AskRequest) -> ShadowPair:
    return ShadowPair(
        request_id="req-1",
        task=request.task,
        probability=1.0,
        window="warmup",
        created_at=NOW,
        request=request,
        api_text="the api said this",
    )


def test_a_taped_comparison_leg_settles_from_its_cassette(tmp_path: Path) -> None:
    """A02: a shadow offered a request the local tape holds answers from it, not from an engine."""
    _tape(tmp_path / "local.json", "the local said this")
    local, local_engine = _replay(tmp_path / "local.json")
    store = _pairs()

    async def scenario() -> None:
        assert await store.offer(_pair(_request()), local) == STORED
        await store.idle()

    asyncio.run(scenario())
    (record,) = store.records()
    assert record.local_text == "the local said this"
    assert record.failure is None
    assert store.counts().answered == 1
    assert local_engine.calls == 0


def test_an_untaped_comparison_leg_fails_as_a_miss_and_costs_nothing(tmp_path: Path) -> None:
    """A03/H05: a shadow ask that is not on the tape settles as that failure, not as an answer."""
    _tape(tmp_path / "local.json", "the local said this")
    local, local_engine = _replay(tmp_path / "local.json")
    store = _pairs()
    unseen = replace(_request(), question="a question the tape never saw")

    async def scenario() -> None:
        assert await store.offer(_pair(unseen), local) == STORED
        await store.idle()

    asyncio.run(scenario())
    (record,) = store.records()
    assert record.failure == "ReplayMiss"
    assert record.local_text is None
    assert store.counts().answered == 0
    assert local_engine.calls == 0


class Api:
    """The API stand-in: it names the request id a pair is drawn by, and it can start failing."""

    def __init__(self, *, request_id: str = "call-1") -> None:
        self.seen: list[AskRequest] = []
        self.error: BaseException | None = None
        self._request_id = request_id

    @property
    def name(self) -> str:
        return "api"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.seen.append(request)
        if self.error is not None:
            raise self.error
        return AskAnswer(
            text="the api said this",
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(
                adapter="api", model="api", at=NOW, request_id=self._request_id
            ),
            usage=Usage(input_tokens=1, output_tokens=1),
        )


class Taped:
    """A cassette stand-in that counts what was asked of it, so "one send" is a number.

    The engine behind the tape is the one ``_replay`` installed, and it fails the test if replay
    ever reaches it — so "no live local call" is not inferred from a log line.
    """

    def __init__(self, replay: ReplayAgent) -> None:
        self.reads: list[AskRequest] = []
        self._replay = replay

    @property
    def name(self) -> str:
        return "local"

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.reads.append(request)
        return await self._replay.ask(request)


def test_a_promoted_turn_answers_from_the_local_tape_with_no_engine_reached(
    tmp_path: Path,
) -> None:
    """A02: promotion *under replay*, which is the half this row still called unproven.

    The question the row left open was "which recording answered a promoted turn — the local pair's
    own, which in replay mode is a cassette read, or nothing at all — nor that a promoted turn made
    no live call". The answer is the pair's own recording, and it is one tape read: the local leg is
    wrapped in a cassette, so the shadow's single ask of it is a replay, the promoted turn hands
    back that same settled answer instead of asking again, and the engine behind the tape is never
    reached. Nothing here is a live network call: the API side is a stand-in whose second attempt
    fails transiently, which is the one condition promotion exists for (§13 point 7).

    Replay cannot produce this pair on its own — a recorded answer carries no request id, so §18
    draws nothing (the test above pins that) — which is exactly why the pair is offered here by a
    turn the stand-in answered, and only then does replay answer it.
    """
    _tape(tmp_path / "local.json", "the local said this")
    replay, local_engine = _replay(tmp_path / "local.json")
    local = Taped(replay)
    api = Api()
    store = _pairs()

    async def scenario() -> tuple[AskAnswer, AskAnswer, ShadowPairs]:
        router = _router(api, local, strictness=99, shadow=store)
        request = _request()
        first = await router.ask(request)
        await store.idle()
        api.error = TransientInferenceError("the API is down")
        # A retry carries a new deadline for the same words: the bound is not part of the identity.
        retry = replace(request, deadline=NOW + timedelta(seconds=20))
        return first, await router.ask(retry), store

    first, promoted, store = asyncio.run(scenario())
    assert first.provenance.adapter == "api"
    assert promoted.text == "the local said this", "the answer is the local leg's own recording"
    assert promoted.provenance.adapter == "replay:fake", "the promoted answer is the replayed one"
    assert len(local.reads) == 1, "the tape was read once, by the shadow; not again by the reply"
    assert len(api.seen) == 2, "the API was asked twice: the answered turn and its failed retry"
    assert local_engine.calls == 0, "no engine behind the tape was reached"
    assert store.counts().promoted == 1, "one physical run, charged to the reply"
