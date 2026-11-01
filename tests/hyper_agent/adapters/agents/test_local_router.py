"""#773 D2: one interactive ask, two targets, at most one switch, one wait per leg.

The switch is one boolean, "本地优先" (§8.3.1), with no slider, middle tiers or percentages. On, an
ask whose task, clearance, media and window the local engine can take is sent there first and falls
back to the API only on an explicit failure. Off, the ask is pure API: no local engine is called at
all — not for the main answer, not as a fallback, not for shadow sampling, comparison or scoring
(§8.3.2/§8.3.4) — and an API connection failure is the API's own error, never a reason to reach for
the local model.

The §20 cases this file carries by name: R01 (the feature off is the legacy path and measures
nothing), R02/R04 (the switch, not a dial, decides which engines an ask may reach: on has two
targets, off has one), R03/R05 (one local failure still buys the API leg), R07/R08 (a second
failure ends the ask rather than looping back to the first target), R09/R10 (a bad request, a bad
attachment, an exhausted budget or a refused credential is the request's or the account's problem,
never an outage to cover with the other target), B12 (a local leg whose own measured answers outrun
the local wait is not started, so the owner does not wait out a bound that cannot be met), E10
(an unready API does not gate a ready local engine), A04 (the view a reply started with is the one
it finishes with, so a mid-ask change reaches the next question), B02/B03 (a deadline the caller
really set still covers both legs; the API leg is never handed a leftover of the local one), B04 (a
spent local wait may switch; a spent caller deadline may not send again), B05 (a money refusal buys
no second attempt, not even the one that looks free), S11 (a switch re-sends the frozen prompt:
nothing is rebuilt, re-reduced or re-trimmed for the second leg), S08 (a provider saved mid-ask
never answers the ask that froze the one before it), R12 (off restores the old answer for every
task spelling), R17 (no fallback exists and the router says so
instead of inventing one), S01 (no send for a label the target may not see), Q12 (the switch chooses
the order, never the words: the same ask reaches either engine unchanged). The offer-path
assertions still here only prove that no local run is offered for comparison in the states §8.3.4
names; the comparison itself is cancelled, not deferred.

Offline: both legs are recording stand-ins; no socket and no provider is involved.
"""

from __future__ import annotations

import asyncio
import json
import math
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from ppma.hyper_agent.adapters.agents.call_policy import CallPolicyAgent
from ppma.hyper_agent.adapters.agents.latency import MIN_SPANS, SPAN_MAX_AGE_SECONDS, LocalSpans
from ppma.hyper_agent.adapters.agents.local_router import (
    BACKGROUND_LOCAL_SECONDS,
    ESTIMATE_CEILING,
    ESTIMATE_WINDOW,
    FINALIZE_RESERVE_SECONDS,
    MIN_ESTIMATE_SAMPLES,
    MIN_SLICE_SECONDS,
    EstimateRatio,
    LocalRouterAgent,
    LocalSends,
    _ask_tokens,
    _inline_text_tokens,
    _local_identity,
    _picture_tokens,
    attempt_window,
    local_wait,
    request_tokens,
)
from ppma.hyper_agent.adapters.agents.ollama_client import LocalQueueTimeoutError
from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent
from ppma.hyper_agent.adapters.agents.switch_stats import SwitchStats
from ppma.hyper_agent.adapters.agents.trust import ClearedAgent
from ppma.hyper_agent.ports.ask import (
    Agent,
    AskAnswer,
    AskBudget,
    AskRequest,
    Attachment,
    ContextBlock,
    HistoryMessage,
    JsonShape,
    OptionsShape,
    TextShape,
    ToolSpec,
)
from ppma.hyper_agent.ports.errors import (
    AttachmentError,
    BudgetExhaustedError,
    EngineUnavailableError,
    NotClearedError,
    PermanentInferenceError,
    ProviderUnavailableError,
    TransientInferenceError,
)
from ppma.hyper_agent.ports.settings import (
    CatalogSelection,
    LocalEngineView,
    RoutingSettings,
    RoutingView,
)
from ppma.hyper_agent.ports.tasks import Task
from ppma.hyper_agent.ports.trust import EngineTrust, TrustLevel
from ppma.hyper_agent.ports.types import EngineIdentity, ModelProvenance, Usage

NOW = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)


class Leg:
    """A leg that records every ask and answers, fails transiently or raises a fixed error."""

    def __init__(
        self,
        label: str,
        *,
        error: BaseException | None = None,
        seen: list[AskRequest] | None = None,
        usage: Usage | None = None,
    ) -> None:
        self.label = label
        self.error = error
        self.seen: list[AskRequest] = [] if seen is None else seen
        self.usage = Usage(input_tokens=1, output_tokens=1) if usage is None else usage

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
            usage=self.usage,
        )


class Clock:
    """A clock that only moves when a leg says so, so the slices are exact in a test."""

    def __init__(self, *, advance: float = 0.0) -> None:
        self.now = NOW
        self.advance = advance

    def __call__(self) -> datetime:
        current = self.now
        self.now = self.now + timedelta(seconds=self.advance)
        return current


class Spends(Leg):
    """A leg that burns part of the owner's bound before it answers or fails.

    Real time passing is the one thing a slice must react to, and a clock that only moves when a
    leg says so keeps the arithmetic exact (#773 §15).
    """

    def __init__(
        self,
        label: str,
        *,
        clock: Clock,
        seconds: float,
        error: BaseException | None = None,
    ) -> None:
        super().__init__(label, error=error)
        self._clock = clock
        self._seconds = seconds

    async def ask(self, request: AskRequest) -> AskAnswer:
        self._clock.now = self._clock.now + timedelta(seconds=self._seconds)
        return await super().ask(request)


def _ask(deadline: datetime | None = None, sensitivity: frozenset[str] | None = None) -> AskRequest:
    return AskRequest(
        task="converse.reply",
        instructions="reply",
        question="hello",
        shape=TextShape(),
        budget=AskBudget(max_seconds=120),
        deadline=deadline,
        sensitivity=sensitivity,
    )


def _view(
    *,
    enabled: bool = True,
    switches: int = 1,
    seconds: float = 120.0,
    background: float | None = None,
    local: bool = True,
    api_ready: bool = True,
    window: int | None = None,
    room: int | None = None,
    media: tuple[str, ...] | None = None,
    runtime: str | None = None,
) -> RoutingView:
    return RoutingView(
        settings=RoutingSettings(
            enabled=enabled,
            max_target_switches=switches,
            interactive_deadline_seconds=seconds,
            local_background_deadline_seconds=background,
        ),
        local=LocalEngineView(
            deployment_mode="external" if local else "none",
            base_url="http://127.0.0.1:11434/v1" if local else None,
            model="qwen3:4b" if local else None,
            context_tokens=window,
            context_room_tokens=room,
            media=media,
            runtime_version=runtime,
        ),
        api_ready=api_ready,
    )


def _run(router: LocalRouterAgent, request: AskRequest | None = None) -> AskAnswer:
    return asyncio.run(router.ask(request or _ask()))


async def _no_backoff(seconds: float) -> None:
    """The local leg's retry wait without its wall clock: every test here is offline and instant.

    ``CallPolicyAgent`` bounds its sequence with the event loop's own time, so this is a delay the
    test never has to pay; what the retry *decides* is what these tests are about (#2125).
    """
    return None


def _router(
    api: Agent,
    local: Agent | None,
    view: RoutingView,
    *,
    clock: Clock | None = None,
    stats: SwitchStats | None = None,
    sends: LocalSends | None = None,
    spans: LocalSpans | None = None,
    peer: Callable[[], Agent | None] | None = None,
) -> LocalRouterAgent:
    return LocalRouterAgent(
        api,
        (lambda: local) if local is not None else (lambda: None),
        state=lambda: view,
        clock=clock or Clock(),
        stats=stats,
        sends=sends,
        api_peer=peer,
        spans=spans,
        sleep=_no_backoff,
    )


# --- off, or nothing to try: exactly the old path -----------------------------------------


def test_routing_off_asks_the_api_and_changes_nothing() -> None:
    api, local = Leg("api"), Leg("local")
    router = _router(api, local, _view(enabled=False))
    deadline = NOW + timedelta(seconds=9)
    answer = _run(router, _ask(deadline=deadline))
    assert answer.provenance.adapter == "api"
    assert len(api.seen) == 1
    assert not local.seen
    assert api.seen[0].deadline == deadline, "the caller's own deadline is handed through"


def test_routing_off_asks_the_chain_below_and_not_the_api_peer() -> None:
    """§17.1: off is the legacy chain, so the routing-on peer is never what it asks.

    ``api_peer`` exists so a routed ask has two direct peers instead of an Options-to-System-1
    hop (§20 R11). It is a routing-on target, not an answer to "what does off ask". Wiring one and
    leaving the switch off pins the difference the old code lost: the peer must not see the ask
    and the chain below must, because System-1's fast path and the plain request key travel with
    that chain (§17.1's feature-off identity, §20 A01).
    """
    chain, peer, local = Leg("chain"), Leg("peer"), Leg("local")
    router = _router(chain, local, _view(enabled=False), peer=lambda: peer)
    answer = _run(router)
    assert (answer.provenance.adapter, answer.text) == ("chain", "from chain")
    assert len(chain.seen) == 1, "off asks the chain below, exactly as before #773"
    assert peer.seen == [], "the routing-on peer is not a feature-off target"
    assert local.seen == [], "and neither is the local leg"


@pytest.mark.parametrize(
    "task",
    [Task.CONVERSE_REPLY.value, Task.INGEST_GATE.value, Task.COMMAND_DECIDE.value],
    ids=["foreground", "background", "wake"],
)
def test_off_sends_no_ask_to_the_local_model_whatever_the_task(task: str) -> None:
    """SW04/§8.3.1: off is zero local inference — foreground, background, and no comparison pair.

    The three tasks are the three ways an ask reaches the router: a user's reply, an ingest, and a
    wake. Off cannot mean "the API answers the reply but a background job still samples the local
    model", so each spelling is asked and the local leg must not see one request. There is no
    comparison store to offer a pair to in either state (§8.3.4): the router is not built with one,
    so "no pair" is a property of the wiring rather than an assertion this test could weaken.
    """
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(enabled=False))
    answer = _run(router, replace(_ask(), task=task))
    assert answer.provenance.adapter == "api"
    assert len(api.seen) == 1
    assert local.seen == [], "no local answer, no local fallback, and no scoring sample"


def test_off_does_not_treat_an_api_outage_as_a_reason_to_use_the_local_model() -> None:
    """SW05/§8.3.1: off means the API's failure is the API's failure, even a transient one.

    A transient error is what the *on* state falls back for, so this is where a "just this once"
    bypass would live: the local engine is attached and ready, and answering from it would look
    like a rescue. But the owner turned local inference off, and the handoff says an API failure
    returns the API error rather than a local answer. The refusal travels out unchanged and the
    local leg is never asked, so nobody can tell the answer came from a path the switch forbids.
    """
    api = Leg("api", error=TransientInferenceError("api is rate limited"))
    local = Leg("local")
    router = _router(api, local, _view(enabled=False))
    with pytest.raises(TransientInferenceError, match="rate limited"):
        _run(router)
    assert local.seen == [], "a transient outage is not a licence to infer locally"


def test_without_a_local_engine_the_api_answers_even_when_routing_is_on() -> None:
    """A local model is optional: nothing asks the owner to install one first (§9)."""
    api, local = Leg("api"), Leg("local")
    router = _router(api, None, _view(local=False))
    answer = _run(router)
    assert answer.provenance.adapter == "api"
    assert not local.seen


# --- the dial picks the first target -------------------------------------------------------


@pytest.mark.parametrize(
    ("enabled", "first"),
    [(True, "local"), (False, "api")],
    ids=["local-first", "api-only"],
)
def test_the_switch_picks_the_first_target(enabled: bool, first: str) -> None:
    """§8.3.1, §8.3.3: one switch replaces the dial, so exactly two orders exist.

    On asks the local model first and keeps the API as its backup; off is the old rightmost
    strategy — the API alone. The dial's ``1``-``99`` band is gone, so no settings value can
    prefer the API first while still keeping a local backup (§8.3.1: one switch, no middle tier).
    """
    api, local = Leg("api"), Leg("local")
    answer = _run(_router(api, local, _view(enabled=enabled)))
    assert answer.provenance.adapter == first
    other = local if first == "api" else api
    assert not other.seen, "the first target answering ends the ask"


def _rich_ask() -> AskRequest:
    """One ask with every part a prompt carries, so "the same words" is a real comparison."""
    return AskRequest(
        task="converse.reply",
        instructions="Answer the owner's question in their own words.",
        question="what did I spend on the dentist?",
        shape=TextShape(),
        context=(
            ContextBlock(label="NOW", content='"2026-10-23"', media_type="text/plain"),
            ContextBlock(label="SURFACE_EXTERNAL", content='[{"claim": "dentist"}]'),
        ),
        budget=AskBudget(max_seconds=30),
        sensitivity=frozenset({"financial"}),
    )


def _without_slice(request: AskRequest) -> AskRequest:
    """``request`` with its wall slice removed, so two legs' asks can be compared word for word.

    Each leg is bounded by its own slice - an absolute ``deadline`` and, since #2124, the cap that
    slice stamps on ``budget.max_seconds`` - so those two fields are the only difference a switch
    is allowed to make. Everything the Core actually asked for must match exactly.
    """
    return replace(request, deadline=None, budget=replace(request.budget, max_seconds=None))


