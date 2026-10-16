"""Unit tests for the commit-observation hook wired into ``epistemic.commit`` (PPMA#54)."""

from datetime import UTC, datetime

import pytest

from ppma.core.commit import Committer
from ppma.core.decisions import ActivationDecision, DecisionKind, Delta
from ppma.core.observations import LedgerObserved, Observation, StateObserved
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid


def _inbound(space: str = "s") -> Message:
    return Message(
        id=new_ulid(),
        kind=Kind.EVENT,
        type="notes.thing_happened",
        space=space,
        source=Source(app="notes", app_version="1.0.0"),
        occurred_at=datetime.now(UTC),
        payload={"x": 1},
    )


def _committer(seen: list[Observation]) -> Committer:
    return Committer(InMemoryEventLedger(), InMemoryStateStore(), observe=seen.append)


@pytest.mark.anyio
async def test_new_inbound_is_observed_once_and_a_duplicate_not_again() -> None:
    seen: list[Observation] = []
    committer = _committer(seen)
    message = _inbound()

    await committer.record_inbound(message)
    await committer.record_inbound(message)

    # The space's recovery marker is a system-space commit; the event is observed once.
    appended = [item for item in seen if isinstance(item, LedgerObserved)]
    assert len(appended) == 1
    observed = appended[0]
    assert isinstance(observed, LedgerObserved)
    assert observed.entry.message.id == message.id


@pytest.mark.anyio
async def test_every_state_commit_is_observed_with_its_changes() -> None:
    seen: list[Observation] = []
    committer = _committer(seen)
    decision = ActivationDecision(
        decision_id=new_ulid(),
        kind=DecisionKind.UPDATE_STATE,
        rationale="remember",
        deltas=(
            Delta(
                key="memory/about_me/statements/s1",
                value={"text": "x", "origin": "user", "confidence": 1.0, "editable": True},
            ),
        ),
    )

    await committer.apply("s", decision, trigger="m1")

    states = [o for o in seen if isinstance(o, StateObserved)]
    assert len(states) == 1
    assert states[0].space == "s"
    assert states[0].decision_id == decision.decision_id
    keys = {change.key for change in states[0].changes}
    assert "memory/about_me/statements/s1" in keys
    assert "memory/about_me/meta" in keys
    assert f"decisions/{decision.decision_id}" in keys


@pytest.mark.anyio
async def test_commands_and_projection_events_are_observed_as_ledger_appends() -> None:
    seen: list[Observation] = []
    committer = _committer(seen)
    decision = ActivationDecision(
        decision_id=new_ulid(),
        kind=DecisionKind.UPDATE_STATE,
        rationale="remember",
        deltas=(
            Delta(
                key="memory/about_me/statements/s1",
                value={"text": "x", "origin": "user", "confidence": 1.0, "editable": True},
            ),
        ),
    )

    await committer.apply("s", decision, trigger="m1")

    appended = [o.entry.message.type for o in seen if isinstance(o, LedgerObserved)]
    assert appended == ["ppma.memory_updated"]


@pytest.mark.anyio
async def test_reapplying_decision_does_not_duplicate_command_observation() -> None:
    from ppma.core.decisions import CommandDraft

    seen: list[Observation] = []
    committer = _committer(seen)
    decision = ActivationDecision(
        decision_id=new_ulid(),
        kind=DecisionKind.ISSUE_COMMAND,
        rationale="notify",
        commands=(
            CommandDraft(
                type="ui.notify",
                target="notes",
                args={},
                rationale="why",
                confidence=0.9,
                calibrated=False,
                expires_at=datetime(2027, 1, 1, tzinfo=UTC),
            ),
        ),
    )
    await committer.apply("s", decision, trigger="m1", confidences=(0.5,))
    await committer.apply("s", decision, trigger="m1", confidences=(0.5,))
    commands = [
        o for o in seen if isinstance(o, LedgerObserved) and o.entry.message.kind is Kind.COMMAND
    ]
    assert len(commands) == 1
