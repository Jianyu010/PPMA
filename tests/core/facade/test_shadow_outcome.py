"""A command outcome reaches the shadow record of the question that led to it (#160)."""

from collections.abc import Mapping
from typing import Any

import pytest

from ppma.core.facade.events import note_outcome
from ppma_contracts.standard import CommandOutcomePayload, OutcomePath, OutcomeStatus

DECISION = "01J0000000000000000000DC01"
COMMAND = "cmnd0001"


class _Join:
    """An ``OutcomeJoin`` that remembers what it was told, and can fail."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail = fail

    async def __call__(self, decision_id: str, outcome: Mapping[str, Any]) -> int:
        """Record the join, or fail."""
        if self.fail:
            raise RuntimeError("the shadow store is down")
        self.calls.append((decision_id, dict(outcome)))
        return 1


def _payload(status: OutcomeStatus = OutcomeStatus.EXECUTED) -> CommandOutcomePayload:
    return CommandOutcomePayload(status=status, path=OutcomePath.ASKED)


@pytest.mark.anyio
async def test_the_outcome_joins_by_the_decision_that_issued_the_command() -> None:
    join = _Join()
    await note_outcome(join, {"decision_id": DECISION, "command_id": COMMAND}, COMMAND, _payload())
    assert join.calls == [
        (
            DECISION,
            {"command": COMMAND, "status": "executed", "path": "asked"},
        )
    ], "the shadow of that decision's question joins the outcome by its name"


@pytest.mark.anyio
async def test_a_failing_joiner_never_fails_the_outcome() -> None:
    join = _Join(fail=True)
    await note_outcome(join, {"decision_id": DECISION}, COMMAND, _payload())


@pytest.mark.anyio
async def test_nothing_is_joined_without_a_joiner_a_command_or_a_decision() -> None:
    join = _Join()
    await note_outcome(None, {"decision_id": DECISION}, COMMAND, _payload())
    # No command record, or one from a Core that wrote none: nothing names the decision.
    await note_outcome(join, None, COMMAND, _payload())
    await note_outcome(join, {"command_id": COMMAND}, COMMAND, _payload())
    await note_outcome(join, {"decision_id": None}, COMMAND, _payload())
    assert join.calls == []
