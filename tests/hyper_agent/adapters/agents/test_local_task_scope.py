"""The owner's expanded local scope, API-only end and longer wait (#773, ADR-0049)."""

from dataclasses import replace
from datetime import timedelta

import pytest

from ppma.hyper_agent.adapters.agents.local_policy import LocalRoutingDisabled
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
from ppma.hyper_agent.ports.settings import RoutingSettings
from tests.hyper_agent.adapters.agents.test_local_router import (
    NOW,
    ApiLeg,
    Clock,
    Leg,
    Sink,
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
    router = _router(api, local, _view(strictness=0, window=32768), stats=stats)
    answer = _run(router, replace(_ask(), task=task))
    assert answer.provenance.adapter == "local"
    assert not api.seen
    assert stats.snapshot().answered_local == 1


def test_api_only_never_calls_local_or_collects_shadow_on_an_api_failure() -> None:
    api, local, sink = Leg("api", error=TransientInferenceError("offline")), Leg("local"), Sink()
    router = _router(api, local, _view(strictness=100, shadow=True), shadow=sink)
    with pytest.raises(TransientInferenceError, match="offline"):
        _run(router)
    assert not local.seen
    assert not sink.offers


def test_interactive_replies_can_wait_up_to_120_seconds() -> None:
    assert RoutingSettings().interactive_deadline_seconds == 120
    assert RoutingSettings(interactive_deadline_seconds=120).interactive_deadline_seconds == 120


def test_background_asks_keep_their_own_longer_budget() -> None:
    api, local = ApiLeg("api"), Leg("local")
    router = _router(api, local, _view(strictness=0, window=32768))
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
    router = _router(api, local, _view(strictness=0, seconds=120), clock=clock)
    answer = _run(router)
    assert answer.provenance.adapter == "local"
    assert not api.seen
    assert local.seen[0].deadline is not None
    assert (local.seen[0].deadline - NOW).total_seconds() == 90


def test_api_only_does_not_even_resolve_a_local_target() -> None:
    def forbidden() -> None:
        pytest.fail("API-only resolved a local target")

    router = LocalRouterAgent(Leg("api"), forbidden, state=lambda: _view(strictness=100))
    assert _run(router).provenance.adapter == "api"


def test_a_mode_change_revokes_a_not_yet_started_fallback() -> None:
    state = {"view": _view(strictness=99)}

    class SwitchMode(Leg):
        async def ask(self, request: AskRequest) -> AskAnswer:
            state["view"] = _view(strictness=100)
            return await super().ask(request)

    api, local = SwitchMode("api", error=TransientInferenceError("offline")), Leg("local")
    router = LocalRouterAgent(api, lambda: local, state=lambda: state["view"], clock=Clock())
    with pytest.raises(LocalRoutingDisabled):
        _run(router)
    assert not local.seen


def test_remaining_shape_failure_uses_one_backup_and_retains_reported_usage() -> None:
    failed = AnswerShapeError("two invalid JSON replies")
    failed.calls = 2
    failed.usage = Usage(input_tokens=20, output_tokens=10, cache_read_tokens=5)
    api, local = Leg("api"), Leg("local", error=failed)
    answer = _run(_router(api, local, _view(strictness=0)))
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
        _run(_router(Leg("api", error=refused), Leg("local", error=malformed), _view(strictness=0)))
    assert caught.value.calls == 2
    assert caught.value.usage == malformed.usage


def test_a_direct_answer_keeps_known_cost_and_cache_counters() -> None:
    expected = Usage(input_tokens=8, output_tokens=2, cost_known=True, cache_read_tokens=4)

    class KnownUsage(Leg):
        async def ask(self, request: AskRequest) -> AskAnswer:
            return replace(await super().ask(request), usage=expected)

    answer = _run(_router(Leg("api"), KnownUsage("local"), _view(strictness=0)))
    assert answer.usage == expected


@pytest.mark.parametrize("window", [None, 4096, 8192])
def test_background_window_admission_keeps_output_room(window: int | None) -> None:
    api, local = Leg("api"), Leg("local")
    request = replace(_ask(), task="ingest.extract", question="x" * 20_000)
    answer = _run(_router(api, local, _view(strictness=0, window=window)), request)
    assert answer.provenance.adapter == "api"
    assert not local.seen


def test_background_without_an_admissible_local_or_api_preserves_the_failure() -> None:
    local = Leg("local")
    router = LocalRouterAgent(
        Leg("unused"),
        lambda: local,
        api_peer=lambda: None,
        state=lambda: _view(strictness=0, window=4096),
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
        state=lambda: _view(strictness=0, window=32768),
        clock=Clock(),
        ask_seconds=300,
    )
    request = replace(_ask(), task="ingest.extract")
    request = replace(request, budget=replace(request.budget, max_seconds=None))
    _run(router, request)
    assert local.seen[0].deadline is not None
    assert (local.seen[0].deadline - NOW).total_seconds() > 240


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
        _router(api, local, _view(strictness=0, window=32768)), replace(_ask(), task=task)
    )
    assert answer.provenance.adapter == "api"
    assert not local.seen


def test_an_unqualified_core_task_is_counted_in_the_real_api_share() -> None:
    api, local, stats = Leg("api"), Leg("local"), SwitchStats()
    router = _router(api, local, _view(strictness=0, window=40960), stats=stats)
    answer = _run(router, replace(_ask(), task="ingest.jurisdiction"))
    assert answer.provenance.adapter == "api"
    assert not local.seen
    assert stats.snapshot().asks == 1
    assert stats.snapshot().answered_api == 1
    assert stats.snapshot().reasons == {"not-qualified": 1}


def test_the_local_background_wait_is_explicit_and_cannot_extend_a_caller_bound() -> None:
    view = _view(strictness=0, seconds=120, window=40960)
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
    assert local.seen[0].budget.max_seconds == 270
    assert local.seen[0].deadline is not None
    assert (local.seen[0].deadline - NOW).total_seconds() == 270
    limited = replace(request, deadline=NOW + timedelta(seconds=60))
    _run(_router(api, local, view), limited)
    assert local.seen[1].deadline is not None
    assert limited.deadline is not None
    assert local.seen[1].deadline <= limited.deadline
    _run(_router(api, local, view), _ask())
    assert local.seen[2].deadline is not None
    assert (local.seen[2].deadline - NOW).total_seconds() == 90
