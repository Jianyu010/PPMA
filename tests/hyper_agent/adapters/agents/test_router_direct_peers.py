"""#773 R11/S08: with local routing on, the API peer is one binding, never a hop to S1 or a CLI.

The §20 case is "on and an Options shape plus S1 both exist": both peers answer through their own
binding, and nothing secretly goes through the legacy S1 fast path. The runtime agent is right to
prefer S1 for closed-option asks while the feature is *off* (§17.1 keeps that path compatible), but
the router wraps that same agent, so an api-first Options ask routed through it would be answered
by S1 and, worse, a failed S1 would be answered by main *inside one leg*: the counters would then
name an engine that did not answer, and the pair a shadow keeps would compare the wrong two models
(H10). Hence ``main_peer``: the main slot as its own peer, one binding per ask and going
through the runtime's own wrap so the call cap and policy still apply.

The other §20 case here is S08 "API A切宽权限B": a peer names the engine the slot held when the ask
asked for it, and it never answers an old ask from a provider the owner saved in between, so B's
permission is never draped over an ask that froze A (handoff line 280). A new ask asks for a new
peer, so an engine swap still takes effect without a restart; and clearance is read at the send,
so a revoked pin still stops that send (handoff line 387).

Offline: every leg is a recording stand-in; no socket and no provider is involved.
"""

from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import UTC, datetime

import pytest

from ppma.hyper_agent.adapters.agents.local_router import LocalRouterAgent
from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent
from ppma.hyper_agent.adapters.agents.switch_stats import SwitchStats
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports.ask import (
    Agent,
    AskAnswer,
    AskBudget,
    AskRequest,
    OptionsShape,
    TextShape,
)
from ppma.hyper_agent.ports.errors import (
    EngineUnavailableError,
    NotClearedError,
    TransientInferenceError,
)
from ppma.hyper_agent.ports.settings import (
    LocalEngineView,
    RoutingSettings,
    RoutingView,
)
from ppma.hyper_agent.ports.trust import EngineTrust, TrustLevel
from ppma.hyper_agent.ports.types import ModelProvenance, Usage

NOW = datetime(2026, 10, 24, 12, 0, tzinfo=UTC)


class Leg:
    """A leg that records every ask and answers, or raises a fixed error."""

    def __init__(self, label: str, error: BaseException | None = None) -> None:
        self.label = label
        self.error = error
        self.seen: list[AskRequest] = []

    @property
    def name(self) -> str:
        return self.label

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.seen.append(request)
        if self.error is not None:
            raise self.error
        return AskAnswer(
            text=f"from {self.label}",
            json=None,
            options=None,
            calibrated=False,
            provenance=ModelProvenance(adapter=self.label, model=self.label, at=NOW),
            usage=Usage(input_tokens=1, output_tokens=1),
        )


class Wrapped:
    """A leg behind a recording wrapper, so a test can prove the wrap path was used."""

    def __init__(self, inner: Agent, seen: list[str]) -> None:
        self._inner = inner
        self._seen = seen

    @property
    def name(self) -> str:
        return self._inner.name

    async def ask(self, request: AskRequest) -> AskAnswer:
        self._seen.append(self._inner.name)
        return await self._inner.ask(request)


class Clock:
    """A clock that does not move, so the reply bound is exact."""

    def __call__(self) -> datetime:
        return NOW


def _ask(shape: TextShape | OptionsShape | None = None) -> AskRequest:
    return AskRequest(
        task="converse.reply",
        instructions="reply",
        question="which one?",
        shape=shape or TextShape(),
        budget=AskBudget(max_seconds=30),
    )


def _options() -> AskRequest:
    return _ask(OptionsShape(options=("yes", "no")))


def _view(*, enabled: bool = True, local: bool = True) -> RoutingView:
    return RoutingView(
        settings=RoutingSettings(
            enabled=enabled,
            max_target_switches=1,
            interactive_deadline_seconds=30.0,
        ),
        local=LocalEngineView(
            deployment_mode="external" if local else "none",
            base_url="http://127.0.0.1:11434/v1" if local else None,
            model="qwen3:4b" if local else None,
        ),
        api_ready=True,
    )


