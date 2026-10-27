"""A deliberately broken in-test ``Agent`` that every conformance check must reject.

The kit only has value if it bites. ``BrokenAgent`` breaks every rule at once: it reports
``calibrated=True``, sets both ``text`` and ``json``, and raises a bare ``TimeoutError`` instead of
a ``TransientInferenceError``. Each relevant check must raise ``AssertionError`` on it.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

import pytest

from ppma.hyper_agent.ports import (
    AskAnswer,
    AskRequest,
    ModelProvenance,
    NotClearedError,
    Usage,
)
from tests.hyper_agent.conformance.factories import fake_agent_factory
from tests.hyper_agent.conformance.kit import (
    AgentConformance,
    EngineBehaviour,
    EngineScript,
    ScriptedAgentFactory,
    check_abstain,
    check_budget,
    check_budget_exhausted,
    check_cut_off,
    check_failure_classes,
    check_honesty,
    check_json_shape,
    check_no_own_retry,
    check_one_reask,
    check_options_shape,
    check_text_shape,
    check_trust,
)

FIXED_TIME = datetime(2026, 10, 16, 8, 0, 0, tzinfo=UTC)


class BrokenAgent:
    """An adapter that violates every ``ask``-port rule the kit checks."""

    def __init__(self, script: EngineScript) -> None:
        self._script = script

    @property
    def name(self) -> str:
        return "broken"

    async def ask(self, request: AskRequest) -> AskAnswer:
        if self._script.behaviour in (EngineBehaviour.TIMEOUT, EngineBehaviour.SLOW):
            raise TimeoutError("bare, not a TransientInferenceError")
        return AskAnswer(
            text="both text and json are set",
            json={"verdict": "digest"},
            options={"attend": 1.0, "ignore": 0.0},
            calibrated=True,
            provenance=ModelProvenance(adapter="broken", model=None, at=FIXED_TIME),
            usage=Usage(),
            calls=1,
        )


def _broken_factory(script: EngineScript) -> BrokenAgent:
    return BrokenAgent(script)


def test_broken_factory_satisfies_the_protocol() -> None:
    """The broken factory is a valid ``ScriptedAgentFactory`` (so the checks really run)."""
    factory: ScriptedAgentFactory = _broken_factory
    assert factory(EngineScript.ok_json({})).name == "broken"


@pytest.mark.parametrize(
    "check",
    [
        check_abstain,
        check_json_shape,
        check_text_shape,
        check_options_shape,
        check_one_reask,
        check_failure_classes,
        check_honesty,
        check_budget,
        check_budget_exhausted,
        check_no_own_retry,
        check_cut_off,
    ],
    ids=[
        "abstain",
        "json_shape",
        "text_shape",
        "options_shape",
        "one_reask",
        "failure_classes",
        "honesty",
        "budget",
        "budget_exhausted",
        "no_own_retry",
        "cut_off",
    ],
)
def test_broken_agent_fails_the_check(check: Callable[[ScriptedAgentFactory], None]) -> None:
    """Every check rejects the broken adapter (proving the kit bites)."""
    with pytest.raises(AssertionError):
        check(_broken_factory)


def test_honesty_rejects_a_wrapper_mark_the_answer_does_not_carry() -> None:
    """A wrapper states its marks; the check verifies them instead of trusting them.

    The adapter here is otherwise honest (``FakeAgent``), and the marks are what is wrong, so the
    failure must be the mark comparison: on ``BrokenAgent`` the earlier calibration assertion
    would be satisfied first and this test would prove nothing about ``expected_marks``.
    """
    with pytest.raises(AssertionError, match=r"provenance\.adapter="):
        check_honesty(fake_agent_factory, expected_marks=("record:fake", "replay:fake"))


class StampRefusingAgent:
    """A factory that refuses any labelled request, even one the owner has cleared.

    R8 says labelling alone never changes an answer (ADR-0033): only the trust boundary may
    refuse. An adapter that refuses on the label is a broken adapter for that rule.
    """

    def __init__(self, script: EngineScript) -> None:
        self._script = script

    @property
    def name(self) -> str:
        return "stamp-refusing"

    async def ask(self, request: AskRequest) -> AskAnswer:
        if request.sensitivity:
            raise NotClearedError(
                "refused because the request carries a label",
                engine=self.name,
                level="cloud",
                missing=request.sensitivity,
                task=request.task,
            )
        return await fake_agent_factory(self._script).ask(request)


def test_trust_check_rejects_an_adapter_that_refuses_every_labelled_request() -> None:
    """R8 must bite on over-refusal, not only on a leaked or mislabelled answer."""
    with pytest.raises(AssertionError, match="trust: a stamped request was refused"):
        check_trust(StampRefusingAgent)


def test_agent_conformance_base_is_not_collected() -> None:
    """The base class is imported for subclassing only; pytest must not collect it."""
    assert not AgentConformance.__name__.startswith("Test")
