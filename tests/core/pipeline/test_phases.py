"""Intake and action phases over committed state, with the built-in demo inference."""

from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.core.pipeline import Pipeline
from ppma.core.triggers import BACKGROUND, EventTrigger
from ppma.hyper_agent.adapters.models.demo import DemoInference
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance, StateRecord
from ppma.storage.ports.write import StateChange
from ppma_contracts.envelope import Kind, Message, Source

NOW = datetime(2026, 10, 13, 6, tzinfo=UTC)
PROVENANCE = CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW)


def message(type_: str, payload: dict[str, Any], *, app: str = "megaentrance") -> Message:
    return Message(
        id="01JZ0000000000000000000001",
        kind=Kind.EVENT,
        type=type_,
        space="demo",
        source=Source(app=app, app_version="0.1.0"),
        occurred_at=NOW,
        payload=payload,
    )


class RacingState(InMemoryStateStore):
    """A store where another writer commits while intake reads the space's records."""

    def __init__(self) -> None:
        super().__init__(clock=lambda: NOW)
        self.raced = False

    async def list(self, space: str, *, prefix: str = "") -> Sequence[StateRecord]:
        records = await super().list(space, prefix=prefix)
        if space == "demo" and not self.raced:
            self.raced = True
            await self.commit("demo", (StateChange(key="other/write", value={}),), PROVENANCE)
        return records


def pipeline(state: InMemoryStateStore) -> Pipeline:
    inference = DemoInference(clock=lambda: NOW)
    return Pipeline(state, inference, inference, inference, clock=lambda: NOW)


@pytest.mark.anyio
async def test_intake_expects_the_version_it_read_before_building_context() -> None:
    state = RacingState()
    trigger = EventTrigger("demo", 1, message("user.request", {"text": "track this"}))
    decision = await pipeline(state).run(trigger, BACKGROUND)
    assert state.raced
    assert decision is not None
    # The context missed the concurrent write, so the proposal must be stale against it.
    assert decision.expected_version == 0