def _wire(main: Agent | None, s1: Agent | None = None) -> RuntimeAgent:
    runtime = RuntimeAgent()
    if main is not None:
        runtime.replace("main", main)
    if s1 is not None:
        runtime.replace("system1", s1)
    return runtime


def _router(
    runtime: RuntimeAgent,
    local: Agent | None,
    view: RoutingView,
    *,
    peer: bool = True,
    stats: SwitchStats | None = None,
) -> LocalRouterAgent:
    return LocalRouterAgent(
        runtime,
        (lambda: local) if local is not None else (lambda: None),
        state=lambda: view,
        clock=Clock(),
        stats=stats,
        api_peer=runtime.main_peer if peer else None,
    )


# --- the API peer is the main slot and nothing else ----------------------------------------


def test_the_api_peer_answers_an_options_ask_from_main_not_s1() -> None:
    main, s1 = Leg("main"), Leg("s1")
    runtime = _wire(main, s1)
    peer = runtime.main_peer()
    assert peer is not None
    answer = asyncio.run(peer.ask(_options()))
    assert answer.provenance.adapter == "main"
    assert len(main.seen) == 1
    assert not s1.seen, "the peer never dispatches an Options shape to S1"


def test_no_main_engine_means_no_api_peer() -> None:
    """A local-only install has one peer, so the router is offered no second one (§20 R11)."""
    runtime = _wire(None, Leg("s1"))
    assert runtime.main_peer() is None


def test_a_new_peer_reads_the_slot_again() -> None:
    """Each ask asks for a peer, so swapping engines needs no restart (§20 S08)."""
    first, second = Leg("first"), Leg("second")
    runtime = _wire(first)
    peer = runtime.main_peer()
    assert peer is not None
    asyncio.run(peer.ask(_ask()))
    runtime.replace("main", second)
    next_peer = runtime.main_peer()
    assert next_peer is not None
    asyncio.run(next_peer.ask(_ask()))
    assert len(first.seen) == 1
    assert len(second.seen) == 1, "the next ask gets a peer of its own, so the swap takes effect"


def test_a_peer_kept_across_a_swap_never_answers_from_the_new_provider() -> None:
    """§20 S08: B's permission is not draped over an ask that froze A, and B is never asked.

    This is the mid-ask swap: with local preferred, the API leg is reached seconds after the ask
    began, so a provider saved during that time must not answer for it — neither with its own
    clearance nor sitting in A's place. The ask fails as an unavailable binding instead, which is
    what lets the other target answer when it is still there (handoff line 280 and line 409).
    """
    first, second = Leg("first"), Leg("second")
    runtime = _wire(first)
    peer = runtime.main_peer()
    assert peer is not None
    runtime.replace("main", second)
    with pytest.raises(EngineUnavailableError) as raised:
        asyncio.run(peer.ask(_ask()))
    assert raised.value.calls == 0
    assert not second.seen, "the provider saved after the ask is never asked about it"
    assert not first.seen, "and the frozen engine is no longer the slot's, so it is not sent either"


def test_a_peer_names_the_engine_it_froze() -> None:
    """The name is the frozen binding's, so an answer and a cassette cannot name the next engine."""
    first, second = Leg("first"), Leg("second")
    runtime = _wire(first)
    peer = runtime.main_peer()
    assert peer is not None
    assert peer.name == "first"
    runtime.replace("main", second)
    assert peer.name == "first", "the binding names the engine this ask froze, not the next one"


def test_a_narrowed_pin_on_the_same_engine_is_read_at_the_send() -> None:
    """§20 S02/S08: the binding is frozen, the clearance is not — a revocation still applies."""
    engine = Leg("main")
    runtime = _wire(ClearedAgent(engine, EngineTrust.of(TrustLevel.LOCAL)))
    peer = runtime.main_peer()
    assert peer is not None
    # The owner narrows the same engine's pin after the ask froze it: same provider, new clearance.
    runtime.replace("main", ClearedAgent(engine, EngineTrust.of(TrustLevel.CLOUD)))
    with pytest.raises(NotClearedError):
        asyncio.run(peer.ask(replace(_ask(), sensitivity=frozenset({"health"}))))
    assert not engine.seen, "the narrowed clearance is applied before anything is sent"


