"""The owner's expanded local scope, API-only end and longer wait (#773, ADR-0052)."""

from dataclasses import replace
from datetime import timedelta

import pytest

from ppma.hyper_agent.adapters.agents.local_router import LocalRouterAgent
from ppma.hyper_agent.adapters.agents.switch_stats import SwitchStats
from ppma.hyper_agent.ports import (
    AnswerShapeError,
    AskAnswer,
    AskRequest,
    BudgetExhaustedError,
    TransientInferenceError,
    Usage,
)
from ppma.hyper_agent.ports.settings import RoutingSettings, RoutingView
from tests.hyper_agent.adapters.agents.test_local_router import (
    NOW,
    ApiLeg,
    Clock,
    Leg,
    Spends,
    _ask,
    _router,
    _run,
    _view,
)


@pytest.mark.parametrize(
    "task",
    [
        "ingest.gate",
        "ingest.extract",
        "ingest.intake",
        "command.decide",
    ],
)
def test_qualified_background_asks_can_use_the_local_engine(task: str) -> None:
    api, local, stats = ApiLeg("api"), Leg("local"), SwitchStats()
    router = _router(api, local, _view(enabled=True, window=32768), stats=stats)
    answer = _run(router, replace(_ask(), task=task))
    assert answer.provenance.adapter == "local"
    assert not api.seen
    assert stats.snapshot().answered_local == 1


def test_api_only_never_calls_local_on_an_api_failure() -> None:
    # SW05/§8.3.1: with the switch off, an API failure is answered by the API's own error. The
    # local engine is attached and ready, and is still not a rescue — and with no comparison in
    # either state (§8.3.4) there is no sample this branch could have collected instead.
    api, local = Leg("api", error=TransientInferenceError("offline")), Leg("local")
    router = _router(api, local, _view(enabled=False))
    with pytest.raises(TransientInferenceError, match="offline"):
        _run(router)
    assert not local.seen


def test_interactive_replies_can_wait_up_to_120_seconds() -> None:
    assert RoutingSettings().interactive_deadline_seconds == 120
    assert RoutingSettings(interactive_deadline_seconds=120).interactive_deadline_seconds == 120


def test_background_asks_keep_their_own_longer_budget() -> None:
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(enabled=True, window=32768))
    request = replace(_ask(), task="ingest.extract")
    request = replace(request, budget=replace(request.budget, max_seconds=240))
    _run(router, request)
    assert len(local.seen) == 1
    assert local.seen[0].budget.max_seconds is not None
    assert local.seen[0].budget.max_seconds > 15
    assert local.seen[0].deadline is not None
    assert (local.seen[0].deadline - NOW).total_seconds() > 120


def test_a_local_reply_over_15_seconds_finishes_without_an_api_attempt() -> None:
    clock = Clock()
    api = ApiLeg("api")
    local = Spends("local", clock=clock, seconds=20)
    router = _router(api, local, _view(enabled=True, seconds=120), clock=clock)
    answer = _run(router)
    assert answer.provenance.adapter == "local"
    assert not api.seen
    # §8.3.3: the interactive wait is the owner's 120 s less the reserve, not the old 90 s slice.
    assert local.seen[0].deadline == NOW + timedelta(seconds=120 - 5)


def test_api_only_does_not_even_resolve_a_local_target() -> None:
    def forbidden() -> None:
        pytest.fail("API-only resolved a local target")

    router = LocalRouterAgent(Leg("api"), forbidden, state=lambda: _view(enabled=False))
    assert _run(router).provenance.adapter == "api"