def test_the_switch_only_decides_who_is_asked_first() -> None:
    """§20 Q12: a preference is not a fact standard, so it cannot re-cut the question.

    The same business ask reaches whichever engine the switch asks first — instructions, question,
    labelled context, shape, budget and labels included — and the other engine is not asked at
    all. The switch is therefore an order, not an edit: nothing here can lower an action threshold
    or soften what the Core asks for. Only each leg's own wall slice may differ: the absolute
    deadline and the cap that slice stamps on ``budget.max_seconds`` (#2124).
    """
    request = _rich_ask()
    local_first_api, local_first_local = Leg("api"), Leg("local")
    _run(_router(local_first_api, local_first_local, _view()), request)
    api_only_api, api_only_local = Leg("api"), Leg("local")
    _run(_router(api_only_api, api_only_local, _view(enabled=False)), request)

    (local_saw,) = local_first_local.seen
    (api_saw,) = api_only_api.seen
    assert _without_slice(local_saw) == _without_slice(api_saw), (
        "the switch changed the request, not only the order"
    )
    assert local_saw.question == request.question
    assert local_saw.context == request.context
    assert local_saw.sensitivity == request.sensitivity
    window = attempt_window(local_wait(request, _view().settings))
    # The router stamps the slice from a *re-read* clock (`local_deadline - now`), so the value
    # is the window less the wall time elapsed since it was computed. A relative tolerance of
    # 1e-6 is a few microseconds and cannot hold under load; this is the same bound the retry
    # wrapper's sibling test grants that re-stamp (#2124, #2125).
    assert local_saw.budget.max_seconds == pytest.approx(window, abs=1.0), "capped at its own slice"
    assert api_saw.budget == request.budget, "the API leg keeps the caller's own budget"
    # The preference really was the only difference: each state asked one engine and not the other.
    assert local_first_api.seen == []
    assert api_only_local.seen == []


# --- one failure switch, in both directions ------------------------------------------------


def test_a_local_timeout_switches_once_to_the_api() -> None:
    """§20 R03: the local model is the API's availability fallback (§11.1).

    Dial 0 prefers the local engine and does not guard it: when it fails, the API answers, under
    the same permissions and budget the ask already carried. The local leg gets one retry before
    that (#2125), and it is the *second* failure that switches.
    """
    api = Leg("api")
    local = Leg("local", error=TransientInferenceError("local engine is not running"))
    answer = _run(_router(api, local, _view()))
    assert answer.provenance.adapter == "api"
    assert len(local.seen) == 2, "one retry before the switch, and no more"
    assert len(api.seen) == 1
    assert answer.calls == 3, "both local attempts and the API call are in the cost basis"


def test_one_dropped_local_call_is_retried_locally_and_never_reaches_the_api() -> None:
    """#2125: the local leg has the retry level every paid engine already had.

    A model load on first use, a cold-start read timeout, a daemon restart - each is one dropped
    loopback call, and without a retry each one moved the ask to the paid API with the owner's
    context in it. One retry answers this, inside the local slice, and the failed attempt is still
    part of the answer's cost basis.
    """

    class Flaky(Leg):
        """A local leg whose first send is dropped while the model loads."""

        async def ask(self, request: AskRequest) -> AskAnswer:
            if not self.seen:
                self.seen.append(request)
                raise TransientInferenceError("the model is loading")
            return await super().ask(request)

    api, local, stats = Leg("api"), Flaky("local"), SwitchStats()
    answer = _run(_router(api, local, _view(), stats=stats))

    assert answer.provenance.adapter == "local", "the retry answered; nothing switched"
    assert api.seen == []
    assert len(local.seen) == 2
    assert answer.calls == 2, "the dropped send is in the cost basis"
    counts = stats.snapshot()
    assert (counts.switched, counts.reasons, counts.answered_local) == (0, {}, 1)


def test_a_queue_timeout_switches_at_once_without_a_retry() -> None:
    """#2125: nothing was sent, so a retry would only queue behind the send that held the slot."""
    api = Leg("api")
    local = Leg("local", error=LocalQueueTimeoutError("the inference slot was busy"))
    answer = _run(_router(api, local, _view()))

    assert answer.provenance.adapter == "api"
    assert len(local.seen) == 1, "the queue timeout is not retried"
    assert len(api.seen) == 1


def test_a_slice_too_short_for_the_backoff_switches_without_a_retry() -> None:
    """#2125's last bound: no retry starts when its wait would outlast the slice.

    ``CallPolicyAgent``'s own rule (``delay >= remaining``) applies to the local leg like any
    other. A leg that already used most of a two-second slice switches on its first failure rather
    than spending the rest of the slice asleep.
    """
    clock = Clock()
    api = Leg("api")
    local = Spends("local", clock=clock, seconds=1.5, error=TransientInferenceError("down"))
    answer = _run(_router(api, local, _view(seconds=7.0), clock=clock))

    assert answer.text == "from api"
    assert len(local.seen) == 1
    assert len(api.seen) == 1


def test_an_unmeasured_local_leg_keeps_the_apis_cache_counts() -> None:
    """#2021: a local leg that reported nothing used to be added as a zero, wiping them."""
    api = Leg(
        "api",
        usage=Usage(input_tokens=5, output_tokens=2, cost_known=True, cache_read_tokens=100),
    )
    local = Leg("local", error=TransientInferenceError("local engine is not running"))
    answer = _run(_router(api, local, _view()))
    assert (answer.usage.input_tokens, answer.usage.output_tokens) == (5, 2)
    assert answer.usage.cache_read_tokens == 100, "the answering leg's measurement survives"
    assert answer.usage.cost_known is False, "one leg went unmeasured, so the total is a bound"


def test_a_failure_raised_after_an_unmeasured_leg_states_a_bound() -> None:
    """#2073: the error the caller sees must not present an earlier leg's spend as complete.

    Every leg fails, so the loop's own exit hands its spend to the last error. The local leg was
    asked twice (#2125: one retry) and reported 7 in and 3 out each time; the API leg then reported
    nothing at all, which leaves its part of the spend unknown — not a measured zero — so the total
    carried out is a lower bound and says so, exactly as a successful reply's does.
    """
    local_error = TransientInferenceError("local engine is not running")
    local_error.usage = Usage(input_tokens=7, output_tokens=3, cost_known=True)
    api = Leg("api", error=TransientInferenceError("api is down"))
    local = Leg("local", error=local_error)
    with pytest.raises(TransientInferenceError, match="api is down") as raised:
        _run(_router(api, local, _view()))
    spent = raised.value.usage
    assert spent is not None, "what the local leg reported is still the caller's to record"
    assert (spent.input_tokens, spent.output_tokens) == (14, 6), "both local attempts are counted"
    assert spent.cost_known is False, "the API leg reported nothing, so the total is a bound"


def test_a_clearance_refusal_still_tries_the_other_target() -> None:
    """ADR-0033: the switch grants nothing, but a refusal makes the *other* engine worth asking."""
    api = Leg("api")
    local = Leg("local", error=NotClearedError("local is not cleared for health"))
    answer = _run(_router(api, local, _view()))
    assert answer.provenance.adapter == "api"
    assert len(local.seen) == len(api.seen) == 1


def test_both_targets_failing_raises_the_last_failure_and_never_loops() -> None:
    """§20 R07/R08: the second failure ends the ask; neither target is asked again.

    Each leg's own retry level stays inside that leg (#2125): the local leg gets one retry, the
    API leg has the plain policy here, and the ask ends after the API's first failure.
    """
    api = Leg("api", error=TransientInferenceError("api is down"))
    local = Leg("local", error=TransientInferenceError("local is down"))
    router = _router(api, local, _view())
    with pytest.raises(TransientInferenceError, match="api is down"):
        _run(router)
    assert (len(local.seen), len(api.seen)) == (2, 1), "two local attempts, one API, no loop"


def test_zero_switches_allowed_keeps_the_first_target_only() -> None:
    api = Leg("api")
    local = Leg("local", error=TransientInferenceError("local is down"))
    router = _router(api, local, _view(switches=0))
    with pytest.raises(TransientInferenceError):
        _run(router)
    assert not api.seen


def test_a_permanent_failure_propagates_without_a_second_target() -> None:
    """A defect or a bad configuration is not an availability problem: switching pays twice."""
    api = Leg("api", error=ValueError("the request is malformed"))
    local = Leg("local")
    router = _router(api, local, _view(enabled=False))
    with pytest.raises(ValueError, match="malformed"):
        _run(router)
    assert not local.seen


def test_an_exhausted_budget_is_the_owners_policy_not_an_outage() -> None:
    """§20 R09, B05: a leg refusing for want of budget is not swapped for the other target.

    Money, tokens and the ask's own time are the owner's decision (ADR-0028 §5), not the engine's
    availability. Trying the second target would spend a second budget or pass a refusal off as an
    outage, so the reason travels to the Core unchanged. ``max_cost_usd`` admits nothing at this
    layer, so the refusal has to be read as a policy, and the local leg — which would cost no API
    money and is therefore the tempting "free" bypass — stays untouched too (B05).
    """
    api = Leg("api", error=BudgetExhaustedError("the ask budget is spent"))
    local = Leg("local")
    router = _router(api, local, _view(enabled=False))
    with pytest.raises(BudgetExhaustedError, match="budget is spent"):
        _run(router)
    assert not local.seen, "a refusal for money is not an availability failure"


def test_a_money_refusal_keeps_the_api_unsent_when_local_refused_first() -> None:
    """§20 B05: a refusal for money produces no egress at all, whichever leg refused.

    With the dial at the local end the engine is asked first; if *it* refuses for budget, trying
    the API would turn the owner's spending decision into a way to spend after all. B03's zero
    egress holds here, and the router does not launder the refusal through the free-looking engine
    either — it reports the refusal it was given.
    """
    api = Leg("api")
    local = Leg("local", error=BudgetExhaustedError("the ask budget is spent"))
    router = _router(api, local, _view())
    with pytest.raises(BudgetExhaustedError, match="budget is spent"):
        _run(router)
    assert not api.seen, "a refusal for money may not become an API send"


@pytest.mark.parametrize(
    "refusal",
    [
        PermanentInferenceError("task=converse.reply: request is invalid"),
        AttachmentError("task=converse.reply: the provider rejected the picture"),
        ProviderUnavailableError("api: 401 unauthorized"),
    ],
    ids=["bad-request", "bad-attachment", "bad-credentials"],
)
def test_a_typed_refusal_is_not_the_other_targets_to_fix(refusal: Exception) -> None:
    """§20 R09/R10: a refused shape, attachment or credential buys no second target.

    These are decisions about the request or the account, not the engine being unavailable. Handing
    them to the API backup would dress a configuration the owner has to fix up as "the model is
    flaky", and a 401 that falls back quietly never gets fixed. R09 names the bad request, the bad
    attachment and the exhausted budget; R10 names the credential and the typed outage.
    """
    api = Leg("api")
    local = Leg("local", error=refusal)
    with pytest.raises(type(refusal)):
        _run(_router(api, local, _view()))
    assert api.seen == [], "a refusal about the request or the account is not an outage"


# --- readiness belongs to the pair, not to the API (E10) -----------------------------------


def test_api_readiness_does_not_gate_the_local_backup() -> None:
    """§20 E10: an API that is not ready must not make a ready local engine unreachable.

    Readiness is a statement about the pair (§9): with the API offline and a working local model
    the process is ready, and the local leg answers. The router therefore reads no readiness flag
    at all — the switch decides the first target and one failure decides the switch — so a check
    that only looks at ``main`` can never lock the owner out of the engine that does work, and can
    never cause an API send on its own either.
    """
    unready_api = Leg("api", error=TransientInferenceError("api is down"))
    local_first = Leg("local")
    answer = _run(_router(unready_api, local_first, _view(api_ready=False)))
    assert answer.provenance.adapter == "local", "the local engine answers with no API at all"
    assert not unready_api.seen, "a readiness flag is not a reason to contact the API"


# --- the owner's bound ----------------------------------------------------------------------


def test_the_backup_attempt_is_not_given_a_deadline_of_the_routers_making() -> None:
    """§8.3.3: the local leg ends inside the local wait; the API leg is stamped by nobody.

    The old shape ended both legs inside one 30 s bound. Now the local wait is the owner's own
    figure and the API leg keeps the caller's bound — here there is none, so the router must not
    invent one out of what the local phase did or did not spend.
    """
    clock = Clock()
    api = Leg("api")
    local = Leg("local", error=TransientInferenceError("local is down"))
    router = _router(api, local, _view(seconds=30.0), clock=clock)
    _run(router)
    assert local.seen[0].deadline == NOW + timedelta(seconds=30.0 - FINALIZE_RESERVE_SECONDS)
    assert api.seen[0].deadline is None, "no fixed slice comes from the local phase's spend"


def test_an_earlier_caller_deadline_never_lengthens_the_attempt() -> None:
    """Whichever bound is sooner wins: the caller's own deadline is respected, never extended."""
    api = Leg("api")
    local = Leg("local", error=TransientInferenceError("local is down"))
    sooner = NOW + timedelta(seconds=10)
    router = _router(api, local, _view(seconds=30.0))
    _run(router, _ask(deadline=sooner))
    assert local.seen[0].deadline == NOW + timedelta(seconds=10 - FINALIZE_RESERVE_SECONDS)
    assert api.seen[0].deadline == sooner, "the API leg keeps the caller's own instant"

    later = NOW + timedelta(seconds=120)
    api_leg = Leg("api")
    local_leg = Leg("local", error=TransientInferenceError("local is down"))
    _run(_router(api_leg, local_leg, _view(seconds=30.0)), _ask(deadline=later))
    # A later caller deadline is not cut down to the local wait: the two figures are separate now,
    # where the old 30 s split left the API leg 25 s (§8.3.3).
    assert local_leg.seen[0].deadline == NOW + timedelta(seconds=30 - FINALIZE_RESERVE_SECONDS)
    assert api_leg.seen[0].deadline == later


def test_no_time_left_fails_explicitly_without_calling_anyone() -> None:
    """A reply with no time left says so; it never starts an attempt it cannot finish."""
    api, local = Leg("api"), Leg("local")
    router = _router(api, local, _view(seconds=30.0))
    with pytest.raises(BudgetExhaustedError, match="no time"):
        _run(router, _ask(deadline=NOW - timedelta(seconds=1)))
    assert not api.seen
    assert not local.seen