def test_a_detached_main_engine_is_an_explicit_error() -> None:
    runtime = _wire(Leg("main"))
    peer = runtime.main_peer()
    assert peer is not None
    runtime.replace("main", None)
    with pytest.raises(EngineUnavailableError) as raised:
        asyncio.run(peer.ask(_options()))
    assert raised.value.calls == 0


def test_a_peer_call_goes_through_the_wrap_and_marks_the_main_slot() -> None:
    """The call cap and policy wrap every engine attempt, so the peer must not bypass it."""
    wrapped: list[str] = []
    main = Leg("main", TransientInferenceError("down"))
    runtime = _wire(main, Leg("s1"))
    runtime.wrap_calls(lambda agent: Wrapped(agent, wrapped))
    statuses: list[tuple[str, bool]] = []
    runtime.bind_status(lambda slot, ok, _reason: statuses.append((slot, ok)))
    peer = runtime.main_peer()
    assert peer is not None
    with pytest.raises(EngineUnavailableError):
        asyncio.run(peer.ask(_options()))
    assert wrapped == ["main"]
    assert statuses == [("main", False)], "the failure is the main engine's, never S1's"


# --- what the router asks while the feature is on -------------------------------------------


def test_routing_on_asks_the_api_peer_directly_when_the_local_leg_fails() -> None:
    """§20 R11: the API leg of a switch is main's own binding, not the chain's S1 dispatch.

    With the switch on the local engine is the first target (§8.3.1), so this ask reaches the API
    only after an explicit local failure. That is what makes the claim testable: the engine that
    answers is ``main``, and the Options shape never went through the legacy S1 hop inside one leg.
    """
    main, s1 = Leg("main"), Leg("s1")
    local = Leg("local", TransientInferenceError("the model is not loaded"))
    router = _router(_wire(main, s1), local, _view())
    answer = asyncio.run(router.ask(_options()))
    assert answer.provenance.adapter == "main"
    assert not s1.seen, "no hidden third hop while the feature is on"
    assert len(local.seen) == 2, (
        "local was the first target: its own retry (#2125), then the switch"
    )


def test_routing_on_still_switches_to_local_when_the_api_peer_fails() -> None:
    """The converse direction is gone: a local failure buys the API leg, never the other way.

    Before §8.3.1 the dial could put the API first, and an API failure then switched to local.
    With one switch there is no API-first state, so what must be pinned is the direction that
    survives: local first, one explicit local failure, then the main binding — and still no S1.
    """
    local = Leg("local", TransientInferenceError("the model is not loaded"))
    main, s1 = Leg("main"), Leg("s1")
    stats = SwitchStats(clock=Clock())
    router = _router(_wire(main, s1), local, _view(), stats=stats)
    answer = asyncio.run(router.ask(_options()))
    assert answer.provenance.adapter == "main"
    assert not s1.seen, "the switch reaches the main binding, not the legacy fast path"
    counts = stats.snapshot()
    assert (counts.first_local, counts.answered_api, counts.switched) == (1, 1, 1)


def test_routing_off_still_dispatches_an_options_ask_to_s1() -> None:
    """The bypass is scoped to the feature: off is the legacy path, S1 included (§17.1)."""
    main, s1, local = Leg("main"), Leg("s1"), Leg("local")
    router = _router(_wire(main, s1), local, _view(enabled=False), peer=False)
    answer = asyncio.run(router.ask(_options()))
    assert answer.provenance.adapter == "s1"
    assert not main.seen


def test_without_a_main_engine_the_local_model_answers() -> None:
    """No API peer is not a failed first slice: the only existing peer answers (§20 R11)."""
    s1, local = Leg("s1"), Leg("local")
    stats = SwitchStats(clock=Clock())
    router = _router(_wire(None, s1), local, _view(), stats=stats)
    answer = asyncio.run(router.ask(_options()))
    assert answer.provenance.adapter == "local"
    assert not s1.seen
    counts = stats.snapshot()
    assert (counts.first_local, counts.answered_local, counts.failed) == (1, 1, 0)


def test_without_any_peer_the_chain_below_answers() -> None:
    """Nothing to route between is not this adapter's problem: the chain says why (§20 R11)."""
    s1 = Leg("s1")
    router = _router(_wire(None, s1), None, _view())
    answer = asyncio.run(router.ask(_options()))
    assert answer.provenance.adapter == "s1"
    assert len(s1.seen) == 1
