"""#773 D2: one interactive ask, two targets, at most one switch, one reply bound.

The §20 cases this file carries by name: R01 (the feature off is the legacy path at every dial and
measures nothing), R02/R04 (each end of the dial is a preference, not a guard: the first target is
the preferred one and the other is still reachable), R03/R05 (whichever end is first, one failure
still buys the other target), R06 (the local-first set never grows as the dial rises), R13 (with no
profile the middle of the dial asks the API first, and the local-first end is still reachable),
R07/R08 (a second failure ends the ask rather than looping back to the first target), R09/R10 (a bad
request, a bad attachment, an exhausted budget or a refused credential is the request's or the
account's problem, never an outage to cover with the other target), B12 (a local leg whose own
measured answers outrun one attempt's slice is not started, so the owner does not wait out a bound
that cannot be met), E10 (an unready API does not
gate a ready local engine), A04 (the view a reply started with is the one it finishes with, so a
mid-ask change reaches the next question), B02/B03 (one expiry covers both legs, so a backup gets
only what is left of it), B04 (a spent slice may switch; a spent bound may not send again), B05 (a
money refusal buys no second attempt, not even the one that looks free), S11 (a switch re-sends the
frozen prompt: nothing is rebuilt, re-reduced or re-trimmed for the second leg), S08 (a provider
saved mid-ask never answers the ask that froze the one before it), R12 (off restores
the old answer for every task spelling), R17 (no fallback exists and the router says so instead of
inventing one), S01 (no send for a label the target may not see), Q12 (the dial chooses the order,
never the words: the same ask reaches either engine unchanged), plus the H cases the shadow offers
are counted under.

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
from ppma.hyper_agent.adapters.agents.contract import contract_key
from ppma.hyper_agent.adapters.agents.latency import MIN_SPANS, LocalSpans
from ppma.hyper_agent.adapters.agents.local_router import (
    FINALIZE_RESERVE_SECONDS,
    FIRST_SLICE_SECONDS,
    SHADOW_SKIP_NO_MEDIA,
    SHADOW_SKIP_TEXT_DROPPED,
    SHADOW_SKIP_TOO_LARGE,
    LocalRouterAgent,
    LocalSends,
    _ask_tokens,
    _inline_text_tokens,
    _local_identity,
    _picture_tokens,
    attempt_seconds,
    request_tokens,
)
from ppma.hyper_agent.adapters.agents.runtime import RuntimeAgent
from ppma.hyper_agent.adapters.agents.shadow_pairs import BUSY, STORED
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
    ShadowSettings,
)
from ppma.hyper_agent.ports.shadow_pair import EngineIdentity, ShadowPair, ShadowRecord, ShadowSink
from ppma.hyper_agent.ports.trust import EngineTrust, TrustLevel
from ppma.hyper_agent.ports.types import ModelProvenance, Usage

NOW = datetime(2026, 10, 23, 12, 0, tzinfo=UTC)


class Leg:
    """A leg that records every ask and answers, fails transiently or raises a fixed error."""

    def __init__(
        self,
        label: str,
        *,
        error: BaseException | None = None,
        seen: list[AskRequest] | None = None,
    ) -> None:
        self.label = label
        self.error = error
        self.seen: list[AskRequest] = [] if seen is None else seen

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
    strictness: int = 99,
    switches: int = 1,
    seconds: float = 120.0,
    local: bool = True,
    shadow: bool = False,
    shadow_rate: float = 1.0,
    api_ready: bool = True,
    window: int | None = None,
    room: int | None = None,
    media: tuple[str, ...] | None = None,
    runtime: str | None = None,
) -> RoutingView:
    return RoutingView(
        settings=RoutingSettings(
            enabled=enabled,
            strictness=strictness,
            max_target_switches=switches,
            interactive_deadline_seconds=seconds,
            shadow=ShadowSettings(
                enabled=shadow, warmup_sample_rate=shadow_rate, steady_sample_rate=shadow_rate
            ),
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


def _router(
    api: Agent,
    local: Agent | None,
    view: RoutingView,
    *,
    clock: Clock | None = None,
    stats: SwitchStats | None = None,
    sends: LocalSends | None = None,
    shadow: ShadowSink | None = None,
    cohort_seed: str = "test-cohort",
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
        shadow=shadow,
        api_peer=peer,
        spans=spans,
        cohort_seed=cohort_seed,
    )


# --- off, or nothing to try: exactly the old path -----------------------------------------


def test_routing_off_asks_the_api_and_changes_nothing() -> None:
    api, local = Leg("api"), Leg("local")
    router = _router(api, local, _view(enabled=False, strictness=0))
    deadline = NOW + timedelta(seconds=9)
    answer = _run(router, _ask(deadline=deadline))
    assert answer.provenance.adapter == "api"
    assert len(api.seen) == 1
    assert not local.seen
    assert api.seen[0].deadline == deadline, "the caller's own deadline is handed through"


def test_without_a_local_engine_the_api_answers_even_when_routing_is_on() -> None:
    """A local model is optional: nothing asks the owner to install one first (§9)."""
    api, local = Leg("api"), Leg("local")
    router = _router(api, None, _view(strictness=0, local=False))
    answer = _run(router)
    assert answer.provenance.adapter == "api"
    assert not local.seen


# --- the dial picks the first target -------------------------------------------------------


@pytest.mark.parametrize(
    ("dial", "first"),
    [(0, "local"), (1, "api"), (49, "api"), (50, "api"), (99, "api"), (100, "api")],
)
def test_the_dial_picks_the_first_target_and_the_middle_waits_for_evidence(
    dial: int, first: str
) -> None:
    """§20 R02/R04/R13, §10.3: ``0`` starts local, ``100`` starts the API, and ``1``-``99``
    starts with the API because no profile can justify preferring the local model yet.

    The middle used to split at 50, which is a rule the handoff does not state: §10.3 step 4
    makes ``1``-``99`` conditional on a matching profile with enough evidence and a known cost,
    and §13's table says what to do meanwhile — pick the API before the call. There is no
    profile store (#773 E04) and no price version (B14), so the condition cannot hold, and a
    midpoint would have preferred the local model on settings no evidence covers.
    """
    api, local = Leg("api"), Leg("local")
    answer = _run(_router(api, local, _view(strictness=dial)))
    assert answer.provenance.adapter == first
    other = local if first == "api" else api
    assert not other.seen, "the first target answering ends the ask"


def test_a_middle_dial_waits_for_a_profile_but_still_lets_the_other_engine_answer() -> None:
    """§20 R13, §10.3 step 4 and §13's table: no profile means the API is asked first.

    §13's table says the same for the no-profile row: the normal middle position picks the API
    before the call, and only the local-first end may try the local model first. This build has no
    profile store at all (#773 E04), so every position between the two ends is in that state, and
    preferring the local model there would be a claim the evidence cannot make. The same positions
    are still preferences, not a veto: one API failure switches to the local engine, exactly as at
    100, so nothing here re-introduces the old "this end may not use the other engine" admission
    (§10.3 step 3).
    """
    for dial in (1, 25, 50, 99):
        api, local = Leg("api"), Leg("local")
        answer = _run(_router(api, local, _view(strictness=dial)))
        assert answer.provenance.adapter == "api", f"dial {dial} preferred local without evidence"
        assert local.seen == [], "the local model was not asked at all"

    falling_api, fallback_local = Leg("api", error=TransientInferenceError("down")), Leg("local")
    answer = _run(_router(falling_api, fallback_local, _view(strictness=25)))
    assert answer.provenance.adapter == "local", "a middle preference still allows the backup"
    assert len(falling_api.seen) == 1
    assert len(fallback_local.seen) == 1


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


def test_the_dial_only_decides_who_is_asked_first() -> None:
    """§20 Q12: a preference is not a fact standard, so it cannot re-cut the question.

    The same business ask reaches whichever engine is preferred as the value the other end would
    have sent — instructions, question, labelled context, shape, budget and labels included — and
    the engine that was not preferred is not asked at all. The dial is therefore an order, not an
    edit: nothing here can lower an action threshold or soften what the Core asks for.
    """
    request = _rich_ask()
    local_first_api, local_first_local = Leg("api"), Leg("local")
    _run(_router(local_first_api, local_first_local, _view(strictness=0)), request)
    api_first_api, api_first_local = Leg("api"), Leg("local")
    _run(_router(api_first_api, api_first_local, _view(strictness=99)), request)

    (local_saw,) = local_first_local.seen
    (api_saw,) = api_first_api.seen
    assert local_saw == api_saw, "the dial changed the request, not only the order"
    assert local_saw.question == request.question
    assert local_saw.context == request.context
    assert local_saw.sensitivity == request.sensitivity
    # The preference really was the only difference: each end asked one engine and not the other.
    assert local_first_api.seen == []
    assert api_first_local.seen == []


# --- one failure switch, in both directions ------------------------------------------------


def test_a_local_timeout_switches_once_to_the_api() -> None:
    """§20 R03: the local model is the API's availability fallback (§11.1).

    Dial 0 prefers the local engine and does not guard it: when it fails, the API answers, under
    the same permissions and budget the ask already carried.
    """
    api = Leg("api")
    local = Leg("local", error=TransientInferenceError("local engine is not running"))
    answer = _run(_router(api, local, _view(strictness=0)))
    assert answer.provenance.adapter == "api"
    assert len(local.seen) == 1
    assert len(api.seen) == 1


def test_an_api_timeout_switches_once_to_the_local_model() -> None:
    """§20 R05: dial 100 still reaches the local engine when the API connection fails.

    The strict two-endpoint design this replaces would have refused to answer at all. The switch
    runs both ways, so the API is the local model's quality *and* availability fallback.
    """
    api = Leg("api", error=TransientInferenceError("api is down"))
    local = Leg("local")
    answer = _run(_router(api, local, _view(strictness=99)))
    assert answer.provenance.adapter == "local"
    assert len(api.seen) == len(local.seen) == 1


def test_a_clearance_refusal_still_tries_the_other_target() -> None:
    """The dial grants nothing (ADR-0033), but a refusal makes the *other* engine worth asking."""
    api = Leg("api", error=NotClearedError("api is not cleared for health"))
    local = Leg("local")
    answer = _run(_router(api, local, _view(strictness=99)))
    assert answer.provenance.adapter == "local"


@pytest.mark.parametrize(
    ("strictness", "last_failure"),
    [(0, "api is down"), (99, "local is down")],
    ids=["local-then-api", "api-then-local"],
)
def test_both_targets_failing_raises_the_last_failure_and_never_loops(
    strictness: int, last_failure: str
) -> None:
    """§20 R07/R08: the second failure ends the ask; neither target is asked again."""
    api = Leg("api", error=TransientInferenceError("api is down"))
    local = Leg("local", error=TransientInferenceError("local is down"))
    router = _router(api, local, _view(strictness=strictness))
    with pytest.raises(TransientInferenceError, match=last_failure):
        _run(router)
    assert (len(local.seen), len(api.seen)) == (1, 1), "two attempts, never a third"


def test_zero_switches_allowed_keeps_the_first_target_only() -> None:
    api = Leg("api")
    local = Leg("local", error=TransientInferenceError("local is down"))
    router = _router(api, local, _view(strictness=0, switches=0))
    with pytest.raises(TransientInferenceError):
        _run(router)
    assert not api.seen


def test_a_permanent_failure_propagates_without_a_second_target() -> None:
    """A defect or a bad configuration is not an availability problem: switching pays twice."""
    api = Leg("api", error=ValueError("the request is malformed"))
    local = Leg("local")
    router = _router(api, local, _view(strictness=99))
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
    router = _router(api, local, _view(strictness=99))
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
    router = _router(api, local, _view(strictness=0))
    with pytest.raises(BudgetExhaustedError, match="budget is spent"):
        _run(router)
    assert not api.seen, "a refusal for money may not become an API send"


@pytest.mark.parametrize("dial", [0, 99])
@pytest.mark.parametrize(
    "refusal",
    [
        PermanentInferenceError("task=converse.reply: request is invalid"),
        AttachmentError("task=converse.reply: the provider rejected the picture"),
        ProviderUnavailableError("api: 401 unauthorized"),
    ],
    ids=["bad-request", "bad-attachment", "bad-credentials"],
)
def test_a_typed_refusal_is_not_the_other_targets_to_fix(refusal: Exception, dial: int) -> None:
    """§20 R09/R10: a refused shape, attachment or credential buys no second target.

    These are decisions about the request or the account, not the engine being unavailable. Handing
    them to the local backup would dress a configuration the owner has to fix up as "the model is
    flaky", and a 401 that falls back quietly never gets fixed. R09 names the bad request, the bad
    attachment and the exhausted budget; R10 names the credential and the typed outage.
    """
    first = Leg("local", error=refusal) if dial == 0 else Leg("api", error=refusal)
    other = Leg("api") if dial == 0 else Leg("local")
    api, local = (other, first) if dial == 0 else (first, other)
    with pytest.raises(type(refusal)):
        _run(_router(api, local, _view(strictness=dial)))
    assert other.seen == [], "a refusal about the request or the account is not an outage"


# --- readiness belongs to the pair, not to the API (E10) -----------------------------------


def test_api_readiness_does_not_gate_the_local_backup() -> None:
    """§20 E10: an API that is not ready must not make a ready local engine unreachable.

    Readiness is a statement about the pair (§9): with the API offline and a working local model
    the process is ready, and the local leg answers. The router therefore reads no readiness flag
    at all — the dial decides the first target and one failure decides the switch — so a check
    that only looks at ``main`` can never lock the owner out of the engine that does work, and can
    never cause an API send on its own either.
    """
    api = Leg("api", error=TransientInferenceError("api is down"))
    local = Leg("local")
    answer = _run(_router(api, local, _view(strictness=99, api_ready=False)))
    assert answer.provenance.adapter == "local", "the local engine answers with no API at all"

    unready_api = Leg("api")
    local_first = Leg("local")
    first = _run(_router(unready_api, local_first, _view(strictness=0, api_ready=False)))
    assert first.provenance.adapter == "local"
    assert not unready_api.seen, "a readiness flag is not a reason to contact the API"


# --- the owner's bound ----------------------------------------------------------------------


def test_the_backup_attempt_ends_inside_the_owners_bound() -> None:
    clock = Clock()
    api = Leg("api", error=TransientInferenceError("api is down"))
    local = Leg("local")
    router = _router(api, local, _view(strictness=99, seconds=30.0), clock=clock)
    _run(router)
    expiry = api.seen[0].deadline
    assert expiry is not None
    assert expiry <= NOW + timedelta(seconds=FIRST_SLICE_SECONDS)
    backup = local.seen[0].deadline
    assert backup is not None
    assert backup <= NOW + timedelta(seconds=30)


def test_an_earlier_caller_deadline_never_lengthens_the_attempt() -> None:
    """Whichever bound is sooner wins: the caller's own deadline is respected, never extended."""
    api = Leg("api")
    local = Leg("local")
    sooner = NOW + timedelta(seconds=10)
    router = _router(api, local, _view(strictness=99, seconds=30.0))
    _run(router, _ask(deadline=sooner))
    assert api.seen[0].deadline is not None
    assert api.seen[0].deadline <= sooner

    later = NOW + timedelta(seconds=120)
    api_leg = Leg("api")
    _run(_router(api_leg, local, _view(strictness=99, seconds=30.0)), _ask(deadline=later))
    assert api_leg.seen[0].deadline is not None
    assert api_leg.seen[0].deadline <= NOW + timedelta(seconds=FIRST_SLICE_SECONDS)


def test_no_time_left_fails_explicitly_without_calling_anyone() -> None:
    """A reply with no time left says so; it never starts an attempt it cannot finish."""
    api, local = Leg("api"), Leg("local")
    router = _router(api, local, _view(strictness=99, seconds=30.0))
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
    # switch it would ask the local engine — a new call for a reply nobody is waiting for — and
    # publish its answer. And because nothing was tried, the next ask of the same words still
    # switches normally rather than being told the local target was already spent.

    async def scenario() -> tuple[Hangs, Leg, str | None]:
        api, local = Hangs("api"), Leg("local")
        router = _router(api, local, _view(strictness=99, seconds=30.0), clock=Clock())
        reply = asyncio.create_task(router.ask(_ask()))
        await asyncio.wait_for(api.waiting.wait(), 1.0)
        reply.cancel()
        with pytest.raises(asyncio.CancelledError):
            await reply
        assert not local.seen, "a cancelled reply starts no new call (§20 B10)"
        api.error = TransientInferenceError("the API is down")
        again = await router.ask(_ask())
        return api, local, again.text

    api, local, text = asyncio.run(scenario())
    assert len(api.seen) == 2, "the first target was asked once in each phase"
    assert text == "from local", "the next ask still switches: nothing about the cancel was kept"
    assert len(local.seen) == 1


@pytest.mark.parametrize(
    ("remaining", "first", "backup"),
    [
        (120.0, 90.0, 115.0),
        (30.0, 18.75, 25.0),
        (28.0, 17.25, 23.0),
        (20.0, 11.25, 15.0),
        (15.0, 7.5, 10.0),
        (10.0, 3.0, 5.0),
        (5.0, 0.0, 0.0),
        (3.0, 0.0, 0.0),
        (0.0, 0.0, 0.0),
    ],
)
def test_the_slices_keep_the_reserve(remaining: float, first: float, backup: float) -> None:
    assert attempt_seconds(remaining, 0) == pytest.approx(first)
    assert attempt_seconds(remaining, 1) == pytest.approx(backup)


def test_a_full_120_second_bound_keeps_five_seconds_to_finalize() -> None:
    """90 s plus a 25 s backup keeps five seconds for checks and the answer."""
    first = attempt_seconds(120.0, 0)
    assert 120.0 - first - attempt_seconds(120.0 - first, 1) >= FINALIZE_RESERVE_SECONDS


def test_a_backup_keeps_its_minimum_while_time_is_left() -> None:
    """A ten-second bound gives the first leg three seconds and keeps a two-second backup."""
    assert attempt_seconds(10.0, 0) == pytest.approx(3.0)
    assert attempt_seconds(7.0, 1) == pytest.approx(2.0)


# --- the saved preference is read per ask ---------------------------------------------------


def test_changing_the_dial_applies_to_the_next_ask() -> None:
    api, local = Leg("api"), Leg("local")
    state = {"view": _view(strictness=99)}

    def read() -> RoutingView:
        return state["view"]

    router = LocalRouterAgent(api, lambda: local, state=read, clock=Clock())
    assert _run(router).provenance.adapter == "api"
    state["view"] = state["view"].model_copy(
        update={"settings": state["view"].settings.model_copy(update={"enabled": False})}
    )
    assert _run(router).provenance.adapter == "api"
    assert len(api.seen) == 2
    assert not local.seen


def test_attaching_a_local_engine_takes_effect_without_a_restart() -> None:
    api, local = Leg("api"), Leg("local")
    bound: dict[str, Leg | None] = {"agent": None}
    state = {"view": _view(strictness=0, local=False)}
    router = LocalRouterAgent(
        api, lambda: bound["agent"], state=lambda: state["view"], clock=Clock()
    )
    assert _run(router).provenance.adapter == "api", "no local engine yet"
    bound["agent"] = local
    state["view"] = _view(strictness=0)
    assert _run(router).provenance.adapter == "local"


def test_an_ask_keeps_the_view_it_started_with() -> None:
    """The switch budget stays frozen; later reads may only revoke local sends (ADR-0050)."""
    reads: list[int] = []
    initial, later = _view(strictness=0, switches=0), _view(strictness=0, switches=1)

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


# --- one reply, one bound: the queue's time is already spent (B01) ------------------------


def test_a_queued_turn_never_regains_the_time_it_already_spent() -> None:
    """B01: five seconds in the queue leave 25, not a fresh 30 (#773 §15)."""
    api, local = Leg("api"), Leg("local", error=TransientInferenceError("down"))
    router = _router(api, local, _view(strictness=0), clock=Clock())
    bounded = NOW + timedelta(seconds=25)
    _run(router, _ask(deadline=bounded))
    seen = local.seen + api.seen
    assert len(seen) == 2
    assert all(request.deadline is not None for request in seen)
    # Neither leg may be given time the turn no longer has, and the first is capped at its
    # own slice rather than at the whole remaining bound.
    assert all(request.deadline <= bounded for request in seen)  # type: ignore[operator]
    assert local.seen[0].deadline is not None
    assert local.seen[0].deadline <= NOW + timedelta(seconds=FIRST_SLICE_SECONDS)


def test_a_turn_with_no_time_left_never_starts_a_leg() -> None:
    """A bound already spent at the entry is an explicit failure, not a call (#773 §15)."""
    api, local = Leg("api"), Leg("local")
    router = _router(api, local, _view(strictness=0), clock=Clock())
    with pytest.raises(BudgetExhaustedError):
        _run(router, _ask(deadline=NOW + timedelta(seconds=FINALIZE_RESERVE_SECONDS)))
    assert not api.seen
    assert not local.seen


@pytest.mark.parametrize("dial", [0, 99])
def test_a_slow_first_target_leaves_the_backup_only_the_remainder(dial: int) -> None:
    """B02/B03: one expiry covers both legs, so the backup gets what is left of it.

    The first target spends 20 s of the owner's 30 s before it fails. The other target may then be
    tried, but only inside the bound that is left — a slice recomputed per leg would hand it 12 s
    and run the reply past the owner's own deadline.
    """
    clock = Clock()
    down = TransientInferenceError("the first target went away")
    api: Leg = Spends("api", clock=clock, seconds=20.0, error=down) if dial == 99 else Leg("api")
    local: Leg = (
        Spends("local", clock=clock, seconds=20.0, error=down) if dial == 0 else Leg("local")
    )
    first, second = (api, local) if dial == 99 else (local, api)
    _run(_router(api, local, _view(strictness=dial, seconds=30), clock=clock))
    assert (len(first.seen), len(second.seen)) == (1, 1)
    deadline = second.seen[0].deadline
    assert deadline is not None
    # The backup can use the five seconds left before finalization, with no fresh deadline.
    assert (deadline - NOW).total_seconds() == pytest.approx(25.0)
    assert deadline <= NOW + timedelta(seconds=30 - FINALIZE_RESERVE_SECONDS)


@pytest.mark.parametrize("dial", [0, 99])
def test_a_bound_the_first_target_spent_starts_no_second_one(dial: int) -> None:
    """B04: a spent *slice* may switch; a spent *bound* may not send again.

    The first target uses all 30 s before failing, so nothing is left for the other one. The owner
    gets that failure rather than an attempt the router would have to cut off on its first byte.
    """
    clock = Clock()
    down = TransientInferenceError("the first target went away")
    api: Leg = Spends("api", clock=clock, seconds=30.0, error=down) if dial == 99 else Leg("api")
    local: Leg = (
        Spends("local", clock=clock, seconds=30.0, error=down) if dial == 0 else Leg("local")
    )
    first, second = (api, local) if dial == 99 else (local, api)
    stats = SwitchStats()
    with pytest.raises(TransientInferenceError):
        _run(_router(api, local, _view(strictness=dial, seconds=30), clock=clock, stats=stats))
    assert len(first.seen) == 1
    assert second.seen == [], "the bound is spent, so there is no second send"
    assert stats.snapshot().failed == 1


# --- one frozen prompt, only the slice is redrawn (S11) -----------------------------------


def test_a_switch_re_sends_the_frozen_prompt_unchanged() -> None:
    """§20 S11: the second leg gets the request the first leg got, not a rebuilt or trimmed one.

    Context reduction has already run by the time ``ask`` is called, so a leg that failed must not
    cause it to run again: with reduction in front of the router, a per-leg rebuild would multiply
    that work for every retry and could hand the backup a different question than the one the
    owner's deadline was set for. The only field a leg may see differently is its own slice of that
    deadline.
    """
    clock = Clock()
    api = Leg("api", error=TransientInferenceError("api is down"))
    local = Leg("local")
    router = _router(api, local, _view(strictness=99, seconds=30.0), clock=clock)
    frozen = replace(
        _ask(),
        context=(ContextBlock(label="SURFACE_EXTERNAL", content='{"entries": []}'),),
    )
    _run(router, frozen)
    first, second = api.seen[0], local.seen[0]
    assert second is not first
    assert replace(second, deadline=first.deadline) == first, "only the deadline differs per leg"
    assert replace(second, deadline=None) == frozen, "nothing was reduced, trimmed or restamped"


def test_a_rich_ask_reaches_the_local_leg_unrewritten() -> None:
    """§20 Q17: the same task and context reach both ends, and nothing is rewritten for local.

    S11 pins the frozen prompt for the plain ask. This pins it for the ask that actually carries
    framing worth rewriting — instructions, two labelled context blocks, a shape and a sensitivity
    set — on the path where a rewrite would be most tempting: the API failed and the backup is a
    local model with a smaller window and no tools of its own. Dropping the context a small window
    cannot hold, or reframing it as a "local candidate", would make the two answers incomparable
    and would price a weaker engine as the same ask (§20 Q17, §10.3). The local leg therefore sees
    the value the API leg saw, with its own slice of the deadline as the only difference.
    """
    api = Leg("api", error=TransientInferenceError("api is down"))
    local = Leg("local")
    router = _router(api, local, _view(strictness=99, seconds=30.0), clock=Clock())
    frozen = _rich_ask()
    _run(router, frozen)

    (api_saw,) = api.seen
    (local_saw,) = local.seen
    assert local_saw.instructions == frozen.instructions
    assert local_saw.question == frozen.question
    assert local_saw.shape == frozen.shape
    assert [block.label for block in local_saw.context] == ["NOW", "SURFACE_EXTERNAL"]
    assert local_saw.context == frozen.context
    assert local_saw.sensitivity == frozen.sensitivity
    assert replace(local_saw, deadline=api_saw.deadline) == api_saw, "the local leg saw a rewrite"


# --- what the owner can see afterwards (#773 §16) -----------------------------------------


def test_an_answer_from_the_first_target_is_counted_without_a_switch() -> None:
    stats = SwitchStats()
    _run(_router(Leg("api"), Leg("local"), _view(strictness=99), stats=stats))
    counts = stats.snapshot()
    assert (counts.asks, counts.first_api, counts.answered_api) == (1, 1, 1)
    assert counts.switched == 0
    assert counts.reasons == {}


def test_a_failed_first_target_is_counted_with_its_reason() -> None:
    """A switch that leaves no trace is indistinguishable from a bug, so the reason is counted."""
    stats = SwitchStats()
    local = Leg("local", error=TimeoutError("local is slow"))
    _run(_router(Leg("api"), local, _view(strictness=0), stats=stats))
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
        _run(_router(api, local, _view(strictness=0), stats=stats))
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
    _run(_router(Leg("api"), local, _view(strictness=0), clock=clock, stats=stats))
    counts = stats.snapshot()
    assert counts.last_latency_ms == 2500
    assert counts.last_at == clock.now, "the duration and the timestamp describe the same instant"


def test_the_duration_covers_both_legs_and_is_not_the_first_one() -> None:
    """A switch is one reply: the number has to be the whole ask, not the attempt that failed."""
    stats = SwitchStats()
    clock = Clock()
    local = Spends("local", clock=clock, seconds=3.0, error=TimeoutError("local is slow"))
    api = Spends("api", clock=clock, seconds=1.5)
    _run(_router(api, local, _view(strictness=0), clock=clock, stats=stats))
    assert stats.snapshot().last_latency_ms == 4500


def test_a_promoted_answer_is_timed_like_any_other_reply() -> None:
    """§13 point 7 is the other way a local reply happens, and it spends the owner's time too."""
    clock = Clock()
    stats = SwitchStats(clock=clock)
    api = Spends("api", clock=clock, seconds=4.0, error=TransientInferenceError("api is down"))
    router = _router(
        api,
        Leg("local"),
        _view(strictness=99, shadow=True),
        clock=clock,
        stats=stats,
        shadow=Promoted(),
    )
    answer = _run(router)
    assert answer.provenance is not None
    assert answer.provenance.adapter == "local"
    counts = stats.snapshot()
    assert (counts.answered_local, counts.switched) == (1, 1)
    assert counts.last_latency_ms == 4000


def test_a_reply_that_never_came_is_timed_too() -> None:
    """The last of the three record sites: a failed ask still spent the owner's time."""
    stats = SwitchStats()
    clock = Clock()
    local = Spends("local", clock=clock, seconds=2.0, error=TimeoutError("local is slow"))
    api = Leg("api", error=TransientInferenceError("api is down"))
    with pytest.raises(TransientInferenceError):
        _run(_router(api, local, _view(strictness=0), clock=clock, stats=stats))
    counts = stats.snapshot()
    assert counts.last_latency_ms == 2000
    assert counts.reasons == {"error": 1}, "one reason per ask: the failure that ended it"


def test_no_time_left_is_counted_as_out_of_time() -> None:
    """Nothing was called, so the reason has to say that rather than blaming an engine."""
    stats = SwitchStats()
    clock = Clock(advance=120.0)
    with pytest.raises(BudgetExhaustedError):
        _run(_router(Leg("api"), Leg("local"), _view(strictness=0), clock=clock, stats=stats))
    counts = stats.snapshot()
    assert counts.failed == 1
    assert counts.reasons == {"out-of-time": 1}


def test_an_ask_with_routing_off_is_not_counted_at_all() -> None:
    """These counters explain switching; an untouched path has nothing to explain."""
    stats = SwitchStats()
    _run(_router(Leg("api"), Leg("local"), _view(enabled=False), stats=stats))
    assert stats.snapshot().asks == 0


def test_the_counters_are_optional_so_a_bare_router_still_runs() -> None:
    answer = _run(_router(Leg("api"), Leg("local"), _view(strictness=99)))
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

    _run(_router(Leg("api"), Watcher("local"), _view(strictness=0), sends=sends))
    assert seen == [1], "the send is counted for the whole time it runs"
    assert sends.count == 0, "and released when it finishes"


def test_an_api_send_is_not_counted_as_a_local_one() -> None:
    """The count answers one question — what is still reading the local model — and only that."""
    sends = LocalSends()
    _run(_router(Leg("api"), Leg("local"), _view(strictness=99), sends=sends))
    assert sends.count == 0


def test_a_failed_local_send_still_releases_the_count() -> None:
    """Otherwise one failure would keep the model undeletable until a restart."""
    sends = LocalSends()
    local = Leg("local", error=TransientInferenceError("the model went away"))
    with pytest.raises(TransientInferenceError):
        _run(_router(Leg("api"), local, _view(strictness=0, switches=0), sends=sends))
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


def test_the_api_is_not_asked_about_a_label_it_may_not_see_even_when_it_goes_first() -> None:
    """S01: dial 100 prefers the API, but a permission is not a preference — and local failing
    afterwards is not a reason to ask it anyway."""
    inner = Leg("api")
    api = _uncleared_api(inner)
    local = Leg("local", error=TransientInferenceError("the model is not loaded"))
    router = _router(api, local, _view(strictness=99))

    with pytest.raises(TransientInferenceError):
        _run(router, _ask(sensitivity=frozenset({"health"})))

    assert inner.seen == [], "the API transport was never reached"
    assert local.seen != [], "the local fallback was the one asked instead"


def test_a_local_failure_does_not_open_the_api_to_a_label_it_may_not_see() -> None:
    """S01 the other way: local first fails, and the API backup still refuses unsent."""
    inner = Leg("api")
    api = _uncleared_api(inner)
    local = Leg("local", error=TransientInferenceError("connection refused"))
    router = _router(api, local, _view(strictness=0))

    with pytest.raises(NotClearedError):
        _run(router, _ask(sensitivity=frozenset({"health"})))

    assert inner.seen == [], "a failed local leg is not a clearance for the API"
    assert len(local.seen) == 1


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
    router = _router(runtime, local, _view(strictness=0), peer=runtime.main_peer)

    with pytest.raises(EngineUnavailableError):
        _run(router)

    assert second.seen == [], "the provider saved mid-ask is never asked about the old ask"
    assert first.seen == [], "the frozen binding is gone, so it is not sent either"
    assert len(local.seen) == 1, "the local leg was tried once, as the dial asked"


# --- the shadow (§18, D3): one pair offered, never waited for ------------------------------


class ApiLeg(Leg):
    """A leg whose answer carries the request id a pair has to be named after."""

    def __init__(self, label: str, *, request_id: str | None = "req-1") -> None:
        super().__init__(label)
        self.request_id = request_id

    async def ask(self, request: AskRequest) -> AskAnswer:
        answer = await super().ask(request)
        assert answer.provenance is not None
        return replace(answer, provenance=replace(answer.provenance, request_id=self.request_id))


class Sink:
    """A shadow store that only records what it was offered; the local run is not its test."""

    def __init__(self, *, outcome: str = STORED, error: Exception | None = None) -> None:
        self.offers: list[tuple[ShadowPair, Agent]] = []
        self.skips: list[str] = []
        self.outcome = outcome
        self.error = error

    async def offer(self, pair: ShadowPair, agent: Agent) -> str:
        self.offers.append((pair, agent))
        if self.error is not None:
            raise self.error
        return self.outcome

    def collected(self) -> int:
        return 0

    def note_skip(self, reason: str) -> None:
        self.skips.append(reason)

    def shadow_for(self, request: AskRequest, *, policy_version: str) -> ShadowRecord | None:
        # This double writes no records, so no ask of it can be promoted: the ordinary switch to
        # local is what the offer tests below are about.
        return None

    async def settle(self, record: ShadowRecord, *, timeout: float) -> ShadowRecord | None:
        return record

    def promote(self, record: ShadowRecord) -> Usage:
        return Usage()


class Promoted(Sink):
    """A store holding a settled local run for the ask: the §13 point 7 promotion.

    ``Sink`` writes no records, so its asks cannot be promoted. This double has one, which is
    the other way the local target answers a reply: the API leg fails and the run this same
    request already made stands in.
    """

    def __init__(self) -> None:
        super().__init__()
        self.promotions: list[ShadowRecord] = []

    def shadow_for(self, request: AskRequest, *, policy_version: str) -> ShadowRecord | None:
        return ShadowRecord(
            pair=ShadowPair(
                request_id="req-1",
                task=request.task,
                probability=1.0,
                window="warmup",
                created_at=NOW,
                request=request,
                api_text="from api",
                policy_version=policy_version,
            ),
            local_text="from the local",
            local_provenance=ModelProvenance(adapter="local", model="local", at=NOW),
            finished_at=NOW,
        )

    def promote(self, record: ShadowRecord) -> Usage:
        self.promotions.append(record)
        return Usage()


def test_a_promoted_shadow_answer_is_never_calibrated() -> None:
    # §20 Q11: a model's own confidence never becomes calibration. The promoted answer is
    # rebuilt from the local run's words and provenance, and ``ShadowRecord`` has no calibrated
    # field to carry a claim in, so the router stamps False on the way out (invariant 10).
    api, local, sink = ApiLeg("api"), Leg("local"), Promoted()
    api.error = TransientInferenceError("the API is down")
    router = _router(api, local, _view(shadow=True), shadow=sink)
    answer = _run(router)
    assert answer.text == "from the local", "the promoted answer is the run's own words"
    assert answer.provenance.adapter == "local", "its provenance names the engine that answered"
    assert answer.calibrated is False, "no model's self-report becomes calibration"
    assert not local.seen, "the promotion is the switch: the local leg is not asked again"
    assert len(sink.promotions) == 1, "the run's spend is charged to the reply exactly once"


def test_the_api_answer_is_also_offered_to_the_local_engine() -> None:
    # H01: the pair carries the frozen request itself, so the local leg is asked the same thing
    # rather than a question rebuilt from it. H03: the rate it was drawn at travels with it.
    api, local, sink = ApiLeg("api"), Leg("local"), Sink()
    router = _router(api, local, _view(shadow=True), shadow=sink)
    request = _ask()
    answer = _run(router, request)
    assert answer.provenance.adapter == "api"
    ((pair, agent),) = sink.offers
    assert pair.request is request
    assert agent is local
    assert pair.request_id == "req-1"
    assert pair.task == "converse.reply"
    assert pair.api_text == "from api"
    # The warmup rate is the one in force with no pairs collected yet, and it is what a later
    # score is divided by, so it is recorded rather than assumed.
    assert (pair.probability, pair.window) == (1.0, "warmup")
    # The foreground did not run the local leg: the store does that after the reply.
    assert not local.seen


def test_a_local_answer_is_not_shadowed() -> None:
    # There is nothing to compare: the local engine already answered this request, and asking it
    # a second time would only spend the machine twice on one question.
    api, local, sink = ApiLeg("api"), Leg("local"), Sink()
    router = _router(api, local, _view(strictness=0, shadow=True), shadow=sink)
    answer = _run(router)
    assert (answer.provenance.adapter, len(local.seen), api.seen) == ("local", 1, [])
    assert sink.offers == []


def test_a_task_the_comparison_cannot_read_is_not_shadowed() -> None:
    # H04: only the interactive reply is shadowed. A dispatch or a command decision has its own
    # contract, and comparing it needs a rubric the quality slice has not defined yet.
    api, local, sink = ApiLeg("api"), Leg("local"), Sink()
    router = _router(api, local, _view(shadow=True), shadow=sink)
    request = replace(_ask(), task="command.decide")
    _run(router, request)
    assert sink.offers == []
    assert sink.skips == ["other-task"]


def test_a_pictured_reply_is_the_same_interactive_ask_for_the_dial() -> None:
    # I04, §12: the runtime stamps a request that carries a picture "<task>@<media>", and that is
    # still one user waiting for one reply. The dial chooses its engine like the plain form, and
    # nothing is recorded as a task the comparison cannot read.
    api, local, sink = ApiLeg("api"), Leg("local"), Sink()
    router = _router(api, local, _view(strictness=0), shadow=sink)
    request = replace(_ask(), task="converse.reply@media")
    answer = _run(router, request)
    assert answer.provenance.adapter == "local", "local-first dials local for a pictured reply too"
    assert [seen.task for seen in local.seen] == ["converse.reply@media"], "by the same route key"
    assert sink.skips == [], "a pictured reply is not the other-task skip"


def test_a_request_without_an_id_is_not_shadowed() -> None:
    # H10: a pair that cannot be deduplicated would weigh twice in any average built from it, so
    # a request this build cannot name is not shadowed at all.
    api, local, sink = ApiLeg("api", request_id=None), Leg("local"), Sink()
    router = _router(api, local, _view(shadow=True), shadow=sink)
    _run(router)
    assert sink.offers == []
    assert sink.skips == ["unnamed"]


def test_the_switch_off_draws_nothing_even_at_a_permissive_dial() -> None:
    # §18: the shadow is the owner's choice, not a consequence of routing being on. H03: the
    # refusal is counted with its reason, so an empty sample has a readable cause.
    api, local, sink = ApiLeg("api"), Leg("local"), Sink()
    router = _router(api, local, _view(shadow=False), shadow=sink)
    _run(router)
    assert sink.offers == []
    assert sink.skips == ["switched-off"]


def test_a_draw_that_says_no_is_counted_as_not_drawn() -> None:
    # H03/H05: most requests are not drawn once the steady rate applies; that is a decision, and it
    # has to be visible as one rather than reading as a shadow that silently failed.
    api, local, sink = ApiLeg("api"), Leg("local"), Sink()
    router = _router(api, local, _view(shadow=True, shadow_rate=0.0), shadow=sink)
    _run(router)
    assert sink.offers == []
    assert sink.skips == ["not-drawn"]


def test_with_no_local_engine_there_is_nothing_to_shadow() -> None:
    # The draw needs an engine to run on; the sampler's own reason for skipping says so.
    api, sink = ApiLeg("api"), Sink()
    router = _router(api, None, _view(local=False, shadow=True), shadow=sink)
    _run(router)
    assert sink.offers == []
    assert sink.skips == ["no-local"]


def test_the_local_first_set_never_grows_as_the_dial_rises() -> None:
    # R06: with the input, the health and the price held fixed, the requests that start local can
    # only shrink as the dial rises. The torture is the whole 1-99 range, not the two ends: a
    # future graded dial must not reintroduce a slot where a higher preference still starts local.
    #
    # Today the set is empty over 1-99, because §10.3 step 4 makes those positions conditional on
    # a profile and §13's table says to pick the API until there is one (#773 R13). The invariant
    # this test exists for is the *shape* of the answer, not the current emptiness: every dial in
    # the range must start the API, and the moment a graded dial starts local somewhere it must
    # still never start local again above that point.
    first = {}
    for dial in range(1, 100):
        api, local = Leg("api"), Leg("local")
        router = _router(api, local, _view(strictness=dial))
        first[dial] = _run(router).provenance.adapter
    seen_api = False
    for dial, who in first.items():
        if who == "api":
            seen_api = True
        else:
            assert not seen_api, f"dial {dial} starts local after the dial had moved to the API"
    assert set(first.values()) == {"api"}, "no middle position may prefer local without evidence"
    assert first[1] == "api", "the low end of the middle waits for a profile (§10.3 step 4)"
    assert first[99] == "api", "the high end prefers the API"
    assert first[50] == "api", "the midpoint is the API's for the same reason as every other one"


def test_routing_off_restores_the_old_answer_for_a_tasked_request() -> None:
    # R12: off is the routing this app had before #773 for every task spelling, including the
    # "task@media" form the runtime uses to pick an engine. The router adds nothing and the
    # request reaches the API leg exactly as it was handed in.
    api, local = Leg("api"), Leg("local")
    router = _router(api, local, _view(enabled=False, strictness=0))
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
    router = _router(api, None, _view(local=False, strictness=0))
    with pytest.raises(TransientInferenceError):
        _run(router)
    assert len(api.seen) == 1, "one attempt, no retry loop of the router's own"


@pytest.mark.parametrize("dial", [0, 50, 100])
def test_off_measures_nothing_at_any_dial(dial: int) -> None:
    # §20 R01: with the local feature off, every dial is the legacy path — the API answers, the
    # local engine is never called, and nothing is measured. "Disable local" stops routing and
    # shadow tasks alike (§8.2), so the shadow's own switch (§18) decides whether an enabled
    # feature measures; it cannot keep measuring a feature the owner switched off.
    api, local, sink = ApiLeg("api"), Leg("local"), Sink()
    router = _router(api, local, _view(enabled=False, strictness=dial, shadow=True), shadow=sink)
    answer = _run(router)
    assert answer.provenance.adapter == "api"
    assert local.seen == []
    assert sink.offers == []
    assert sink.skips == ["routing-off"]


def test_a_pair_the_store_cannot_keep_does_not_cost_the_owners_reply() -> None:
    # H02: a comparison that cannot start is skipped, never raised into the reply the owner is
    # waiting for. The answer is the API's, unchanged.
    api, local, sink = ApiLeg("api"), Leg("local"), Sink(error=RuntimeError("no room"))
    router = _router(api, local, _view(shadow=True), shadow=sink)
    answer = _run(router)
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    assert len(sink.offers) == 1


def test_a_busy_store_leaves_the_reply_untouched() -> None:
    # H02: one shadow at a time. The second request is skipped, and its reply is still the API's.
    api, local, sink = ApiLeg("api"), Leg("local"), Sink(outcome=BUSY)
    router = _router(api, local, _view(shadow=True), shadow=sink)
    answer = _run(router)
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    assert [pair.request_id for pair, _ in sink.offers] == ["req-1"]


# --- an ask the window cannot hold is never trimmed to fit (R13) ---------------------------
#
# §20 R13: no profile, an ask past the window, or media the target cannot read means the middle
# tier answers or the ask has no candidate — never a trimmed prompt and never a dropped label. The
# trim is the dangerous half: a model reads the first N tokens of a longer prompt and answers the
# beginning of a question as though it were the whole one, so nothing downstream can tell that
# answer from a good one. That is why the size is checked before the send rather than after.


def _long_ask(tokens: int = 4000) -> AskRequest:
    """An ask whose context alone is far past every window these tests set."""
    return replace(_ask(), context=(ContextBlock(label="SURFACE_EXTERNAL", content="字" * tokens),))


def test_an_ask_past_the_local_window_is_not_sent_to_the_local_engine() -> None:
    """R13: the middle tier answers instead of a model being handed a prompt it will cut."""
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    router = _router(api, local, _view(strictness=0, window=1024), stats=stats)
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


def test_the_ask_that_does_not_fit_reaches_the_api_whole() -> None:
    """R13: no trimming and no relabelling — the middle tier gets the ask the caller made."""
    api, local = ApiLeg("api"), Leg("local")
    request = replace(_long_ask(), sensitivity=frozenset({"personal"}))
    router = _router(api, local, _view(strictness=0, window=1024))
    _run(router, request)
    sent = api.seen[0]
    assert [block.content for block in sent.context] == [block.content for block in request.context]
    assert (sent.question, sent.instructions) == (request.question, request.instructions)
    assert sent.sensitivity == frozenset({"personal"}), "a label is never dropped to make it fit"


def test_an_ask_that_fits_the_window_is_still_answered_locally() -> None:
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(strictness=0, window=8192))
    answer = _run(router, _long_ask(100))
    assert answer.provenance.adapter == "local"
    assert len(local.seen) == 1
    assert not api.seen


def test_the_window_is_a_ceiling_so_an_ask_that_exactly_fills_it_fits() -> None:
    """The guard is "bigger than", never "as big as": a request at the window is read whole."""
    request = _ask()
    exact = request_tokens(request)
    local = Leg("local")
    fits = _run(_router(ApiLeg("api"), local, _view(strictness=0, window=exact)), request)
    assert fits.provenance.adapter == "local"
    over = _run(
        _router(ApiLeg("api"), Leg("local"), _view(strictness=0, window=exact - 1)), request
    )
    assert over.provenance.adapter == "api"


def test_an_ask_that_fits_the_window_but_not_the_room_goes_to_the_api() -> None:
    """R13: the room is what the engine enforces, and it is about half the window it reports.

    This is the case the window check could not see: a 4K-token ask against an 8192 window looks
    comfortable and is twice the 4098 the runtime was measured to take, so the local leg would have
    answered the first half of the question.
    """
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    router = _router(api, local, _view(strictness=0, window=8192, room=2048), stats=stats)
    answer = _run(router, _long_ask(4000))
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    assert local.seen == [], "the request was never handed over to be cut"
    assert stats.snapshot().reasons == {"too-large": 1}


def test_the_room_is_a_ceiling_so_an_ask_that_exactly_fills_it_fits() -> None:
    """The guard is "bigger than", never "as big as": an ask at the measured room is read whole."""
    request = _ask()
    exact = request_tokens(request)
    fits = _run(
        _router(ApiLeg("api"), Leg("local"), _view(strictness=0, window=8192, room=exact)), request
    )
    assert fits.provenance.adapter == "local"
    over = _run(
        _router(ApiLeg("api"), Leg("local"), _view(strictness=0, window=8192, room=exact - 1)),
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
    router = _router(
        api, local, _view(strictness=0, window=8192, room=picture_room - 1), stats=stats
    )
    answer = _run(router, request)
    assert (answer.provenance.adapter, local.seen) == ("api", [])
    assert stats.snapshot().reasons == {"too-large": 1}


def test_a_picture_that_fits_with_its_charge_is_still_asked_locally() -> None:
    """The charge is added, not a refusal: an ask the engine can really read is still local."""
    api, local = ApiLeg("api"), Leg("local")
    request = _with_file()
    picture_room = request_tokens(request) + _picture_tokens(request)
    router = _router(api, local, _view(strictness=0, window=8192, room=picture_room))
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
    fits = _run(_router(api, local, _view(strictness=0, window=8192, room=exact)), two)
    assert fits.provenance.adapter == "local"
    over = _run(
        _router(ApiLeg("api"), Leg("local"), _view(strictness=0, window=8192, room=exact - 1)), two
    )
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
    fits = _run(_router(api, local, _view(strictness=0, window=8192, room=exact)), request)
    assert (fits.provenance.adapter, fits.text) == ("local", "from local")
    over = _run(
        _router(ApiLeg("api"), Leg("local"), _view(strictness=0, window=8192, room=exact - 1)),
        request,
    )
    assert over.provenance.adapter == "api"


def test_an_unmeasured_room_still_never_filters_a_picture_ask() -> None:
    """No established room is still no limit, picture or not: a guess is not evidence."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(strictness=0, window=8192, room=None))
    answer = _run(router, _with_file())
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")


def test_an_unmeasured_room_leaves_the_window_in_charge() -> None:
    """No probe was read, so the ask is held against the window — what the router did before."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(strictness=0, window=8192, room=None))
    assert _run(router, _long_ask(2000)).provenance.adapter == "local"
    smaller = _router(ApiLeg("api"), Leg("local"), _view(strictness=0, window=1024, room=None))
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
    router = _router(api, local, _view(strictness=0, window=8192, room=2050), stats=stats)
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
    fits = _run(_router(api, local, _view(strictness=0, window=8192, room=exact)), request)
    assert (fits.provenance.adapter, fits.text) == ("local", "from local")
    assert api.seen == []
    over = _run(
        _router(ApiLeg("api"), Leg("local"), _view(strictness=0, window=8192, room=exact - 1)),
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
    fits = _run(_router(api, local, _view(strictness=0, window=8192, room=exact)), request)
    assert (fits.provenance.adapter, fits.text) == ("local", "from local")


def test_an_unmeasured_room_still_never_filters_a_text_ask() -> None:
    """No established room is still no limit, text file or not: a guess is not evidence.

    The window has to be unknown as well for the room to be the only guard in play — an unmeasured
    room leaves the window in charge (the test of that name above), and this ask's 65 536 tokens do
    not fit an 8192 one. What this pins is that the room's absence alone refuses nothing.
    """
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(strictness=0, window=None, room=None))
    answer = _run(router, _with_text(262_144))
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")


def test_an_unknown_window_never_blocks_the_local_engine() -> None:
    """A runtime PPMA did not start has no window PPMA knows, and a guess is not a limit."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(strictness=0, window=None))
    answer = _run(router, _long_ask(20000))
    assert answer.provenance.adapter == "local"
    assert len(local.seen) == 1


def test_the_api_first_dial_does_not_fall_back_to_an_engine_that_cannot_read_the_ask() -> None:
    """R17: the fallback that exists on paper is absent for this ask, not tried and truncated."""
    local, stats = Leg("local"), SwitchStats()
    api = Leg("api", error=TransientInferenceError("down"))
    router = _router(api, local, _view(strictness=99, window=1024), stats=stats)
    with pytest.raises(TransientInferenceError):
        _run(router, _long_ask())
    assert local.seen == []
    counts = stats.snapshot()
    # The API's own failure is what the owner acts on, so it is the reason that gets counted; the
    # size is counted whenever an answer exists to compare against (§20 R13).
    assert (counts.first_api, counts.answered_local, counts.failed) == (1, 0, 1)
    assert counts.reasons == {"error": 1}


def test_the_api_first_dial_does_not_ask_a_model_that_cannot_read_the_file() -> None:
    """R17 at the dial's API end, where the file and not the size is what removes the fallback.

    The test above is named for "an engine that cannot read the ask", but its ask is 4000 wide
    characters, so the size gate answers first and the media gate is never reached - measured:
    removing the media gate at ``local_router.py:680`` leaves that test passing. This is the same
    claim with an ask that fits an 8192-token window and one attachment the local entry does not
    cover, so the only thing that keeps the local engine from being asked is the file.
    """
    local, stats = Leg("local"), SwitchStats()
    api = Leg("api", error=TransientInferenceError("down"))
    router = _router(api, local, _view(strictness=99, window=8192, media=("text",)), stats=stats)
    with pytest.raises(TransientInferenceError):
        _run(router, _with_file())
    assert local.seen == [], "a text-only model is not sent the question without its file"
    counts = stats.snapshot()
    # As in the size case: with no answer to compare against, the API's own failure is the reason
    # a reader is given (§20 R13 counts the size only when an answer exists).
    assert (counts.first_api, counts.answered_local, counts.failed) == (1, 0, 1)
    assert counts.reasons == {"error": 1}


def test_an_ask_past_the_window_is_not_offered_as_a_shadow_pair() -> None:
    """A pair is the frozen request asked again: a truncated half grades a different question."""
    api, local, sink = ApiLeg("api"), Leg("local"), Sink()
    router = _router(api, local, _view(shadow=True, window=1024), shadow=sink)
    answer = _run(router, _long_ask())
    assert answer.provenance.adapter == "api"
    assert sink.offers == []
    assert sink.skips == [SHADOW_SKIP_TOO_LARGE]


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
    inner = Flaky("api", failures=1)
    api = CallPolicyAgent(inner, clock=lambda: NOW, sleep=_no_sleep)
    local = Leg("local")
    stats = SwitchStats()
    router = _router(api, local, _view(strictness=99), stats=stats)
    answer = _run(router)
    assert answer.provenance.adapter == "api"
    assert (inner.attempts, local.seen) == (2, []), "two physical asks, and local untouched"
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
    assert (counts.asks, counts.answered_api, counts.switched) == (1, 1, 0)
    assert counts.reasons == {}, "a re-send that worked is not a switch reason"


def test_a_permanent_failure_is_neither_re_sent_nor_switched() -> None:
    # B06/R09: a permanent error is an answer, not a blip — so it is not re-sent, and it is not a
    # reason to try the other engine either: a request one engine refused on its merits would be
    # refused by the other for the same reason, and the switch would hide a real defect.
    inner = Flaky("api", failures=0)
    inner.error = PermanentInferenceError("the model is retired")
    api = CallPolicyAgent(inner, clock=lambda: NOW, sleep=_no_sleep)
    local = Leg("local")
    router = _router(api, local, _view(strictness=99), stats=SwitchStats())
    with pytest.raises(PermanentInferenceError):
        _run(router)
    assert inner.attempts == 1, "a permanent failure is never re-sent"
    assert local.seen == [], "and it never becomes the other engine's question"


def test_the_drawn_pair_names_both_engines_that_produced_it() -> None:
    # H10: a comparison's numbers are a statement about two models, so the pair is stamped with
    # the binding that is about to answer the local side and the provenance that answered the API
    # side. Neither is read back from the settings later, when the owner may have swapped one.
    api, local, sink = ApiLeg("api"), Leg("local"), Sink()
    router = _router(api, local, _view(shadow=True), shadow=sink)
    _run(router)
    ((pair, _),) = sink.offers
    assert pair.local_engine == EngineIdentity(provider="ollama", model="qwen3:4b")
    assert pair.api_engine == EngineIdentity(provider="api", model="api")


def test_the_drawn_pair_records_the_contract_it_was_asked_under() -> None:
    """§20 E04: the pair carries the template/framing/shape digest, not just the two models.

    The engine identity says *which* model answered; it cannot say how the model was asked, so two
    templates over the same installed bytes would otherwise be one profile. The pair stamps the
    digest the build derives from its own frozen request, which is what lets a template, framing or
    schema change retire the evidence that predates it.
    """
    api, local, sink = ApiLeg("api"), Leg("local"), Sink()
    router = _router(api, local, _view(shadow=True), shadow=sink)
    request = _ask()
    _run(router, request)
    ((pair, _),) = sink.offers
    assert pair.contract == contract_key(request)
    # The owner's words are not the contract: the same build asking a different question the same
    # way is the same contract, or no evidence would ever pool across turns.
    assert contract_key(replace(request, question="something else")) == pair.contract
    # What the pair asked for is: a different task, instructions or shape is a different contract.
    assert contract_key(replace(request, task="ingest.gate")) != pair.contract
    assert contract_key(replace(request, instructions="reply tersely")) != pair.contract


def test_the_drawn_pair_records_the_runtime_build_it_was_asked_against() -> None:
    """§20 E04: the pair names the daemon around the weights, not only the weights.

    Upgrading a runtime in place changes how the same installed bytes answer, so a score earned
    under one build may not be inherited by the next. The pair takes the build from the binding's
    own record — the thing about to be asked — and a binding whose record names no build keeps
    ``None`` rather than being filled in from whatever runs when the report is written.
    """
    api, local, sink = ApiLeg("api"), Leg("local"), Sink()
    router = _router(api, local, _view(shadow=True, runtime="0.32.4"), shadow=sink)
    _run(router, _ask())
    ((pair, _),) = sink.offers
    assert pair.runtime_version == "0.32.4"
    # The contract is about the ask and the runtime is about the daemon: neither stands in for the
    # other, and a build nobody recorded is recorded as unknown rather than assumed today's.
    assert pair.contract == contract_key(_ask())

    unknown = Sink()
    router = _router(ApiLeg("api"), Leg("local"), _view(shadow=True), shadow=unknown)
    _run(router, _ask())
    ((unrecorded, _),) = unknown.offers
    assert unrecorded.runtime_version is None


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


# --- a leg too slow for one slice is not started (B12) ------------------------------------


def _slow_spans(
    seconds: float = FIRST_SLICE_SECONDS + 1, *, view: RoutingView | None = None
) -> LocalSpans:
    """A window that has already seen enough slow local answers to speak about the leg.

    Attributed to the engine ``_view`` binds by default, because a span is a measurement of one
    engine: the router empties a window that belongs to another one (§20 E04). The runtime build is
    part of that attribution, so it is taken from the same view rather than left unnamed.
    """
    source = view if view is not None else _view(strictness=0)
    spans = LocalSpans(identity=_local_identity(source), build=source.local.runtime_version)
    for _ in range(MIN_SPANS):
        spans.record(seconds)
    return spans


def test_a_local_leg_too_slow_for_one_slice_lets_the_api_start() -> None:
    """§20 B12 at the local-first end: the owner does not wait out a bound that cannot be met.

    The slice exists so a hung engine costs one attempt, not the whole reply. A leg whose own
    answers outrun the slice cannot use even that, so starting with it would spend the first slice
    to learn what the previous sends already showed. The preference is still recorded as local, and
    the reason says what moved the answer, so the count reads "the preference could not be honoured"
    rather than "the dial changed".
    """
    api, local, stats = Leg("api"), Leg("local"), SwitchStats()
    router = _router(
        api,
        local,
        _view(strictness=0),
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


def test_a_leg_that_fits_one_slice_is_still_started() -> None:
    """The filter is a bound, not a preference for the API: 14.9 s still fits a 15 s slice."""
    api, local = Leg("api"), Leg("local")
    router = _router(api, local, _view(strictness=0), spans=_slow_spans(FIRST_SLICE_SECONDS - 0.1))
    assert _run(router).text == "from local"
    assert local.seen != []


def test_the_filter_claims_nothing_before_it_has_enough_observations() -> None:
    """A fresh install, or one bad answer, must not take the local model away from its owner."""
    api, local = Leg("api"), Leg("local")
    spans = LocalSpans()
    for _ in range(MIN_SPANS - 1):
        spans.record(40.0)
    router = _router(api, local, _view(strictness=0), spans=spans)
    assert _run(router).text == "from local"


def test_with_no_api_peer_a_slow_local_leg_is_still_asked() -> None:
    """Filtering the only candidate would answer nothing at all, so it is not filtered."""
    local = Leg("local")
    router = _router(
        Leg("api"),
        local,
        _view(strictness=0, api_ready=False),
        spans=_slow_spans(),
        peer=lambda: None,
    )
    assert _run(router).text == "from local"
    assert local.seen != []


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
        _view(strictness=0),
        clock=clock,
        spans=spans,
        sends=LocalSends(),
    )
    answer = _run(router)
    assert answer.text == "from api"
    assert len(spans) == 1
    assert spans.values()[0] == pytest.approx(16.0)
    assert spans.over_slice(FIRST_SLICE_SECONDS) is False  # one sample is below the floor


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
    slow, fast = _view(strictness=0), _for_model(_view(strictness=0), "qwen3:0.6b")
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
    before, after = _view(strictness=0, runtime="0.32.4"), _view(strictness=0, runtime="0.34.0")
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
    view = _view(strictness=0)
    api, local = Leg("api"), Leg("local")
    spans = _slow_spans()
    router = _router_over(api, local, _Switchable(view), spans=spans)
    for _ in range(3):
        assert _run(router).text == "from api"
    assert len(spans) == MIN_SPANS, "the same engine's window is kept"
    assert spans.over_slice(FIRST_SLICE_SECONDS) is True


def test_a_tripped_window_is_not_aged_by_the_asks_it_filters() -> None:
    """The limit the docstring states: while the filter holds, no send arrives to age the window.

    A leg that recovers is therefore only seen to recover when something asks it - another engine
    identity, a restart, or a caller that reads the window - and this test pins that shape instead
    of claiming a clock this build does not keep.
    """
    api, local = Leg("api"), Leg("local")
    spans = _slow_spans()
    router = _router_over(api, local, _Switchable(_view(strictness=0)), spans=spans)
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
    router = _router(api, local, _view(strictness=0, media=("text",)), stats=stats)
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
    router = _router(api, local, _view(strictness=0, media=("text",)))
    answer = _run(router, _with_file("application/pdf"))
    assert (answer.provenance.adapter, local.seen) == ("api", [])


def test_a_picture_beside_a_pdf_needs_a_model_that_reads_both() -> None:
    """A mixed ask is judged by every class it carries, not by its hardest one (R13)."""
    attachments = (
        Attachment(name="page", mime_type="image/png", data=b"\x89PNG\r\n"),
        Attachment(name="doc", mime_type="application/pdf", data=b"%PDF-1.4"),
    )
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(strictness=0, media=("text", "image")))
    answer = _run(router, replace(_ask(), attachments=attachments))
    assert (answer.provenance.adapter, local.seen) == ("api", [])
    assert len(api.seen[0].attachments) == 2

    both, other = ApiLeg("api"), Leg("local")
    router = _router(both, other, _view(strictness=0, media=("text", "image", "pdf")))
    answer = _run(router, replace(_ask(), attachments=attachments))
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")
    assert both.seen == []


def test_a_model_that_reads_pictures_is_still_asked_locally() -> None:
    """A declared class the request carries is not a refusal: the local model answers at 0."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(strictness=0, media=("text", "image")))
    answer = _run(router, _with_file())
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")
    assert api.seen == []


def test_unknown_media_classes_never_block_the_local_model() -> None:
    """Unknown is not the same as "reads nothing", so no declared set means no filter (§20 R13)."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(strictness=0, media=None))
    answer = _run(router, _with_file())
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")


def test_a_text_file_is_not_a_media_refusal() -> None:
    """A text attachment is what every model reads, so it is not filtered out by the class."""
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(strictness=0, media=("text",)))
    answer = _run(router, _with_file("text/plain"))
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")


def test_a_picture_is_not_drawn_into_a_shadow_a_text_only_model_cannot_answer() -> None:
    """R13: the sampler skips it too, counted apart from the window, rather than half-comparing."""
    api, local, sink = ApiLeg("api"), Leg("local"), Sink()
    router = _router(api, local, _view(media=("text",), shadow=True), shadow=sink)
    answer = _run(router, _with_file())
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    assert sink.skips == [SHADOW_SKIP_NO_MEDIA]
    assert local.seen == []


# --- text past one message's budget is not the file either (R13) -----------------------------
#
# The window check prices what the adapter *sends*, and past TEXT_BUDGET that is a note. So the ask
# looks cheap rather than oversized - 45 tokens for a 1 MiB file - passes every window, and the
# engine answers a question about a file it was never given. The note is the honest thing to show
# and the wrong thing to answer, so the same drop the window performs is performed here on its own
# reason: the local engine is never the one asked a question it cannot see.


def test_a_text_file_past_the_budget_is_not_answered_as_a_note() -> None:
    """R13: the priced ask fits, so only this filter stops the note from being answered.

    ``room=8192`` is the point of the test: ``_ask_tokens`` for the 1 MiB attachment is 45 tokens,
    well inside it, so the window check cannot be what routes this ask. The file is carried whole
    to the middle tier — nothing is trimmed to fit — and the local engine is not asked at all.
    """
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    router = _router(api, local, _view(strictness=0, room=8192), stats=stats)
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
    router = _router(api, local, _view(strictness=0, room=8192), stats=stats)
    with pytest.raises(TransientInferenceError, match="api is down"):
        _run(router, _with_text(4 * 262_144))
    assert local.seen == [], "the filter fires before anything is sent to the local engine"
    counts = stats.snapshot()
    assert (counts.failed, counts.switched, counts.not_asked) == (1, 0, 1)
    assert counts.reasons == {"error": 1}, "only the API's failure is left in the reason list"
    assert counts.last_reason == "error"


def test_a_local_failure_is_not_counted_as_an_ask_it_was_not_given() -> None:
    """The ordinary switch: the local engine was asked and did not answer, so nothing is a skip."""
    api = ApiLeg("api")
    local, stats = Leg("local", error=TransientInferenceError("local is down")), SwitchStats()
    router = _router(api, local, _view(strictness=0), stats=stats)
    answer = _run(router)
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    counts = stats.snapshot()
    assert (counts.switched, counts.not_asked) == (1, 0)


def test_a_skipped_local_leg_is_counted_at_the_api_first_end_too() -> None:
    """The count is not a share of ``switched``: at 100 the API answers first and it still rises."""
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    router = _router(api, local, _view(strictness=99, room=8192), stats=stats)
    answer = _run(router, _with_text(4 * 262_144))
    assert (answer.provenance.adapter, local.seen) == ("api", [])
    counts = stats.snapshot()
    assert (counts.first_api, counts.answered_api, counts.switched) == (1, 1, 0)
    assert counts.not_asked == 1, "the local leg was skipped although the API was first anyway"


def test_a_text_file_within_the_budget_still_reaches_the_local_engine() -> None:
    """The filter is the budget, not the file: 4 KiB is shown whole, so local still answers."""
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    router = _router(api, local, _view(strictness=0, room=8192), stats=stats)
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
    router = _router(api, local, _view(strictness=0, room=60_000))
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
    router = _router(api, local, _view(strictness=0, room=8192), peer=lambda: None)
    answer = _run(router, _with_text(4 * 262_144))
    assert (answer.provenance.adapter, answer.text) == ("local", "from local")
    assert api.seen == []


def test_a_text_file_past_the_budget_is_not_drawn_into_a_shadow() -> None:
    """The pair would ask local the same frozen request, so its half would be about a note (R13)."""
    api, local, sink = ApiLeg("api"), Leg("local"), Sink()
    router = _router(api, local, _view(room=8192, shadow=True), shadow=sink)
    answer = _run(router, _with_text(4 * 262_144))
    assert (answer.provenance.adapter, answer.text) == ("api", "from api")
    assert sink.skips == [SHADOW_SKIP_TEXT_DROPPED]
    assert local.seen == []


def test_a_failure_after_the_drop_does_not_put_the_local_engine_back() -> None:
    """Removing local is the window's own decision: the other target gets its one try (§20 R07).

    The rejected question is not revived, so a dropped ask whose API answers with an outage fails
    with that outage rather than being handed to the engine that would be reading a note.
    """
    api, local = Leg("api", error=TransientInferenceError("down")), Leg("local")
    router = _router(api, local, _view(strictness=0, room=8192))
    with pytest.raises(TransientInferenceError):
        _run(router, _with_text(4 * 262_144))
    assert local.seen == []