class Hangs(Leg):
    """A leg that is still waiting when the owner cancels the reply."""

    def __init__(self, label: str) -> None:
        super().__init__(label)
        self.waiting = asyncio.Event()

    async def ask(self, request: AskRequest) -> AskAnswer:
        if self.error is not None:
            return await super().ask(request)
        self.seen.append(request)
        self.waiting.set()
        await asyncio.Event().wait()
        raise AssertionError("a cancelled attempt never returns an answer")


def test_a_cancelled_reply_starts_no_second_call_and_is_not_remembered() -> None:
    # §20 B10: the owner cancelling is not a failure the other target may survive. Folded into the
    # switch it would ask the API — a new call for a reply nobody is waiting for — and publish its
    # answer. And because nothing was tried, the next ask of the same words still switches normally
    # rather than being told the API target was already spent.

    async def scenario() -> tuple[Leg, Hangs, str | None]:
        api, local = Leg("api"), Hangs("local")
        router = _router(api, local, _view(seconds=30.0), clock=Clock())
        reply = asyncio.create_task(router.ask(_ask()))
        await asyncio.wait_for(local.waiting.wait(), 1.0)
        reply.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reply
        assert not api.seen, "a cancelled reply starts no new call (§20 B10)"
        local.error = TransientInferenceError("the local engine is down")
        again = await router.ask(_ask())
        return api, local, again.text

    api, local, text = asyncio.run(scenario())
    # One send in the cancelled phase, then the local leg's one retry and the switch (#2125).
    assert len(local.seen) == 3, "the first target was asked once, then twice in the second phase"
    assert text == "from api", "the next ask still switches: nothing about the cancel was kept"
    assert len(api.seen) == 1


def test_a_cancel_still_ends_an_api_wait_that_has_no_deadline() -> None:
    """A29: no artificial total does not mean a wait nobody can stop.

    With the API leg on its own allowance (§8.3.3) nothing in the router caps it, so the cancel has
    to be what ends the wait: the owner closing the reply cancels the send and the answer is never
    published. This is the other half of A29 — the total is gone, cancellation is not.
    """

    async def scenario() -> tuple[Hangs, SwitchStats, int]:
        api, local = Hangs("api"), Leg("local", error=TransientInferenceError("local is down"))
        stats = SwitchStats()
        router = _router(api, local, _view(seconds=30.0), clock=Clock(), stats=stats)
        reply = asyncio.create_task(router.ask(_ask()))
        await asyncio.wait_for(api.waiting.wait(), 1.0)
        assert len(local.seen) == 2, "the switch already happened; this waits on the API"
        reply.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reply
        return api, stats, len(api.seen)

    _, stats, asked = asyncio.run(scenario())
    assert asked == 1, "the API was tried once and the cancel ended that wait"
    assert stats.snapshot().answered_api == 0, "a cancelled reply publishes no answer"


def test_the_local_wait_is_the_owners_own_figure_not_a_split_of_a_bound() -> None:
    """§8.3.3: 120 s locally for an interactive reply, and the reserve comes out of that."""
    assert local_wait(_ask(), _view().settings) == pytest.approx(120.0)
    assert local_wait(_ask(), _view(seconds=30.0).settings) == pytest.approx(30.0)
    assert attempt_window(120.0) == pytest.approx(120.0 - FINALIZE_RESERVE_SECONDS)
    assert attempt_window(30.0) == pytest.approx(30.0 - FINALIZE_RESERVE_SECONDS)


def test_a_caller_budget_only_shortens_the_local_wait() -> None:
    """The caller's own cap is a cap: it never extends the owner's figure, and it is never split."""
    generous = replace(_ask(), budget=AskBudget(max_seconds=600))
    assert local_wait(generous, _view().settings) == pytest.approx(120.0)
    short = replace(_ask(), budget=AskBudget(max_seconds=20))
    assert local_wait(short, _view().settings) == pytest.approx(20.0)


def test_a_background_local_wait_is_300_seconds_unless_someone_bounded_it() -> None:
    """§8.3.3: unbounded background work waits 300 s; a setting or a budget shortens it."""
    ask = replace(_ask(), task="ingest.extract", budget=AskBudget())
    assert local_wait(ask, _view().settings) == pytest.approx(BACKGROUND_LOCAL_SECONDS)
    assert local_wait(ask, _view(background=45.0).settings) == pytest.approx(45.0)
    capped = replace(ask, budget=AskBudget(max_seconds=30))
    assert local_wait(capped, _view().settings) == pytest.approx(30.0)


def test_a_generous_background_budget_never_widens_the_owners_figure() -> None:
    """#2033: the owner's figure is the base, so a longer caller budget is clamped not adopted."""
    ask = replace(_ask(), task="ingest.extract", budget=AskBudget(max_seconds=600))
    assert local_wait(ask, _view(background=45.0).settings) == pytest.approx(45.0)
    assert local_wait(ask, _view().settings) == pytest.approx(BACKGROUND_LOCAL_SECONDS)
    short = replace(ask, budget=AskBudget(max_seconds=20))
    assert local_wait(short, _view(background=45.0).settings) == pytest.approx(20.0)


@pytest.mark.parametrize(
    ("task", "budget", "owner_window", "deadline_after"),
    [
        ("converse.reply", None, None, None),
        ("converse.reply", 30, None, None),
        ("converse.reply", 600, None, None),
        ("converse.reply", 600, 600, 60),
        ("ingest.extract", None, None, None),
        ("ingest.extract", 30, None, None),
        ("ingest.extract", 600, None, None),
        ("ingest.extract", None, 600, None),
        ("ingest.extract", 600, 600, 60),
    ],
)
def test_the_slice_the_router_grants_is_the_bound_the_adapter_really_gets(
    task: str, budget: int | None, owner_window: float | None, deadline_after: float | None
) -> None:
    """#2124: one number reaches both ends, instead of two that happen to agree.

    The router used to stamp the transport's cap only for a background ask with an explicitly
    configured owner window - and that setting defaults to ``None``. On a default deployment the
    local send was therefore cut at the adapter's own 120 s default while the router waited 300 s,
    and the cut looked like a transient timeout that switched to the paid API. The slice now
    reaches the physical client on every path, so what the leg is granted and what the adapter
    enforces are the same figure by construction.
    """
    api, local = Leg("api"), Leg("local")
    view = _view(background=owner_window)
    deadline = NOW + timedelta(seconds=deadline_after) if deadline_after is not None else None
    request = replace(_ask(), task=task, budget=AskBudget(max_seconds=budget), deadline=deadline)
    _run(_router(api, local, view, clock=Clock()), request)

    wait = local_wait(request, view.settings)
    if deadline is not None:
        wait = min(wait, (deadline - NOW).total_seconds())
    granted = attempt_window(wait)
    (saw,) = local.seen
    assert granted >= MIN_SLICE_SECONDS, "the leg is started, so the slice is a real bound"
    # The local leg's retry wrapper re-stamps each attempt with what is *left* of the ask's
    # wall clock (#2125), so the transport hears the slice less the microseconds spent reaching
    # it. The tolerance is wall clock, not arithmetic: a loaded runner must not read as a
    # different slice.
    assert saw.budget.max_seconds == pytest.approx(granted, abs=1.0), (
        "the transport hears the same slice"
    )
    assert saw.deadline == (
        deadline
        if deadline and deadline < NOW + timedelta(seconds=granted)
        else NOW + timedelta(seconds=granted)
    )


@pytest.mark.parametrize(
    ("seconds", "window"),
    [(120.0, 115.0), (30.0, 25.0), (10.0, 5.0), (5.0, 0.0), (3.0, 0.0), (0.0, 0.0)],
)
def test_an_attempt_window_keeps_the_reserve_and_never_goes_negative(
    seconds: float, window: float
) -> None:
    """One figure, one subtraction; nothing left is zero, which means "do not start"."""
    assert attempt_window(seconds) == pytest.approx(window)


# --- the saved preference is read per ask ---------------------------------------------------


def test_flipping_the_switch_applies_to_the_next_ask() -> None:
    api, local = Leg("api"), Leg("local")
    state = {"view": _view()}

    def read() -> RoutingView:
        return state["view"]

    router = LocalRouterAgent(api, lambda: local, state=read, clock=Clock())
    assert _run(router).provenance.adapter == "local"
    state["view"] = state["view"].model_copy(
        update={"settings": state["view"].settings.model_copy(update={"enabled": False})}
    )
    assert _run(router).provenance.adapter == "api"
    assert len(local.seen) == 1
    assert len(api.seen) == 1


def test_attaching_a_local_engine_takes_effect_without_a_restart() -> None:
    api, local = Leg("api"), Leg("local")
    bound: dict[str, Leg | None] = {"agent": None}
    state = {"view": _view(local=False)}
    router = LocalRouterAgent(
        api, lambda: bound["agent"], state=lambda: state["view"], clock=Clock()
    )
    assert _run(router).provenance.adapter == "api", "no local engine yet"
    bound["agent"] = local
    state["view"] = _view()
    assert _run(router).provenance.adapter == "local"


def test_an_ask_keeps_the_view_it_started_with() -> None:
    """The switch budget stays frozen; later reads may only revoke local sends (ADR-0052)."""
    reads: list[int] = []
    initial, later = _view(switches=0), _view(switches=1)

    def read() -> RoutingView:
        reads.append(1)
        return initial if len(reads) == 1 else later

    api, local = Leg("api"), Leg("local", error=TransientInferenceError("local is down"))
    router = LocalRouterAgent(api, lambda: local, state=read, clock=Clock())
    with pytest.raises(TransientInferenceError):
        _run(router)
    assert len(reads) >= 2, "local sends also check whether the owner revoked permission"
    assert not api.seen, "the switch budget frozen at the start is the one that rules this reply"


def test_the_router_reports_its_own_name() -> None:
    assert _router(Leg("api"), None, _view()).name == "local-router"


# --- one wait per leg: the queue's time is already spent (B01) ----------------------------


def test_a_queued_turn_never_regains_the_time_it_already_spent() -> None:
    """B01: five seconds in the queue leave 25, not a fresh 30 (#773 §15)."""
    api, local = Leg("api"), Leg("local", error=TransientInferenceError("down"))
    router = _router(api, local, _view(), clock=Clock())
    bounded = NOW + timedelta(seconds=25)
    _run(router, _ask(deadline=bounded))
    seen = local.seen + api.seen
    assert len(seen) == 3, "the local leg's retry (#2125), then the API"
    assert all(request.deadline is not None for request in seen)
    # Neither leg may be given time the turn no longer has, and the local leg is capped at its
    # own wait rather than at the whole remaining bound.
    assert all(request.deadline <= bounded for request in seen)  # type: ignore[operator]
    assert local.seen[0].deadline is not None
    assert local.seen[0].deadline <= NOW + timedelta(seconds=LOCAL_WAIT)


def test_a_turn_with_no_time_left_never_starts_a_leg() -> None:
    """A bound already spent at the entry is an explicit failure, not a call (#773 §15)."""
    api, local = Leg("api"), Leg("local")
    router = _router(api, local, _view(), clock=Clock())
    with pytest.raises(BudgetExhaustedError):
        _run(router, _ask(deadline=NOW + timedelta(seconds=FINALIZE_RESERVE_SECONDS)))
    assert not api.seen
    assert not local.seen


def test_a_caller_deadline_still_covers_both_legs() -> None:
    """B02/B03: an expiry the caller really set is not recomputed for the backup leg.

    The local target spends 12 s on each of its two attempts (#2125) before it fails. The API may
    then be tried, and it keeps the caller's own instant — an absolute deadline the local leg was
    already measured against — rather than being handed a fresh share of it. What §8.3.3 rules out
    is the other direction: the local phase's spend must not decide what the API has left.
    """
    clock = Clock()
    down = TransientInferenceError("the first target went away")
    api = Leg("api")
    local = Spends("local", clock=clock, seconds=12.0, error=down)
    deadline = NOW + timedelta(seconds=30)
    _run(_router(api, local, _view(seconds=30), clock=clock), _ask(deadline=deadline))
    assert (len(local.seen), len(api.seen)) == (2, 1)
    assert local.seen[0].deadline is not None
    assert local.seen[0].deadline <= deadline
    assert api.seen[0].deadline == deadline, "the caller's own bound, not the local leg's leftover"


def test_a_reply_is_not_cut_at_the_old_fixed_total() -> None:
    """A29/§8.3.3: with no caller deadline there is no fixed total, and no leftover for the API.

    The local engine uses its whole 115 s window and fails; the reply is not cancelled at the old
    120 s total and the API is not handed a 25 s remainder. It is asked with no deadline of the
    router's making, so its own budget decides how long it may take (here 60 s more, 175 s in all).
    """
    clock = Clock()
    down = TransientInferenceError("the first target went away")
    api = Spends("api", clock=clock, seconds=60.0)
    local = Spends("local", clock=clock, seconds=LOCAL_WAIT - FINALIZE_RESERVE_SECONDS, error=down)
    answer = _run(_router(api, local, _view(), clock=clock))
    assert answer.text == "from api"
    assert (clock.now - NOW).total_seconds() == pytest.approx(
        LOCAL_WAIT - FINALIZE_RESERVE_SECONDS + 60.0
    )
    assert (clock.now - NOW).total_seconds() > 120.0, "past the old fixed 120 s total"
    assert api.seen[0].deadline is None, "the router stamped no cap on the API leg"


