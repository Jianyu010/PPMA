"""Tests for ``ppma.hyper_agent.adapters.models.gate.AttendGate`` (PPMA#167)."""

import asyncio
from datetime import UTC, datetime

from ppma.hyper_agent.adapters.models.gate import AttendGate
from ppma.hyper_agent.ports import DecideRequest

FIXED_TIME = datetime(2026, 10, 13, 6, 0, 0, tzinfo=UTC)


def test_attends_when_offered() -> None:
    gate = AttendGate(clock=lambda: FIXED_TIME)

    decision = asyncio.run(
        gate.decide(DecideRequest("s", "q", ("ignore", "attend"), "runtime.triage"))
    )

    assert decision.value == "attend"
    assert decision.probabilities == {"ignore": 0.0, "attend": 1.0}
    assert decision.calibrated is False
    assert decision.provenance.adapter == "gate:attend-all"
    assert decision.provenance.model == "none"
    assert decision.provenance.at == FIXED_TIME


def test_falls_back_to_the_first_option_without_attend() -> None:
    gate = AttendGate(clock=lambda: FIXED_TIME)

    decision = asyncio.run(gate.decide(DecideRequest("s", "q", ("a", "b"), "surface.command")))

    assert decision.value == "a"
    assert decision.probabilities == {"a": 1.0, "b": 0.0}