def test_a_switch_that_moves_before_a_leg_starts_sends_the_ask_to_the_api() -> None:
    """SW08/§8.3.1: the switch is read again before a chosen leg is asked, not only when planned.

    The owner can turn the switch off while an ask is in flight, and the plan built at the ask's
    start then names a leg the owner has already taken away. Reading the saved state once per ask
    would run the local model anyway, so the loop re-reads it immediately before asking the local
    leg and refuses there (``local_router.py`` raises ``LocalRoutingDisabled``, which is switchable:
    the ask moves on rather than dying). The dial's old API-first position made this reachable
    through a failed API ask, and the earlier fixture asserted the refusal as an exception because
    local was the *last* leg there; with the two-state switch local is first, so the refusal has a
    leg behind it and §8.3.1's "an unstarted request re-reads the switch and goes to the API" is
    what can be pinned.
    """
    reads = {"n": 0}

    def state() -> RoutingView:
        reads["n"] += 1
        # Planned local-first, then the switch is off by the time the leg is about to start.
        return _view(enabled=reads["n"] <= 1)

    api, local = Leg("api"), Leg("local")
    router = LocalRouterAgent(api, lambda: local, state=state, clock=Clock())
    answer = _run(router)
    assert local.seen == [], "the local leg never started after the owner turned it off"
    assert answer.provenance.adapter == "api", "the unstarted request went to the API instead"
    assert len(api.seen) == 1, "and it was asked once"
    assert reads["n"] == 2, "the guard read the state again rather than trusting the plan"


def test_remaining_shape_failure_uses_one_backup_and_retains_reported_usage() -> None:
    failed = AnswerShapeError("two invalid JSON replies")
    failed.calls = 2
    failed.usage = Usage(input_tokens=20, output_tokens=10, cache_read_tokens=5)
    api, local = Leg("api"), Leg("local", error=failed)
    answer = _run(_router(api, local, _view(enabled=True)))
    assert answer.provenance.adapter == "api"
    assert answer.calls == 3
    assert (answer.usage.input_tokens, answer.usage.output_tokens) == (21, 11)
    assert (len(local.seen), len(api.seen)) == (1, 1)


def test_a_backup_budget_refusal_preserves_the_first_legs_reported_spend() -> None:
    malformed = AnswerShapeError("two invalid replies")
    malformed.calls = 2
    malformed.usage = Usage(input_tokens=20, output_tokens=10)
    refused = BudgetExhaustedError("hard budget refused before backup send")
    refused.calls = 0
    with pytest.raises(BudgetExhaustedError) as caught:
        _run(_router(Leg("api", error=refused), Leg("local", error=malformed), _view(enabled=True)))
    assert caught.value.calls == 2
    assert caught.value.usage == malformed.usage


def test_a_direct_answer_keeps_known_cost_and_cache_counters() -> None:
    expected = Usage(input_tokens=8, output_tokens=2, cost_known=True, cache_read_tokens=4)

    class KnownUsage(Leg):
        async def ask(self, request: AskRequest) -> AskAnswer:
            return replace(await super().ask(request), usage=expected)

    answer = _run(_router(Leg("api"), KnownUsage("local"), _view(enabled=True)))
    assert answer.usage == expected


@pytest.mark.parametrize("window", [4096, 8192])
def test_background_window_admission_keeps_output_room(window: int) -> None:
    api, local = Leg("api"), Leg("local")
    request = replace(_ask(), task="ingest.extract", question="x" * 20_000)
    answer = _run(_router(api, local, _view(enabled=True, window=window)), request)
    assert answer.provenance.adapter == "api"
    assert not local.seen


def test_an_unknown_window_makes_no_room_claim_either_way() -> None:
    """#2113: "nobody told me the window" is not "the window is 4K", for a background ask too.

    The old rule refused every background ask whose room was unknown, which on Windows was every
    ask, so the local-first switch could never serve background work there. An unknown window now
    claims nothing: no size limit on the prompt, and no refusal on the strength of a number nobody
    measured. The foreground ``window=4096`` case above still refuses the same ask, so this is the
    absence of a claim rather than the absence of the check.
    """
    api, local = Leg("api"), Leg("local")
    request = replace(_ask(), task="ingest.extract", question="x" * 20_000)
    answer = _run(_router(api, local, _view(enabled=True, window=None)), request)
    assert answer.provenance.adapter == "local"
    assert not api.seen