def test_a_spent_business_deadline_starts_no_second_leg() -> None:
    """B04: a spent *local wait* may switch; a spent *caller deadline* may not send again.

    The caller gave this ask 30 s and the local engine uses all of it before failing, so nothing is
    left for the other leg. The owner gets that failure rather than an attempt the router would
    have to cut off on its first byte. (Spending only the local wait is no longer that case: see
    the A29 test above.)
    """
    clock = Clock()
    down = TransientInferenceError("the first target went away")
    api = Leg("api")
    local = Spends("local", clock=clock, seconds=30.0, error=down)
    stats = SwitchStats()
    with pytest.raises(TransientInferenceError):
        _run(
            _router(api, local, _view(seconds=60), clock=clock, stats=stats),
            _ask(deadline=NOW + timedelta(seconds=30)),
        )
    assert len(local.seen) == 1
    assert api.seen == [], "the caller's deadline is spent, so there is no second send"
    assert stats.snapshot().failed == 1


# --- one frozen prompt, only the slice is redrawn (S11) -----------------------------------


def test_a_switch_re_sends_the_frozen_prompt_unchanged() -> None:
    """§20 S11: the second leg gets the request the first leg got, not a rebuilt or trimmed one.

    Context reduction has already run by the time ``ask`` is called, so a leg that failed must not
    cause it to run again: with reduction in front of the router, a per-leg rebuild would multiply
    that work for every retry and could hand the backup a different question than the one the
    owner's deadline was set for. The only field a leg may see differently is the bound it is
    given: the local leg ends inside the local wait, the API leg keeps the caller's own instant
    (§8.3.3).
    """
    clock = Clock()
    api = Leg("api")
    local = Leg("local", error=TransientInferenceError("the local engine is down"))
    router = _router(api, local, _view(seconds=30.0), clock=clock)
    frozen = replace(
        _ask(),
        context=(ContextBlock(label="SURFACE_EXTERNAL", content='{"entries": []}'),),
    )
    _run(router, frozen)
    first, second = local.seen[0], api.seen[0]
    assert second is not first
    assert _without_slice(second) == _without_slice(first), "only the wall slice differs per leg"
    assert replace(second, deadline=None) == frozen, "nothing was reduced, trimmed or restamped"
    assert local.seen[1].question == first.question, "the retry asks the same words again (#2125)"


def test_a_rich_ask_reaches_the_api_leg_unrewritten() -> None:
    """§20 Q17: the same task and context reach both ends, and nothing is rewritten per leg.

    S11 pins the frozen prompt for the plain ask. This pins it for the ask that actually carries
    framing worth rewriting — instructions, two labelled context blocks, a shape and a sensitivity
    set — on the path where a rewrite would be most tempting: the local model failed and the
    backup is the API, which could be handed a tidied-up version. Dropping the context a small
    window cannot hold, or reframing it as a "local candidate", would make the two answers
    incomparable and would price a weaker engine as the same ask (§20 Q17, §10.3). The API leg
    therefore sees the value the local leg saw, with the bound it was given as the only
    difference.
    """
    api = Leg("api")
    local = Leg("local", error=TransientInferenceError("the local engine is down"))
    router = _router(api, local, _view(seconds=30.0), clock=Clock())
    frozen = _rich_ask()
    _run(router, frozen)

    (api_saw,) = api.seen
    local_saw, retry = local.seen
    assert [retry.instructions, retry.question, retry.context] == [
        frozen.instructions,
        frozen.question,
        frozen.context,
    ], "the one retry re-sends the same words (#2125)"
    assert local_saw.instructions == frozen.instructions
    assert local_saw.question == frozen.question
    assert local_saw.shape == frozen.shape
    assert [block.label for block in local_saw.context] == ["NOW", "SURFACE_EXTERNAL"]
    assert local_saw.context == frozen.context
    assert local_saw.sensitivity == frozen.sensitivity
    assert _without_slice(api_saw) == _without_slice(local_saw), "the API leg saw a rewrite"


# --- what the owner can see afterwards (#773 §16) -----------------------------------------


def test_an_answer_from_the_first_target_is_counted_without_a_switch() -> None:
    stats = SwitchStats()
    _run(_router(Leg("api"), Leg("local"), _view(), stats=stats))
    counts = stats.snapshot()
    assert (counts.asks, counts.first_local, counts.answered_local) == (1, 1, 1)
    assert counts.switched == 0
    assert counts.reasons == {}


def test_a_failed_first_target_is_counted_with_its_reason() -> None:
    """A switch that leaves no trace is indistinguishable from a bug, so the reason is counted."""
    stats = SwitchStats()
    local = Leg("local", error=TimeoutError("local is slow"))
    _run(_router(Leg("api"), local, _view(), stats=stats))
    counts = stats.snapshot()
    assert counts.first_local == 1
    assert counts.answered_api == 1
    assert counts.switched == 1
    assert counts.reasons == {"timeout": 1}


def test_both_targets_failing_is_counted_as_one_failed_ask() -> None:
    stats = SwitchStats()
    api = Leg("api", error=TransientInferenceError("api is down"))
    local = Leg("local", error=TransientInferenceError("local is down"))
    with pytest.raises(TransientInferenceError):
        _run(_router(api, local, _view(), stats=stats))
    counts = stats.snapshot()
    assert counts.asks == 1
    assert counts.failed == 1
    assert counts.answered_api == 0
    assert counts.answered_local == 0


def test_how_long_the_reply_took_is_counted_with_the_answer() -> None:
    """§16 asks for the reply's own duration: what the owner waited for, not one leg's timer."""
    clock = Clock()
    stats = SwitchStats(clock=clock)
    local = Spends("local", clock=clock, seconds=2.5)
    _run(_router(Leg("api"), local, _view(), clock=clock, stats=stats))
    counts = stats.snapshot()
    assert counts.last_latency_ms == 2500
    assert counts.last_at == clock.now, "the duration and the timestamp describe the same instant"


def test_the_duration_covers_both_legs_and_is_not_the_first_one() -> None:
    """A switch is one reply: the number has to be the whole ask, not the attempt that failed."""
    stats = SwitchStats()
    clock = Clock()
    local = Spends("local", clock=clock, seconds=3.0, error=TimeoutError("local is slow"))
    api = Spends("api", clock=clock, seconds=1.5)
    _run(_router(api, local, _view(), clock=clock, stats=stats))
    assert stats.snapshot().last_latency_ms == 4500


def test_a_reply_that_never_came_is_timed_too() -> None:
    """The last of the three record sites: a failed ask still spent the owner's time."""
    stats = SwitchStats()
    clock = Clock()
    local = Spends("local", clock=clock, seconds=2.0, error=TimeoutError("local is slow"))
    api = Leg("api", error=TransientInferenceError("api is down"))
    with pytest.raises(TransientInferenceError):
        _run(_router(api, local, _view(), clock=clock, stats=stats))
    counts = stats.snapshot()
    assert counts.last_latency_ms == 2000
    assert counts.reasons == {"error": 1}, "one reason per ask: the failure that ended it"


def test_no_time_left_is_counted_as_out_of_time() -> None:
    """Nothing was called, so the reason has to say that rather than blaming an engine."""
    stats = SwitchStats()
    clock = Clock(advance=120.0)
    with pytest.raises(BudgetExhaustedError):
        _run(_router(Leg("api"), Leg("local"), _view(), clock=clock, stats=stats))
    counts = stats.snapshot()
    assert counts.failed == 1
    assert counts.reasons == {"out-of-time": 1}


def test_an_ask_with_routing_off_is_not_counted_at_all() -> None:
    """These counters explain switching; an untouched path has nothing to explain."""
    stats = SwitchStats()
    _run(_router(Leg("api"), Leg("local"), _view(enabled=False), stats=stats))
    assert stats.snapshot().asks == 0


def test_the_counters_are_optional_so_a_bare_router_still_runs() -> None:
    answer = _run(_router(Leg("api"), Leg("local"), _view(enabled=False)))
    assert answer.provenance.adapter == "api"


# --- the sends an uninstall has to wait for (D15) -----------------------------------------


def test_a_local_send_is_counted_while_it_is_being_written() -> None:
    """Deleting the model must not cut a reply the owner is waiting for (§8.2, D15)."""
    sends = LocalSends()
    seen: list[int] = []

    class Watcher(Leg):
        """Notes the count the router publishes while the local leg is answering."""

        async def ask(self, request: AskRequest) -> AskAnswer:
            seen.append(sends.count)
            return await super().ask(request)

    _run(_router(Leg("api"), Watcher("local"), _view(), sends=sends))
    assert seen == [1], "the send is counted for the whole time it runs"
    assert sends.count == 0, "and released when it finishes"


def test_an_api_send_is_not_counted_as_a_local_one() -> None:
    """The count answers one question — what is still reading the local model — and only that."""
    sends = LocalSends()
    _run(_router(Leg("api"), Leg("local"), _view(enabled=False), sends=sends))
    assert sends.count == 0


def test_a_failed_local_send_still_releases_the_count() -> None:
    """Otherwise one failure would keep the model undeletable until a restart."""
    sends = LocalSends()
    local = Leg("local", error=TransientInferenceError("the model went away"))
    with pytest.raises(TransientInferenceError):
        _run(_router(Leg("api"), local, _view(switches=0), sends=sends))
    assert sends.count == 0


def test_waiting_for_idle_answers_at_once_when_nothing_is_running() -> None:
    new_sends = LocalSends()
    assert asyncio.run(new_sends.wait_idle(0.0)) is True


def test_waiting_for_idle_gives_up_when_a_send_outlives_the_bound() -> None:
    """A reply that never finishes is reported, so the owner is told instead of losing the model."""
    new_sends = LocalSends()
    new_sends.begin()
    assert asyncio.run(new_sends.wait_idle(0.01)) is False
    assert new_sends.count == 1


def test_a_send_that_finishes_while_the_uninstall_waits_wakes_it() -> None:
    """The wait is on the event, not a poll, so the delete starts the moment the reply ends."""
    new_sends = LocalSends()
    new_sends.begin()

    async def run() -> bool:
        waiting = asyncio.create_task(new_sends.wait_idle(5.0))
        await asyncio.sleep(0)
        new_sends.end()
        return await waiting

    assert asyncio.run(run()) is True


# --- a permission is not the dial's to grant (S01) -----------------------------------------


def _uncleared_api(inner: Leg) -> ClearedAgent:
    """The API slot behind its trust check, cleared for nothing but ``general``."""
    return ClearedAgent(inner, EngineTrust.of(TrustLevel.CLOUD))


def test_a_local_failure_does_not_open_the_api_to_a_label_it_may_not_see() -> None:
    """S01 the other way: local first fails, and the API backup still refuses unsent."""
    inner = Leg("api")
    api = _uncleared_api(inner)
    local = Leg("local", error=TransientInferenceError("connection refused"))
    router = _router(api, local, _view())

    with pytest.raises(NotClearedError):
        _run(router, _ask(sensitivity=frozenset({"health"})))

    assert inner.seen == [], "a failed local leg is not a clearance for the API"
    assert len(local.seen) == 2, "the local leg's own retry is local, so the labels stay local"


def test_a_provider_saved_mid_ask_is_never_asked_for_the_old_ask() -> None:
    """S08: with local preferred the API leg is only reached seconds later — and B is not it.

    The ask froze binding A when it began; by the time the local leg has failed, the slot holds B.
    A's permission must not be B's to answer with, and B must not quietly sit in A's place, so the
    ask ends as an unavailable binding with zero sends to either provider (handoff line 280).
    """

    class Swapping(Leg):
        """A local leg whose own failure is when the owner saves another API provider."""

        async def ask(self, request: AskRequest) -> AskAnswer:
            runtime.replace("main", second)
            return await super().ask(request)

    runtime = RuntimeAgent()
    first, second = Leg("first"), Leg("second")
    runtime.replace("main", first)
    local = Swapping("local", error=TransientInferenceError("the model is not loaded"))
    router = _router(runtime, local, _view(), peer=runtime.main_peer)

    with pytest.raises(EngineUnavailableError):
        _run(router)

    assert second.seen == [], "the provider saved mid-ask is never asked about the old ask"
    assert first.seen == [], "the frozen binding is gone, so it is not sent either"
    assert len(local.seen) == 2, "the local leg's own retry, then the binding check ends the ask"


# --- nothing runs beside the answer (§8.3.4): one engine per ask, no comparison ------------


class ApiLeg(Leg):
    """A leg whose answer carries the request id a pair used to be named after."""

    def __init__(self, label: str, *, request_id: str | None = "req-1") -> None:
        super().__init__(label)
        self.request_id = request_id

    async def ask(self, request: AskRequest) -> AskAnswer:
        answer = await super().ask(request)
        assert answer.provenance is not None
        return replace(answer, provenance=replace(answer.provenance, request_id=self.request_id))


def test_a_local_answer_is_not_compared_with_the_api() -> None:
    # §8.3.4: there is nothing to compare and nothing to run beside the reply. The local engine
    # answers this request, and no second engine is asked the same question for a verdict nobody
    # reads — the old sampler would have run the API leg beside it.
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view())
    answer = _run(router)
    assert (answer.provenance.adapter, len(local.seen), api.seen) == ("local", 1, [])


def test_a_pictured_reply_is_the_same_interactive_ask_for_the_switch() -> None:
    # I04, §12: the runtime stamps a request that carries a picture "<task>@<media>", and that is
    # still one user waiting for one reply. The switch chooses its engine like the plain form, and
    # the route key is the same base task rather than the stamped spelling.
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view())
    request = replace(_ask(), task="converse.reply@media")
    answer = _run(router, request)
    assert answer.provenance.adapter == "local", "local-first asks local for a pictured reply too"
    assert [seen.task for seen in local.seen] == ["converse.reply@media"], "by the same route key"


def test_routing_off_restores_the_old_answer_for_a_tasked_request() -> None:
    # R12: off is the routing this app had before #773 for every task spelling, including the
    # "task@media" form the runtime uses to pick an engine. The router adds nothing and the
    # request reaches the API leg exactly as it was handed in.
    api, local = Leg("api"), Leg("local")
    router = _router(api, local, _view(enabled=False))
    request = replace(_ask(), task="converse.reply@media")
    answer = _run(router, request)
    assert answer.provenance.adapter == "api"
    assert api.seen == [request]
    assert api.seen[0] is request, "unchanged, not a copy the router rebuilt"
    assert local.seen == [], "off never reaches the local engine, whatever the task"


