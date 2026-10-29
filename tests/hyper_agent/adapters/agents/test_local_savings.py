"""Only a direct live local answer can estimate an API call avoided (#773)."""

from __future__ import annotations

from dataclasses import replace

import pytest

from ppma.hyper_agent.adapters.agents.switch_stats import SwitchStats
from ppma.hyper_agent.ports.ask import AskAnswer, AskRequest
from ppma.hyper_agent.ports.errors import TransientInferenceError
from ppma.hyper_agent.ports.types import Usage
from tests.hyper_agent.adapters.agents.test_local_router import Leg, _router, _run, _view


class PricedLocal(Leg):
    """A local answer with reported tokens, or an explicitly unknown/replayed total."""

    def __init__(self, *, calls: int = 1, tokens: int = 120, replay: bool = False) -> None:
        super().__init__("local")
        self.calls = calls
        self.tokens = tokens
        self.replay = replay

    async def ask(self, request: AskRequest) -> AskAnswer:
        answer = await super().ask(request)
        return replace(
            answer,
            calls=self.calls,
            usage=Usage(input_tokens=self.tokens, output_tokens=30 if self.tokens else 0),
            provenance=replace(
                answer.provenance, adapter="replay:local" if self.replay else "local"
            ),
        )


def test_direct_local_answers_count_once_using_reported_tokens() -> None:
    stats = SwitchStats()
    api = Leg("api")
    router = _router(api, PricedLocal(), _view(enabled=True), stats=stats)
    _run(router)
    _run(router)
    assert not api.seen
    counts = stats.savings()
    assert counts["estimated_api_tokens_saved"] == 300
    assert counts["local_only_answers"] == 2
    assert counts["unestimated_answers"] == 0
    assert SwitchStats().savings()["estimated_api_tokens_saved"] == 0


def test_a_cli_main_is_not_an_api_savings_baseline() -> None:
    """api_ready also names CLI/A2A main; only an actual HTTP API peer supplies a baseline."""
    stats = SwitchStats()
    router = _router(Leg("cli"), PricedLocal(), _view(enabled=True), stats=stats, peer=lambda: None)
    _run(router)
    assert stats.savings()["local_only_answers"] == 0


@pytest.mark.parametrize("scenario", ["local-failed", "off", "no-api"])
def test_no_savings_for_api_sends_or_absent_api_baseline(scenario: str) -> None:
    """No estimate unless a local answer replaced an API one that never happened.

    The dial's api-first and api-failed scenarios are gone with it: with two states the API is never
    the first target while the switch is on (§8.3.1), so "the API answered although local was
    healthy" is not a case to have a number for. What remains is the API answering because the
    switch is off, because there is no API baseline to have saved against, or because local failed.
    """
    stats = SwitchStats()
    api = Leg("api")
    local = (
        Leg("local", error=TransientInferenceError("broken"))
        if scenario == "local-failed"
        else PricedLocal()
    )
    view = _view(
        enabled=scenario != "off",
        api_ready=scenario != "no-api",
    )
    _run(_router(api, local, view, stats=stats))
    assert stats.savings()["estimated_api_tokens_saved"] == 0
    assert stats.savings()["local_only_answers"] == 0


@pytest.mark.parametrize(
    ("calls", "tokens", "replay", "unestimated"),
    [(2, 120, False, 1), (1, 0, False, 1), (1, 120, True, 0)],
)
def test_repair_unknown_usage_and_replay_never_inflate_the_estimate(
    calls: int, tokens: int, replay: bool, unestimated: int
) -> None:
    stats = SwitchStats()
    local = PricedLocal(calls=calls, tokens=tokens, replay=replay)
    _run(_router(Leg("api"), local, _view(enabled=True), stats=stats))
    counts = stats.savings()
    assert counts["estimated_api_tokens_saved"] == 0
    assert counts["unestimated_answers"] == unestimated