def test_background_without_an_admissible_local_or_api_preserves_the_failure() -> None:
    local = Leg("local")
    router = LocalRouterAgent(
        Leg("unused"),
        lambda: local,
        api_peer=lambda: None,
        state=lambda: _view(enabled=True, window=4096),
        clock=Clock(),
    )
    with pytest.raises(BudgetExhaustedError) as caught:
        _run(router, replace(_ask(), task="ingest.extract"))
    assert caught.value.calls == 0
    assert not local.seen


def test_background_without_an_explicit_budget_uses_the_deployment_limit() -> None:
    api, local = Leg("api"), Leg("local")
    router = LocalRouterAgent(
        api,
        lambda: local,
        state=lambda: _view(enabled=True, window=32768, background=300),
        clock=Clock(),
    )
    request = replace(_ask(), task="ingest.extract")
    request = replace(request, budget=replace(request.budget, max_seconds=None))
    _run(router, request)
    assert local.seen[0].deadline == NOW + timedelta(seconds=300 - 5)
    # The limit reaches the physical client too, so the engine's own default cannot cut it short.
    assert local.seen[0].budget.max_seconds == pytest.approx(295.0)


@pytest.mark.parametrize(
    "task",
    [
        "command.exit_check",
        "ingest.jurisdiction",
        "ingest.burst_jurisdiction",
        "ingest.trim",
        "mission.run",
    ],
)
def test_tasks_without_sufficient_context_quality_evidence_keep_the_original_chain(
    task: str,
) -> None:
    api, local = Leg("api"), Leg("local")
    answer = _run(
        _router(api, local, _view(enabled=True, window=32768)), replace(_ask(), task=task)
    )
    assert answer.provenance.adapter == "api"
    assert not local.seen


def test_an_unqualified_core_task_is_counted_in_the_real_api_share() -> None:
    api, local, stats = Leg("api"), Leg("local"), SwitchStats()
    router = _router(api, local, _view(enabled=True, window=40960), stats=stats)
    answer = _run(router, replace(_ask(), task="ingest.jurisdiction"))
    assert answer.provenance.adapter == "api"
    assert not local.seen
    assert stats.snapshot().asks == 1
    assert stats.snapshot().answered_api == 1
    assert stats.snapshot().reasons == {"not-qualified": 1}
    # The local engine was never a candidate for this task, so nothing switched and nothing was
    # first aimed at it: the counters describe an API ask, not a routing decision (#2082).
    assert stats.snapshot().first_local == 0
    assert stats.snapshot().switched == 0


def test_the_local_background_wait_is_explicit_and_cannot_extend_a_caller_bound() -> None:
    view = _view(enabled=True, seconds=120, window=40960)
    view = view.model_copy(
        update={
            "settings": view.settings.model_copy(update={"local_background_deadline_seconds": 300})
        }
    )
    api, local = Leg("api"), Leg("local")
    request = replace(
        _ask(), task="command.decide", budget=replace(_ask().budget, max_seconds=None)
    )
    _run(_router(api, local, view), request)
    # §8.3.3: 300 s background wait, less the reserve, and the engine hears the same figure.
    assert local.seen[0].budget.max_seconds == pytest.approx(295.0)
    assert local.seen[0].deadline == NOW + timedelta(seconds=295)
    limited = replace(request, deadline=NOW + timedelta(seconds=60))
    _run(_router(api, local, view), limited)
    assert limited.deadline is not None
    assert local.seen[1].deadline == NOW + timedelta(seconds=55)
    # #2124: the slice reaches the transport even when only the caller's instant was set, so the
    # bound and the router's own slice are one number by construction instead of two that agree.
    assert local.seen[1].budget.max_seconds == pytest.approx(55.0)
    _run(_router(api, local, view), _ask())
    # An interactive ask still uses the interactive wait, whatever the background one says.
    assert local.seen[2].deadline == NOW + timedelta(seconds=120 - 5)