def test_with_no_local_a_failure_is_the_apis_own_and_not_a_fake_answer() -> None:
    # R17: with nothing to fall back to, the router says so by raising what the API raised. It
    # does not invent an answer, does not turn a transport failure into a budget error, and
    # starts no install to manufacture a fallback.
    api = Leg("api", error=TransientInferenceError("connection refused"))
    router = _router(api, None, _view(local=False))
    with pytest.raises(TransientInferenceError):
        _run(router)
    assert len(api.seen) == 1, "one attempt, no retry loop of the router's own"


def test_off_measures_nothing() -> None:
    # §20 R01, SW04: with the local feature off, the ask is the legacy path — the API answers and
    # the local engine is never called. "Disable local" stops routing and any measurement alike
    # (§8.2), and there is no comparison in either state to keep sampling (§8.3.4).
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(enabled=False))
    answer = _run(router)
    assert answer.provenance.adapter == "api"
    assert local.seen == []


def _long_ask(tokens: int = 4000) -> AskRequest:
    """An ask whose context alone is far past every window these tests set."""
    return replace(_ask(), context=(ContextBlock(label="SURFACE_EXTERNAL", content="字" * tokens),))


def test_an_ask_past_the_local_window_is_not_sent_to_the_local_engine() -> None:
    """R13: the middle tier answers instead of a model being handed a prompt it will cut."""
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    router = _router(api, local, _view(window=1024), stats=stats)
    answer = _run(router, _long_ask())
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    assert local.seen == [], "the request was never handed over to be cut"
    assert len(api.seen) == 1
    counts = stats.snapshot()
    # The dial is unchanged and so is the first target it picked: local is still what this owner
    # asked for, it just could not read this one.
    assert (counts.first_local, counts.answered_api, counts.switched) == (1, 1, 1)
    assert counts.reasons == {"too-large": 1}
    assert counts.last_reason == "too-large"


def test_a_shape_the_local_check_cannot_verify_is_not_given_to_the_local_leg() -> None:
    """#2117: a wrong shape nobody could check must not leave here looking conforming.

    ``multipleOf`` is assertional in the schema's owner and unimplemented in the checker, so a
    local answer that "conforms" could still be refused by ``model_validate`` — the mission
    failure this replaces with an API answer. The local re-ask is only ever useful when the router
    can tell a good answer from a bad one, so the leg is not offered this ask.
    """
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    shape = JsonShape({"type": "object", "properties": {"n": {"type": "integer", "multipleOf": 2}}})
    router = _router(api, local, _view(), stats=stats)
    answer = _run(router, replace(_ask(), shape=shape))
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    assert local.seen == [], "no local answer nobody can verify"
    assert len(api.seen) == 1
    counts = stats.snapshot()
    assert (counts.first_local, counts.answered_api, counts.not_asked) == (1, 1, 1)
    assert counts.reasons == {"unverifiable": 1}
    assert counts.last_reason == "unverifiable"


def test_a_shape_the_local_check_can_verify_still_goes_to_the_local_leg() -> None:
    """The other half of #2117: the gate is the unchecked keyword, not the presence of a schema.

    ``format: date-time`` is what Pydantic writes for a ``datetime`` field *and* what the checker
    now reads, so a shape carrying one stays cheap and local. Taking every JSON shape to the API
    would pay for the fix twice.
    """
    api, local = ApiLeg("api"), Leg("local")
    shape = JsonShape(
        {"type": "object", "properties": {"at": {"type": "string", "format": "date-time"}}}
    )
    answer = _run(_router(api, local, _view()), replace(_ask(), shape=shape))
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")
    assert api.seen == []


def test_without_an_api_peer_a_shape_nobody_can_check_is_still_answered_locally() -> None:
    """With nowhere else to go, an unverified answer beats no answer — the filters' own rule."""
    local = Leg("local")
    shape = JsonShape({"type": "object", "properties": {"items": {"uniqueItems": True}}})
    router = _router(ApiLeg("api"), local, _view(), peer=lambda: None)
    answer = _run(router, replace(_ask(), shape=shape))
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")


def test_the_ask_that_does_not_fit_reaches_the_api_whole() -> None:
    """R13: no trimming and no relabelling — the middle tier gets the ask the caller made."""
    api, local = ApiLeg("api"), Leg("local")
    request = replace(_long_ask(), sensitivity=frozenset({"personal"}))
    router = _router(api, local, _view(window=1024))
    _run(router, request)
    sent = api.seen[0]
    assert [block.content for block in sent.context] == [block.content for block in request.context]
    assert (sent.question, sent.instructions) == (request.question, request.instructions)
    assert sent.sensitivity == frozenset({"personal"}), "a label is never dropped to make it fit"


def test_an_ask_that_fits_the_window_is_still_answered_locally() -> None:
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(window=8192))
    answer = _run(router, _long_ask(100))
    assert answer.provenance.adapter == "local"
    assert len(local.seen) == 1
    assert not api.seen


def test_the_window_is_a_ceiling_so_an_ask_that_exactly_fills_it_fits() -> None:
    """The guard is "bigger than", never "as big as": a request at the window is read whole."""
    request = _ask()
    exact = request_tokens(request)
    local = Leg("local")
    fits = _run(_router(ApiLeg("api"), local, _view(window=exact)), request)
    assert fits.provenance.adapter == "local"
    over = _run(_router(ApiLeg("api"), Leg("local"), _view(window=exact - 1)), request)
    assert over.provenance.adapter == "api"


def test_an_ask_that_fits_the_window_but_not_the_room_goes_to_the_api() -> None:
    """R13: the room is what the engine enforces, and it is about half the window it reports.

    This is the case the window check could not see: a 4K-token ask against an 8192 window looks
    comfortable and is twice the 4098 the runtime was measured to take, so the local leg would have
    answered the first half of the question.
    """
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    router = _router(api, local, _view(window=8192, room=2048), stats=stats)
    answer = _run(router, _long_ask(4000))
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    assert local.seen == [], "the request was never handed over to be cut"
    assert stats.snapshot().reasons == {"too-large": 1}


def test_the_room_is_a_ceiling_so_an_ask_that_exactly_fills_it_fits() -> None:
    """The guard is "bigger than", never "as big as": an ask at the measured room is read whole."""
    request = _ask()
    exact = request_tokens(request)
    fits = _run(_router(ApiLeg("api"), Leg("local"), _view(window=8192, room=exact)), request)
    assert fits.provenance.adapter == "local"
    over = _run(
        _router(ApiLeg("api"), Leg("local"), _view(window=8192, room=exact - 1)),
        request,
    )
    assert over.provenance.adapter == "api"


def test_one_picture_is_priced_at_what_the_engine_charged_for_it() -> None:
    """The number is a measurement, so it is pinned: 730 prompt tokens, per picture (§20 R13).

    Measured 2026-10-25 on this build's runtime (Ollama 0.32.4, ``moondream:1.8b``, a served 4096
    window, the body ``OpenAIAgent`` builds): the same text alone priced 62 tokens and one picture
    above it priced 730, at 64x64, 512x512 and 2048x2048 alike — so the charge is not the file's
    size and not the picture's pixels — and two pictures priced 1 460. Change this number and the
    window check changes with it, which is why it is asserted here rather than only in a docstring.
    """
    assert _picture_tokens(_with_file()) == 730
    assert _picture_tokens(_ask()) == 0
    assert _picture_tokens(_with_file("text/plain")) == 0


def test_a_picture_is_weighed_against_the_room_the_engine_really_takes() -> None:
    """R13: text that fits and a picture that does not is an ask the engine cuts in the middle.

    The text estimate is a floor and stays one; this comparison is the whole ask, which is why the
    picture is added here instead of inside :func:`request_tokens`. One picture is 730 tokens — 36%
    of the 2050 a 4096 window leaves — so the band this closes is not a rounding error.
    """
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    request = _with_file()
    picture_room = request_tokens(request) + _picture_tokens(request)
    router = _router(api, local, _view(window=8192, room=picture_room - 1), stats=stats)
    answer = _run(router, request)
    assert (answer.provenance.adapter, local.seen) == ("api", [])
    assert stats.snapshot().reasons == {"too-large": 1}


def test_a_picture_that_fits_with_its_charge_is_still_asked_locally() -> None:
    """The charge is added, not a refusal: an ask the engine can really read is still local."""
    api, local = ApiLeg("api"), Leg("local")
    request = _with_file()
    picture_room = request_tokens(request) + _picture_tokens(request)
    router = _router(api, local, _view(window=8192, room=picture_room))
    answer = _run(router, request)
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")
    assert api.seen == []


def test_every_picture_is_charged_again() -> None:
    """Two pictures measured twice one, so an ask carrying two occupies two charges of the room."""
    two = replace(
        _ask(),
        attachments=(
            Attachment(name="a", mime_type="image/png", data=b"\x89PNG\r\n"),
            Attachment(name="b", mime_type="image/jpeg", data=b"\xff\xd8\xff"),
        ),
    )
    assert _picture_tokens(two) == 1460
    api, local = ApiLeg("api"), Leg("local")
    exact = request_tokens(two) + _picture_tokens(two)
    fits = _run(_router(api, local, _view(window=8192, room=exact)), two)
    assert fits.provenance.adapter == "local"
    over = _run(_router(ApiLeg("api"), Leg("local"), _view(window=8192, room=exact - 1)), two)
    assert over.provenance.adapter == "api"


def test_a_text_attachment_is_not_charged_as_a_picture() -> None:
    """A text file is charged at its own characters, not at the per-picture price.

    This test used to read "a text file is read inline and stays the floor the estimate documents,
    not a picture" and set ``room=request_tokens(request)``, which passed only because a text
    attachment was priced at nothing at all: the assertion was that the room the prompt text alone
    fills is a room the prompt text plus a file still fits. Round 89 measured that belief — an ask
    carrying 256 KiB of text priced 23 tokens and reached the engine as 262 280 characters, which it
    cut — so the room is now the whole ask. What stays true, and is what this test pins, is that the
    charge is :func:`_inline_text_tokens` and never :func:`_picture_tokens`.
    """
    api, local = ApiLeg("api"), Leg("local")
    request = _with_file("text/plain")
    assert _picture_tokens(request) == 0, "a text file is not priced at 730 a picture"
    assert _inline_text_tokens(request) > 0, "and it is not free either: it is read inline"
    exact = _ask_tokens(request)
    fits = _run(_router(api, local, _view(window=8192, room=exact)), request)
    assert (fits.provenance.adapter, fits.text) == ("local", "from local")
    over = _run(
        _router(ApiLeg("api"), Leg("local"), _view(window=8192, room=exact - 1)),
        request,
    )
    assert over.provenance.adapter == "api"


def test_an_unmeasured_room_still_never_filters_a_picture_ask() -> None:
    """No established room is still no limit, picture or not: a guess is not evidence."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(window=8192, room=None))
    answer = _run(router, _with_file())
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")


def test_an_unmeasured_room_leaves_the_window_in_charge() -> None:
    """No probe was read, so the ask is held against the window — what the router did before."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(window=8192, room=None))
    assert _run(router, _long_ask(2000)).provenance.adapter == "local"
    smaller = _router(ApiLeg("api"), Leg("local"), _view(window=1024, room=None))
    assert _run(smaller, _long_ask(4000)).provenance.adapter == "api"


def test_a_text_file_is_priced_at_what_its_own_characters_cost() -> None:
    """A text file is priced from its characters, at the rate the engine was measured to charge.

    Measured 2026-10-25 on this build's runtime (Ollama 0.32.4, ``llama3.2:3b``, the served 4096
    window, the body ``OpenAIAgent`` builds, read from ``usage.prompt_tokens``): the same ask with a
    text file of 2 000, 4 000 and 6 000 characters priced 23 tokens by ``request_tokens`` — the
    estimate does not move with the file at all — and 495, 922 and 1 348 by the engine. The rate is
    426 tokens per 2 000 characters, so the flat four characters a token the estimate already uses
    is the right price for this text and slightly generous against it.
    """
    assert request_tokens(_with_text(8_000)) == 4, "the estimate is the floor and stays one"
    assert _inline_text_tokens(_with_text(2_000)) == 500
    assert _inline_text_tokens(_with_text(8_000)) == 2_000
    assert _ask_tokens(_with_text(8_000)) == 2_004


def test_a_text_file_is_weighed_against_the_room_the_engine_really_takes() -> None:
    """R13: the ask that priced 23 tokens and arrived as 262 280 characters is the whole point.

    ``_within_text_budget`` lets one message carry 256 KiB of text, which is at least 65 536 tokens
    by this module's own price and 36 times the 2050 a 4096 window leaves. The routing outcome is
    asserted first, because that is the defect; the arithmetic that let it happen is written after
    it: the prompt text alone fits this room with room to spare, which is why the engine was handed
    a prompt it cut in the middle and answered anyway.
    """
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    request = _with_text(262_144)
    router = _router(api, local, _view(window=8192, room=2050), stats=stats)
    answer = _run(router, request)
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    assert local.seen == [], "the request was never handed over to be cut"
    assert stats.snapshot().reasons == {"too-large": 1}
    assert request_tokens(request) <= 2050 < _ask_tokens(request)
    assert _ask_tokens(request) == 65_540


def test_a_text_file_that_fits_with_its_charge_is_still_asked_locally() -> None:
    """The charge is added, not a refusal: a text file the room holds is still read locally."""
    api, local = ApiLeg("api"), Leg("local")
    request = _with_text(4_000)
    exact = _ask_tokens(request)
    fits = _run(_router(api, local, _view(window=8192, room=exact)), request)
    assert (fits.provenance.adapter, fits.text) == ("local", "from local")
    assert api.seen == []
    over = _run(
        _router(ApiLeg("api"), Leg("local"), _view(window=8192, room=exact - 1)),
        request,
    )
    assert over.provenance.adapter == "api"


def test_a_text_file_past_the_budget_is_priced_as_the_note_the_adapter_shows() -> None:
    """Past ``TEXT_BUDGET`` the adapter sends a note instead of the file, so the note is the price.

    Pricing the whole attachment would be the wrong number even though it errs the same way: the
    engine is not sent 1 MiB, it is sent a sentence saying the file was not shown. What the ask
    really costs the engine is that sentence, and the engine answers a question about a file it was
    never given — a different failure, and not this check's to fix.
    """
    at_budget = _with_text(262_144)
    past_budget = _with_text(4 * 262_144)
    assert _inline_text_tokens(past_budget) < 100
    assert _inline_text_tokens(past_budget) < _inline_text_tokens(at_budget)
    assert _ask_tokens(past_budget) < _ask_tokens(at_budget)


def test_a_picture_is_not_priced_as_inline_text() -> None:
    """The two charges are different facts, so neither may count the other's attachment."""
    assert _inline_text_tokens(_with_file()) == 0
    assert _picture_tokens(_with_text(4_000)) == 0


def test_a_text_file_shown_as_a_reference_is_not_priced() -> None:
    """A ``uri`` is rendered as that reference and never inlined, so there are no characters to pay
    for: pricing it would hand the API an ask the local engine reads in full."""
    api, local = ApiLeg("api"), Leg("local")
    request = replace(
        _ask(),
        attachments=(
            Attachment(name="notes.txt", mime_type="text/plain", uri="file:///tmp/notes.txt"),
        ),
    )
    assert _inline_text_tokens(request) == 0
    assert _ask_tokens(request) == request_tokens(request)
    exact = _ask_tokens(request)
    fits = _run(_router(api, local, _view(window=8192, room=exact)), request)
    assert (fits.provenance.adapter, fits.text) == ("local", "from local")


def test_an_unmeasured_room_still_never_filters_a_text_ask() -> None:
    """No established room is still no limit, text file or not: a guess is not evidence.

    The window has to be unknown as well for the room to be the only guard in play — an unmeasured
    room leaves the window in charge (the test of that name above), and this ask's 65 536 tokens do
    not fit an 8192 one. What this pins is that the room's absence alone refuses nothing.
    """
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(window=None, room=None))
    answer = _run(router, _with_text(262_144))
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")


def test_an_unknown_window_never_blocks_the_local_engine() -> None:
    """A runtime PPMA did not start has no window PPMA knows, and a guess is not a limit."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(window=None))
    answer = _run(router, _long_ask(20000))
    assert answer.provenance.adapter == "local"
    assert len(local.seen) == 1


def test_a_file_the_local_model_cannot_read_sends_the_ask_to_the_api() -> None:
    """The media gate alone can remove the local target, and the API reaches the ask whole.

    The ask fits an 8192-token window, so the size gate does not decide here: one attachment the
    local entry does not list as readable is the only thing that keeps the local engine out. That
    matters because the size gate answers first for an over-wide ask, which would leave this gate
    untested — measured on the older API-first test by removing the gate and watching it still pass.
    """
    local, stats = Leg("local"), SwitchStats()
    api = Leg("api")
    router = _router(api, local, _view(window=8192, media=("text",)), stats=stats)
    request = _with_file()
    answer = _run(router, request)
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    assert local.seen == [], "a text-only model is not sent the question without its file"
    assert api.seen[0].attachments == request.attachments, "the API got the file, not a summary"
    counts = stats.snapshot()
    assert (counts.first_local, counts.answered_api, counts.switched) == (1, 1, 1)
    assert counts.reasons == {"no-media": 1}


def test_the_size_estimate_counts_a_wide_character_as_a_whole_token() -> None:
    """Four ASCII characters to a token, one token per Chinese character (§20 R13)."""
    empty = replace(_ask(), instructions="", question="")
    assert request_tokens(replace(empty, question="abcd")) == 1
    assert request_tokens(replace(empty, question="abcde")) == 2
    assert request_tokens(replace(empty, question="字字字")) == 3


def test_the_size_estimate_covers_what_the_engine_reads() -> None:
    empty = replace(_ask(), instructions="", question="")
    assert request_tokens(empty) == 0
    assert request_tokens(replace(empty, context=(ContextBlock(label="A", content="abcd"),))) == 1
    assert request_tokens(replace(empty, history=(HistoryMessage(role="user", text="abcd"),))) == 1
    assert request_tokens(replace(empty, shape=OptionsShape(options=("abcd", "efgh")))) == 2
    schema = {"type": "object", "title": "x" * 400}
    shaped = replace(empty, shape=JsonShape(schema=schema))
    text = json.dumps(schema, sort_keys=True)
    assert request_tokens(shaped) == len(text)


def test_the_size_estimate_prices_a_shape_at_what_the_engine_charges_it() -> None:
    """Prose keeps its four characters a token; the shapes the engine charges more are repriced.

    Measured 2026-10-25 against the engine's own ``prompt_tokens``: prose came out at 1.12x the
    flat estimate, Chinese 1.18x and Python source 1.11x, while punctuation-heavy text needed
    1.61x, JSON 1.43x, tables and numbers 2.59x, ids 2.57x, emoji 2.26x and base64 blobs 2.97x.
    A single ratio cannot cover both ends, so a dense shape is priced about a token a character and
    prose is left where it was — the cost of the spread falls on the shapes that caused it. The
    numbers below are the rule, not the measurement: each dense sample is charged at least its own
    length, which is above every ratio measured, and the prose sample is charged exactly as before.
    """
    empty = replace(_ask(), instructions="", question="")
    prose = ("the committee met and argued about the bridge for three hours " * 20)[:1000]
    assert request_tokens(replace(empty, question=prose)) == math.ceil(len(prose) / 4)
    dense = {
        "json": json.dumps({"events": [{"id": f"evt_{n:03d}"} for n in range(40)]}),
        "ids": "".join(f"{n:08x}-{n:04x} " for n in range(80)),
        "base64": "QWxsIHdvcmsgYW5kIG5vIHBsYXkgbWFrZXMgSmFjayBhIGR1bGwgYm95" * 6,
    }
    for name, sample in dense.items():
        priced = request_tokens(replace(empty, question=sample))
        assert priced >= len(sample), f"{name} priced {priced} for {len(sample)} characters"
    emoji = "\U0001f600" * 100
    assert request_tokens(replace(empty, question=emoji)) == 300


def test_the_size_estimate_counts_the_tools_a_request_carries() -> None:
    """A tool's name, its description and the schema it hands over are text the engine reads.

    Tools travel on a mission today, but the estimate is a property of the request rather than of
    the task: leaving three strings out would undercount exactly the asks that carry the most
    text, and an under-estimate hands the local engine a prompt it cuts — which it then answers
    anyway, so nothing downstream can tell that answer from a good one (§20 R13).
    """
    empty = replace(_ask(), instructions="", question="")
    tool = ToolSpec(name="lookup", description="look something up", schema={"type": "object"})
    assert request_tokens(empty) == 0
    # Each string is priced on its own and the prices are added, so three short pieces round up
    # three times: name 2, description 5, schema 5.
    assert request_tokens(replace(empty, tools=(tool,))) == 12


def test_the_size_estimate_is_a_floor_that_leaves_attachments_out() -> None:
    """A picture is bytes rather than characters, so it is not counted and that is said out loud."""
    attached = replace(
        _ask(),
        instructions="",
        question="abcd",
        attachments=(Attachment(name="a.txt", mime_type="text/plain", data=b"x" * 40_000),),
    )
    assert request_tokens(attached) == 1


# --- one retry level per call (B06): the switch is the retry, never a second one -----------


class Flaky(Leg):
    """A leg that fails transiently a fixed number of times, counting every physical ask."""

    def __init__(self, label: str, *, failures: int) -> None:
        super().__init__(label)
        self.failures = failures
        self.attempts = 0
        self.requests: list[AskRequest] = []

    async def ask(self, request: AskRequest) -> AskAnswer:
        self.attempts += 1
        self.requests.append(request)
        if self.attempts <= self.failures:
            raise TransientInferenceError(f"{self.label} is having a moment")
        return await super().ask(request)


async def _no_sleep(seconds: float) -> None:
    """Backoff without the wait: the retry level is what is under test, not the delay."""


def test_a_leg_that_re_sends_is_one_reply_and_no_extra_switch() -> None:
    # B06: the retry level belongs to the engine call (ADR-0028 §6). A leg that re-sends twice
    # before answering is still one reply, one counted ask and no switch — and the second physical
    # ask is the *same frozen request*, so a counter that saw two sends is not counting two asks.
    inner = Flaky("local", failures=1)
    local = CallPolicyAgent(inner, clock=lambda: NOW, sleep=_no_sleep)
    api = Leg("api")
    stats = SwitchStats()
    router = _router(api, local, _view(), stats=stats)
    answer = _run(router)
    assert answer.provenance.adapter == "local"
    assert (inner.attempts, api.seen) == (2, []), "two physical asks, and the API untouched"
    first, second = inner.requests
    # The re-send asks the same question: only the time left in the slice may narrow, which is what
    # keeps a retry from becoming a different (smaller) ask than the one the router froze.
    assert (second.task, second.question, second.instructions, second.shape) == (
        first.task,
        first.question,
        first.instructions,
        first.shape,
    )
    counts = stats.snapshot()
    assert (counts.asks, counts.answered_local, counts.switched) == (1, 1, 0)
    assert counts.reasons == {}, "a re-send that worked is not a switch reason"


def test_a_permanent_failure_is_neither_re_sent_nor_switched() -> None:
    # B06/R09: a permanent error is an answer, not a blip — so it is not re-sent, and it is not a
    # reason to try the other engine either: a request one engine refused on its merits would be
    # refused by the other for the same reason, and the switch would hide a real defect.
    inner = Flaky("api", failures=0)
    inner.error = PermanentInferenceError("the model is retired")
    api = CallPolicyAgent(inner, clock=lambda: NOW, sleep=_no_sleep)
    local = Leg("local")
    router = _router(api, local, _view(enabled=False), stats=SwitchStats())
    with pytest.raises(PermanentInferenceError):
        _run(router)
    assert inner.attempts == 1, "a permanent failure is never re-sent"
    assert local.seen == [], "and it never becomes the other engine's question"


def test_the_local_identity_records_a_digest_only_when_this_build_chose_the_bytes() -> None:
    # E04: a tag can be re-pointed under the owner, so the digest is recorded only where a managed
    # install resolved one. An attached runtime's tag is all this build knows, and inventing a
    # hash for it would be a version claim it cannot back - which is also why an unnamed model
    # reads as unstated rather than being filled in from whatever is bound now.
    view = _view()
    assert _local_identity(view) == EngineIdentity(provider="ollama", model="qwen3:4b")

    chosen = CatalogSelection(catalog_id="llama3.2", variant="3b-q4", digest="c" * 64)
    managed = view.model_copy(
        update={"local": view.local.model_copy(update={"catalog_selection": chosen})}
    )
    assert _local_identity(managed).key == f"ollama/qwen3:4b@{'c' * 12}"

    unnamed = view.model_copy(update={"local": view.local.model_copy(update={"model": None})})
    assert _local_identity(unnamed).key == "ollama/unstated"


# --- a leg too slow for the local wait is not started (B12) -------------------------------

LOCAL_WAIT = local_wait(_ask(), _view().settings)
"""The local wait the default view gives an ordinary interactive ask (§8.3.3): the owner's 120 s."""


def _slow_spans(seconds: float = LOCAL_WAIT + 1, *, view: RoutingView | None = None) -> LocalSpans:
    """A window that has already seen enough slow local answers to speak about the leg.

    Attributed to the engine ``_view`` binds by default, because a span is a measurement of one
    engine: the router empties a window that belongs to another one (§20 E04). The runtime build is
    part of that attribution, so it is taken from the same view rather than left unnamed.
    """
    source = view if view is not None else _view()
    spans = LocalSpans(identity=_local_identity(source), build=source.local.runtime_version)
    for _ in range(MIN_SPANS):
        spans.record(seconds)
    return spans


def test_a_local_leg_too_slow_for_the_local_wait_lets_the_api_start() -> None:
    """§20 B12 at the local-first end: the owner does not wait out a bound that cannot be met.

    The local wait exists so a hung engine costs one attempt, not the whole reply. A leg whose own
    answers outrun that wait cannot use even that, so starting with it would spend the local wait
    to learn what the previous sends already showed. The preference is still recorded as local, and
    the reason says what moved the answer, so the count reads "the preference could not be honoured"
    rather than "the dial changed".
    """
    api, local, stats = Leg("api"), Leg("local"), SwitchStats()
    router = _router(
        api,
        local,
        _view(),
        stats=stats,
        spans=_slow_spans(),
    )
    answer = _run(router)
    assert answer.text == "from api"
    assert local.seen == []
    counts = stats.snapshot()
    assert (counts.first_local, counts.answered_api, counts.switched) == (1, 1, 1)
    assert counts.reasons == {"too-slow": 1}
    assert counts.last_reason == "too-slow"


def test_a_leg_that_fits_the_local_wait_is_still_started() -> None:
    """The filter is a bound, not a preference for the API: 14.9 s still fits a 15 s attempt."""
    api, local = Leg("api"), Leg("local")
    router = _router(api, local, _view(seconds=20.0), spans=_slow_spans(14.9))
    assert _run(router).text == "from local"
    assert local.seen != []


def test_the_filter_claims_nothing_before_it_has_enough_observations() -> None:
    """A fresh install, or one bad answer, must not take the local model away from its owner."""
    api, local = Leg("api"), Leg("local")
    spans = LocalSpans()
    for _ in range(MIN_SPANS - 1):
        spans.record(40.0)
    router = _router(api, local, _view(), spans=spans)
    assert _run(router).text == "from local"


def test_with_no_api_peer_a_slow_local_leg_is_still_asked() -> None:
    """Filtering the only candidate would answer nothing at all, so it is not filtered."""
    local = Leg("local")
    router = _router(
        Leg("api"),
        local,
        _view(api_ready=False),
        spans=_slow_spans(),
        peer=lambda: None,
    )
    assert _run(router).text == "from local"
    assert local.seen != []


def test_a_slow_verdict_expires_so_a_recovered_leg_is_tried_again() -> None:
    """#2116: exclusion cannot be for the life of the process.

    While the filter keeps the local leg out no local send happens, so no new sample arrives to
    push the old ones out of the window: an engine that got fast again stayed excluded forever, and
    the only recovery was a restart. Once the samples are older than the window's age they stop
    counting, the fresh count falls below the floor, and the switch's order stands again.
    """
    clock = Clock()
    view = _view()
    spans = LocalSpans(
        identity=_local_identity(view), build=view.local.runtime_version, clock=clock
    )
    for _ in range(MIN_SPANS):
        spans.record(LOCAL_WAIT + 1)
    router = _router(Leg("api"), Leg("local"), view, clock=clock, spans=spans)
    clock.now += timedelta(seconds=SPAN_MAX_AGE_SECONDS + 1)
    answer = _run(router)
    assert answer.text == "from local", "no fresh sample condemns it, so it is a candidate again"


def test_the_deadline_filter_reads_sends_and_not_the_machine() -> None:
    """§20 B12's pressure reading narrows the offer and cannot reach this forecast (latency.py).

    Two rules share one symptom - "the local model was not used" - and they must not be confused.
    ``catalog.withheld`` withholds a candidate while ``HardwareSnapshot.memory_pressure`` reads
    tight: a statement about what may be installed on this machine now. This filter drops a leg
    whose own measured sends outrun one slice: a statement about one engine's answers, taken from
    sends that actually happened. Neither half of the wish is expressible here, because the router
    is handed no pressure reading at all - a tight machine cannot take a leg away before it has been
    sent anything, and a comfortable one cannot talk it back into a leg that measured slow. This
    test is the tripwire for that separation: the day a pressure field appears on the view, the
    docstring that says the forecast does not use one becomes wrong, and this fails first.
    """
    assert "memory_pressure" not in RoutingView.model_fields
    assert "memory_pressure" not in LocalEngineView.model_fields


def test_a_local_send_is_timed_even_when_it_fails() -> None:
    """The span that matters most is the one that hit the slice, so a failure is a measurement."""
    spans = LocalSpans()
    # 16 s: past one 15 s slice, but not so far past that the API has no slice left to answer in.
    clock = Clock()
    router = _router(
        Leg("api"),
        Spends("local", clock=clock, seconds=16.0, error=TransientInferenceError("slow")),
        _view(),
        clock=clock,
        spans=spans,
        sends=LocalSends(),
    )
    answer = _run(router)
    assert answer.text == "from api"
    # One span per send (#2125): the failed attempt and the retry are each 16 s, not one 32 s
    # "engine" that never existed.
    assert len(spans) == 2
    first, second = spans.values()
    assert first == pytest.approx(16.0)
    assert second == pytest.approx(16.0)
    assert spans.over_slice(LOCAL_WAIT) is False  # two samples are below the floor


# --- a window belongs to one engine (E04) ---------------------------------------------------
#
# A span is a measurement of one model on one build, so it must not decide for the model that
# replaces it. The window carried no identity at all until this round: a p95 measured on
# qwen3:8b went on filtering qwen3:0.6b after the owner swapped them, and the local leg was
# never even asked, so nothing could correct it.


class _Switchable:
    """A router state a test can change between asks, the way the owner's settings change."""

    def __init__(self, view: RoutingView) -> None:
        self.view = view


def _router_over(
    api: Agent, local: Agent, state: _Switchable, *, spans: LocalSpans
) -> LocalRouterAgent:
    """A router whose view the test can replace, which ``_router`` cannot express."""
    return LocalRouterAgent(
        api,
        lambda: local,
        state=lambda: state.view,
        clock=Clock(),
        spans=spans,
        sleep=_no_backoff,
    )


def _for_model(view: RoutingView, model: str) -> RoutingView:
    """The same view bound to another model, which is what a swap in the app produces."""
    return view.model_copy(update={"local": view.local.model_copy(update={"model": model})})


def test_a_swapped_in_model_is_not_judged_by_the_one_it_replaced() -> None:
    """E04: the old model's p95 lapses with the model; the new engine starts unmeasured.

    The owner swaps a slow model for a fast one and the fast one has to be tried. Without the
    identity the router keeps the old window, drops the local leg before any send, and the count
    reads "too-slow" about an engine this build has never measured - the one direction B12 says is
    wrong, since a filter that reads "unknown" as "too slow" takes the local model from exactly the
    owner who just chose it.
    """
    slow, fast = _view(), _for_model(_view(), "qwen3:0.6b")
    api, local = Leg("api"), Leg("local")
    spans = _slow_spans()
    state = _Switchable(slow)
    router = _router_over(api, local, state, spans=spans)

    assert _run(router).text == "from api", "the slow engine is filtered"
    assert local.seen == []

    state.view = fast
    assert _run(router).text == "from local", "the model that replaced it is measured on its own"
    assert spans.values() == (0.0,), "the old engine's samples are gone; only this send is timed"
    assert spans.identity is not None
    assert spans.identity.model == "qwen3:0.6b"


def test_a_runtime_upgrade_starts_the_window_on_the_new_build() -> None:
    """E04 counts the runtime beside the model: the old build's window does not decide for it."""
    before, after = _view(runtime="0.32.4"), _view(runtime="0.34.0")
    api, local = Leg("api"), Leg("local")
    spans = _slow_spans(view=before)
    state = _Switchable(before)
    router = _router_over(api, local, state, spans=spans)

    assert _run(router).text == "from api", "the slow build is filtered"
    assert local.seen == []

    state.view = after
    assert _run(router).text == "from local", "the upgraded runtime is measured on its own"
    assert spans.build == "0.34.0"


def test_the_window_is_not_emptied_while_the_engine_is_the_same() -> None:
    """The filter keeps working across asks: same engine, same window, still filtered."""
    view = _view()
    api, local = Leg("api"), Leg("local")
    spans = _slow_spans()
    router = _router_over(api, local, _Switchable(view), spans=spans)
    for _ in range(3):
        assert _run(router).text == "from api"
    assert len(spans) == MIN_SPANS, "the same engine's window is kept"
    assert spans.over_slice(LOCAL_WAIT) is True


def test_a_tripped_window_is_not_aged_by_the_asks_it_filters() -> None:
    """The limit the docstring states: while the filter holds, no send arrives to age the window.

    A leg that recovers is therefore only seen to recover when something asks it - another engine
    identity, a restart, or a caller that reads the window - and this test pins that shape instead
    of claiming a clock this build does not keep.
    """
    api, local = Leg("api"), Leg("local")
    spans = _slow_spans()
    router = _router_over(api, local, _Switchable(_view()), spans=spans)
    before = spans.values()
    for _ in range(5):
        assert _run(router).text == "from api"
    assert local.seen == [], "a filtered leg is never sent, so it is never timed"
    assert spans.values() == before, "and the window it was filtered on does not move"


# --- media the local model does not read goes to the API (R13) ------------------------------
#
# §20 R13's fourth state: an ask carrying an image or a PDF for a model whose reviewed entry does
# not cover every class it carries. Sending it would drop the attachment at the engine and answer
# the text anyway, which is the same "answered a smaller question" failure the window check
# already refuses - so the file travels whole to the middle tier instead. Unknown classes are not a
# refusal: a vision model the owner attached themselves declares nothing here, and it keeps being
# asked with pictures.


def _with_file(mime: str = "image/png") -> AskRequest:
    """An ask carrying one file, which is what gives the request a media class of its own."""
    return replace(
        _ask(),
        attachments=(Attachment(name="page", mime_type=mime, data=b"\x89PNG\r\n"),),
    )


def _with_text(characters: int) -> AskRequest:
    """An ask carrying one text file of ``characters`` characters, written as prose.

    Prose so the price is the flat four characters a token :func:`_text_tokens` charges it, which
    is the rate the measurement below was taken at; a blob with no spaces would price differently.
    """
    line = "the quick brown fox jumps over the lazy dog "
    text = (line * (characters // len(line) + 1))[:characters]
    return replace(
        _ask(),
        attachments=(Attachment(name="notes.txt", mime_type="text/plain", data=text.encode()),),
    )


def test_a_picture_is_not_handed_to_a_text_only_model() -> None:
    """R13: the file goes whole to the API; the local engine is never asked without it."""
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    router = _router(api, local, _view(media=("text",)), stats=stats)
    answer = _run(router, _with_file())
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    assert local.seen == [], "a text-only model is not sent the question without its file"
    assert [(item.name, item.mime_type) for item in api.seen[0].attachments] == [
        ("page", "image/png")
    ]
    counts = stats.snapshot()
    # As with the window: the preference is untouched and the first target is still the local one,
    # it just cannot read this ask. The reason is its own, so a reader is not told "too large".
    assert (counts.first_local, counts.answered_api, counts.switched) == (1, 1, 1)
    assert counts.reasons == {"no-media": 1}
    assert counts.last_reason == "no-media"


def test_a_pdf_is_not_handed_to_a_text_only_model_either() -> None:
    """The class is the point, not one file type: a PDF is the same refusal (R13)."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(media=("text",)))
    answer = _run(router, _with_file("application/pdf"))
    assert (answer.provenance.adapter, local.seen) == ("api", [])


def test_a_picture_beside_a_pdf_needs_a_model_that_reads_both() -> None:
    """A mixed ask is judged by every class it carries, not by its hardest one (R13)."""
    attachments = (
        Attachment(name="page", mime_type="image/png", data=b"\x89PNG\r\n"),
        Attachment(name="doc", mime_type="application/pdf", data=b"%PDF-1.4"),
    )
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(media=("text", "image")))
    answer = _run(router, replace(_ask(), attachments=attachments))
    assert (answer.provenance.adapter, local.seen) == ("api", [])
    assert len(api.seen[0].attachments) == 2

    both, other = ApiLeg("api"), Leg("local")
    router = _router(both, other, _view(media=("text", "image", "pdf")))
    answer = _run(router, replace(_ask(), attachments=attachments))
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")
    assert both.seen == []


def test_a_model_that_reads_pictures_is_still_asked_locally() -> None:
    """A declared class the request carries is not a refusal: the local model answers at 0."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(media=("text", "image")))
    answer = _run(router, _with_file())
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")
    assert api.seen == []


def test_unknown_media_classes_never_block_the_local_model() -> None:
    """Unknown is not the same as "reads nothing", so no declared set means no filter (§20 R13)."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(media=None))
    answer = _run(router, _with_file())
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")


def test_a_background_ask_is_not_refused_for_a_class_nobody_declared() -> None:
    """A gate ask carrying a picture is still work: unknown is not a refusal for it either.

    The stricter reading refused this one on the strength of a declaration nobody made, so a
    local-only install answered it with budget exhaustion instead of the model it installed.
    """
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(media=None, room=32768))
    answer = _run(router, replace(_with_file(), task="ingest.gate"))
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")
    assert len(local.seen[0].attachments) == 1, "the file is what the gate ask carries"


def test_a_background_ask_is_refused_a_class_the_model_declares_not_reading() -> None:
    """A declared set still filters: the widening is about unknown, not about every background."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(media=("text",), room=32768))
    answer = _run(router, replace(_with_file(), task="ingest.gate"))
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    assert local.seen == []


def test_a_text_file_is_not_a_media_refusal() -> None:
    """A text attachment is what every model reads, so it is not filtered out by the class."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(media=("text",)))
    answer = _run(router, _with_file("text/plain"))
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")


def test_a_text_file_past_the_budget_is_not_answered_as_a_note() -> None:
    """R13: the priced ask fits, so only this filter stops the note from being answered.

    ``room=8192`` is the point of the test: ``_ask_tokens`` for the 1 MiB attachment is 45 tokens,
    well inside it, so the window check cannot be what routes this ask. The file is carried whole
    to the middle tier — nothing is trimmed to fit — and the local engine is not asked at all.
    """
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    router = _router(api, local, _view(room=8192), stats=stats)
    request = _with_text(4 * 262_144)
    answer = _run(router, request)
    assert _ask_tokens(request) < 8192, "the note is cheap, which is why the window lets it through"
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    assert local.seen == [], "the local engine is not asked about a note"
    assert api.seen[0].attachments[0].data == request.attachments[0].data
    counts = stats.snapshot()
    # As with the window and the media class: the preference is untouched and the first target is
    # still the local one, it just cannot be shown this ask. The reason is its own.
    assert (counts.first_local, counts.answered_api, counts.switched) == (1, 1, 1)
    assert counts.reasons == {"text-dropped": 1}
    assert counts.last_reason == "text-dropped"
    assert counts.not_asked == 1, "the local leg was never sent the ask, and the count says so"


def test_a_filter_is_counted_even_when_the_api_then_fails() -> None:
    """The reason list cannot answer it: the API's failure is what gets recorded, not the filter."""
    api = Leg("api", error=TransientInferenceError("api is down"))
    local, stats = Leg("local"), SwitchStats()
    router = _router(api, local, _view(room=8192), stats=stats)
    with pytest.raises(TransientInferenceError, match="api is down"):
        _run(router, _with_text(4 * 262_144))
    assert local.seen == [], "the filter fires before anything is sent to the local engine"
    counts = stats.snapshot()
    assert (counts.failed, counts.switched, counts.not_asked) == (1, 0, 1)
    assert counts.reasons == {"error": 1}, "only the API's failure is left in the reason list"
    assert counts.last_reason == "error"


def test_a_filter_is_counted_when_the_api_refuses_the_ask_outright() -> None:
    """#2072: a permanent refusal stops the route where the loop's own exit is never reached.

    The count describes the same set of asks either way: the local model was dropped by the step-2
    filter, so it was never handed this ask, and the API's refusal does not change that.
    """
    api = Leg("api", error=PermanentInferenceError("the request is not acceptable"))
    local, stats = Leg("local"), SwitchStats()
    router = _router(api, local, _view(room=8192), stats=stats)
    with pytest.raises(PermanentInferenceError, match="not acceptable"):
        _run(router, _with_text(4 * 262_144))
    assert local.seen == [], "the filter fires before anything is sent to the local engine"
    counts = stats.snapshot()
    assert counts.not_asked == 1, "the local leg was never sent the ask, and the count says so"


def test_a_local_failure_is_not_counted_as_an_ask_it_was_not_given() -> None:
    """The ordinary switch: the local engine was asked and did not answer, so nothing is a skip."""
    api = ApiLeg("api")
    local, stats = Leg("local", error=TransientInferenceError("local is down")), SwitchStats()
    router = _router(api, local, _view(), stats=stats)
    answer = _run(router)
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    counts = stats.snapshot()
    assert (counts.switched, counts.not_asked) == (1, 0)


def test_a_text_file_within_the_budget_still_reaches_the_local_engine() -> None:
    """The filter is the budget, not the file: 4 KiB is shown whole, so local still answers."""
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    router = _router(api, local, _view(room=8192), stats=stats)
    answer = _run(router, _with_text(4 * 1024))
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")
    assert api.seen == []
    assert stats.snapshot().reasons == {}


def test_the_budget_is_what_one_message_shows_in_total() -> None:
    """Two files that each fit still drop: ``TEXT_BUDGET`` is one message, not one attachment.

    Each 200 KiB file is inside the window (51 200 tokens against a room of 60 000) and inside the
    budget on its own; together they are past it, so the second is the note and the ask is the
    first file plus a sentence. The single-file run beside it shows the drop is the total and not
    the size of either file.
    """
    line = "the quick brown fox jumps over the lazy dog "
    text = (line * (200 * 1024 // len(line) + 1))[: 200 * 1024]
    one = Attachment(name="a.txt", mime_type="text/plain", data=text.encode())
    pair = (one, replace(one, name="b.txt"))
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(room=60_000))
    alone = _run(router, replace(_ask(), attachments=(one,)))
    assert (alone.provenance.adapter, api.seen) == ("local", [])
    answer = _run(router, replace(_ask(), attachments=pair))
    assert (answer.provenance.adapter, len(local.seen)) == ("api", 1)


def test_a_text_file_past_the_budget_is_still_asked_with_no_api_peer() -> None:
    """With nowhere to hand the ask the local target stays: refusing to answer is worse (R13).

    Every step-2 filter keeps this rule, and it is what makes the drop a routing decision rather
    than a refusal: the engine may answer the note badly, but the owner gets an answer.
    """
    api, local = Leg("api"), Leg("local")
    router = _router(api, local, _view(room=8192), peer=lambda: None)
    answer = _run(router, _with_text(4 * 262_144))
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")
    assert api.seen == []


def test_a_failure_after_the_drop_does_not_put_the_local_engine_back() -> None:
    """Removing local is the window's own decision: the other target gets its one try (§20 R07).

    The rejected question is not revived, so a dropped ask whose API answers with an outage fails
    with that outage rather than being handed to the engine that would be reading a note.
    """
    api, local = Leg("api", error=TransientInferenceError("down")), Leg("local")
    router = _router(api, local, _view(room=8192))
    with pytest.raises(TransientInferenceError):
        _run(router, _with_text(4 * 262_144))
    assert local.seen == []


# ---------------------------------------------------------------------------
# Token estimate runtime correction (#2121)
# ---------------------------------------------------------------------------


def test_estimate_ratio_table_of_multipliers() -> None:
    """Table of (estimates, actuals, expected_multiplier) for floor, ceiling, and median (#2121)."""
    # 1. Fewer than MIN_ESTIMATE_SAMPLES observations yields exactly 1.0
    ratio = EstimateRatio()
    for _ in range(MIN_ESTIMATE_SAMPLES - 1):
        ratio.record(estimate=1000, actual=1600)
    assert ratio.ratio() == 1.0, "fewer than MIN_ESTIMATE_SAMPLES observations makes no adjustment"

    # 2. Reaching MIN_ESTIMATE_SAMPLES with 1.6x yields 1.6
    ratio.record(estimate=1000, actual=1600)
    assert len(ratio) == MIN_ESTIMATE_SAMPLES
    assert math.isclose(ratio.ratio(), 1.6)

    # 3. Observed ratio below 1.0 leaves the multiplier at 1.0 (never lower than 1.0)
    below_ratio = EstimateRatio()
    for _ in range(MIN_ESTIMATE_SAMPLES):
        below_ratio.record(estimate=1000, actual=700)
    assert below_ratio.ratio() == 1.0, "an observed ratio below 1.0 leaves the estimate unchanged"

    # 4. Observed ratio above ESTIMATE_CEILING (3.0) is clamped to the ceiling
    above_ratio = EstimateRatio()
    for _ in range(MIN_ESTIMATE_SAMPLES):
        above_ratio.record(estimate=1000, actual=4500)
    assert math.isclose(above_ratio.ratio(), ESTIMATE_CEILING)

    # 5. Median calculation over varying ratios
    # Ratios: [1.1, 1.3, 1.7, 2.1, 2.5] -> median is 1.7
    med_ratio = EstimateRatio()
    for actual in (1100, 1300, 1700, 2100, 2500):
        med_ratio.record(estimate=1000, actual=actual)
    assert math.isclose(med_ratio.ratio(), 1.7)

    # 6. Sliding window bounds at ESTIMATE_WINDOW (32)
    window_ratio = EstimateRatio(window=ESTIMATE_WINDOW)
    for _ in range(ESTIMATE_WINDOW):
        window_ratio.record(estimate=1000, actual=1500)
    assert math.isclose(window_ratio.ratio(), 1.5)
    # Adding 32 new samples at 2.2x displaces the old ones
    for _ in range(ESTIMATE_WINDOW):
        window_ratio.record(estimate=1000, actual=2200)
    assert len(window_ratio) == ESTIMATE_WINDOW
    assert math.isclose(window_ratio.ratio(), 2.2)


def test_estimate_ratio_drops_non_positive_and_garbage() -> None:
    """Non-positive actuals (e.g. 0) and non-positive estimates are dropped (#2121)."""
    ratio = EstimateRatio()
    # None actual
    ratio.record(estimate=1000, actual=None)
    assert len(ratio) == 0

    # 0 actual (e.g. cached answer reporting 0 prompt eval count)
    ratio.record(estimate=1000, actual=0)
    assert len(ratio) == 0

    # Negative actual
    ratio.record(estimate=1000, actual=-50)
    assert len(ratio) == 0

    # Non-positive estimate
    ratio.record(estimate=0, actual=1000)
    ratio.record(estimate=-10, actual=1000)
    assert len(ratio) == 0


def test_estimate_ratio_retarget_on_identity_or_build_change() -> None:
    """§20 E04: measurements about one engine/build are not inherited by another (#2121)."""
    id1 = EngineIdentity(provider="ollama", model="llama3.2:3b", digest="sha256:111")
    id2 = EngineIdentity(provider="ollama", model="qwen3:4b", digest="sha256:222")

    ratio = EstimateRatio(identity=id1, build="0.32.4")
    for _ in range(5):
        ratio.record(estimate=1000, actual=1600)
    assert math.isclose(ratio.ratio(), 1.6)

    # Retarget with identical identity and build does not empty the window
    assert not ratio.retarget(id1, "0.32.4")
    assert math.isclose(ratio.ratio(), 1.6)

    # Retarget with a different model empties the window and resets ratio to 1.0
    assert ratio.retarget(id2, "0.32.4")
    assert len(ratio) == 0
    assert ratio.ratio() == 1.0
    assert ratio.identity == id2

    # Record on new engine
    for _ in range(5):
        ratio.record(estimate=1000, actual=1800)
    assert math.isclose(ratio.ratio(), 1.8)

    # Retarget with a different runtime build empties the window too
    assert ratio.retarget(id2, "0.33.0")
    assert len(ratio) == 0
    assert ratio.ratio() == 1.0
    assert ratio.build == "0.33.0"


def test_over_window_with_estimate_multiplier() -> None:
    """_over_window applies ratio() to the static estimate before comparing with room (#2121)."""
    api, local = ApiLeg("api"), Leg("local")
    view = _view(room=8000)
    router = _router(api, local, view)

    # Long ask with 7500 static tokens
    request = _long_ask(7500)
    static_tokens = request_tokens(request)
    assert static_tokens >= 7500

    # With no ratio observations (ratio=1.0), 7500 fits an 8000 room
    assert not router._over_window(request, view)

    # Record 5 observations of 1.6x multiplier
    for _ in range(5):
        router.ratio.record(estimate=1000, actual=1600)
    assert math.isclose(router.ratio.ratio(), 1.6)

    # Now ceil(7500 * 1.6) = 12000 > 8000 -> router._over_window is True!
    assert router._over_window(request, view)


def test_an_ask_admitted_statically_is_filtered_as_too_large_after_engine_reports_larger() -> None:
    """An ask admitted by static estimate is filtered once the engine reports actuals (#2121)."""
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    view = _view(room=2000)
    router = _router(api, local, view, stats=stats)

    # Request with static estimate ~1500 tokens
    request = _long_ask(1500)
    est = _ask_tokens(request)
    assert est >= 1500

    # The engine charges 1.6x (2400 tokens), which exceeds the 2000 token room
    local.usage = Usage(input_tokens=int(est * 1.6), output_tokens=50)

    # First 4 asks: multiplier is still 1.0 (< MIN_ESTIMATE_SAMPLES), so local answers
    for _ in range(4):
        ans = _run(router, request)
        assert ans.provenance.adapter == "local"

    # 5th ask: local answers and records the 5th sample, so ratio reaches 1.6
    ans = _run(router, request)
    assert ans.provenance.adapter == "local"
    assert math.isclose(router.ratio.ratio(), 1.6, abs_tol=1e-2)

    # 6th identical ask: ceil(est * 1.6) > 2000 (room) -> filtered as too-large, API answers whole!
    ans = _run(router, request)
    assert (ans.provenance.adapter, ans.text) == ("api", "from api")
    assert stats.snapshot().last_reason == "too-large"

    # Verify that a runtime upgrade or model swap resets the ratio and allows local to try again
    upgraded_view = _view(room=2000, runtime="0.33.0")
    router_state = [upgraded_view]
    router._state = lambda: router_state[0]

    # Next ask on the new build: ratio is reset to 1.0, so the 1500 token prompt fits again!
    ans_new = _run(router, request)
    assert (ans_new.provenance.adapter, ans_new.text) == ("local", "from local")


def test_estimate_ratio_constructor_validation() -> None:
    """EstimateRatio validates window, min_samples, ceiling, and min_estimate (F3)."""
    with pytest.raises(ValueError, match="at least one observation"):
        EstimateRatio(window=0)
    with pytest.raises(ValueError, match="min_samples"):
        EstimateRatio(min_samples=0)
    with pytest.raises(ValueError, match="min_samples"):
        EstimateRatio(window=10, min_samples=11)
    with pytest.raises(ValueError, match="ceiling"):
        EstimateRatio(ceiling=0.9)
    with pytest.raises(ValueError, match="min_estimate"):
        EstimateRatio(min_estimate=0)


def test_estimate_ratio_drops_trivial_small_estimates() -> None:
    """Trivial estimates (< min_estimate) dropped so template overhead is not amplified (F1)."""
    ratio = EstimateRatio(min_estimate=64)
    # A tiny ask (e.g. 10 prompt tokens with 40 template tokens = actual 50) is dropped
    ratio.record(estimate=10, actual=50)
    assert len(ratio) == 0

    # Adequate ask is recorded
    ratio.record(estimate=100, actual=150)
    assert len(ratio) == 1


def test_estimate_ratio_ignores_in_flight_send_after_retarget() -> None:
    """An in-flight answer completing after retarget is ignored and does not pollute window (F2)."""
    id1 = EngineIdentity(provider="ollama", model="llama3.2:3b")
    id2 = EngineIdentity(provider="ollama", model="qwen3:4b")

    ratio = EstimateRatio(identity=id1, build="1.0.0")
    ratio.record(estimate=500, actual=800, identity=id1, build="1.0.0")
    assert len(ratio) == 1

    # Retarget to new engine clears the window
    assert ratio.retarget(id2, "1.0.0")
    assert len(ratio) == 0

    # In-flight send from old engine completes now
    ratio.record(estimate=500, actual=800, identity=id1, build="1.0.0")
    assert len(ratio) == 0, "late-arriving sample from old engine was safely ignored"

    # Send from new engine is accepted
    ratio.record(estimate=500, actual=800, identity=id2, build="1.0.0")
    assert len(ratio) == 1


def test_estimate_ratio_logs_once_per_identity_when_ratio_exceeds_one(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Router logs INFO 'charges X.XXx the token estimate' once when ratio > 1.0 (F4)."""
    import logging

    api, local = ApiLeg("api"), Leg("local")
    view = _view(room=8000)
    router = _router(api, local, view)

    request = _long_ask(500)
    local.usage = Usage(input_tokens=800, output_tokens=20)

    with caplog.at_level(logging.INFO):
        # 5 asks to reach MIN_ESTIMATE_SAMPLES
        for _ in range(5):
            _run(router, request)

        matches = [r for r in caplog.records if "the token estimate" in r.message]
        assert len(matches) == 1, "logged exactly once when multiplier adjusted above 1.0"
        assert "charges " in matches[0].message

        # Subsequent ask does not log again
        _run(router, request)
        matches2 = [r for r in caplog.records if "the token estimate" in r.message]
        assert len(matches2) == 1
