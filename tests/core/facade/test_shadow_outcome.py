"""A command outcome reaches the shadow record of the question that led to it (#160)."""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.core.commander.work import WorkRecord
from ppma.core.facade.events import note_outcome
from ppma_contracts.standard import CommandOutcomePayload, OutcomePath, OutcomeStatus

DECISION = "01J0000000000000000000DC01"
EVENT = "01J0000000000000000000EV01"
OTHER_EVENT = "01J0000000000000000000EV02"
ENTRY = "s1"
COMMAND = "cmnd0001"
NOW = datetime(2026, 10, 28, 12, 0, tzinfo=UTC)


class _Join:
    """An ``OutcomeJoin`` that remembers what it was told, and can fail."""

    def __init__(self, *, fail: bool = False) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.fail = fail

    async def __call__(self, name: str, outcome: Mapping[str, Any]) -> int:
        """Record the join, or fail."""
        if self.fail:
            raise RuntimeError("the shadow store is down")
        self.calls.append((name, dict(outcome)))
        return 1


def _payload(status: OutcomeStatus = OutcomeStatus.EXECUTED) -> CommandOutcomePayload:
    return CommandOutcomePayload(status=status, path=OutcomePath.ASKED)


def _work(**overrides: Any) -> WorkRecord:
    """The command's work record as the Core stores it (``commander/work.py``)."""
    values: dict[str, Any] = {
        "kind": "command",
        "id": COMMAND,
        "issued_at": NOW,
        "decision_id": DECISION,
        "event_ids": (EVENT, OTHER_EVENT),
        "about": (ENTRY,),
    }
    values.update(overrides)
    return WorkRecord(**values)


@pytest.mark.anyio
async def test_the_outcome_is_offered_under_every_name_its_questions_carry() -> None:
    join = _Join()
    await note_outcome(join, _work(), COMMAND, _payload())
    assert join.calls == [
        (COMMAND, {"command": COMMAND, "status": "executed", "path": "asked"}),
        (DECISION, {"command": COMMAND, "status": "executed", "path": "asked"}),
        (EVENT, {"command": COMMAND, "status": "executed", "path": "asked"}),
        (OTHER_EVENT, {"command": COMMAND, "status": "executed", "path": "asked"}),
        (ENTRY, {"command": COMMAND, "status": "executed", "path": "asked"}),
    ], "the entry, the issuing decision, each event it woke on and each entry it serves"


@pytest.mark.anyio
async def test_the_entry_an_exit_check_asks_about_labels_its_shadow() -> None:
    """#1770 F15: the exit check correlates by the entry, so the command serving it names it."""
    join = _Join()
    await note_outcome(join, _work(about=(ENTRY,)), COMMAND, _payload())
    assert ENTRY in [name for name, _ in join.calls], "exit-check shadows are labeled too"


@pytest.mark.anyio
async def test_the_names_are_deduplicated() -> None:
    join = _Join()
    await note_outcome(
        join,
        _work(decision_id=COMMAND, event_ids=(COMMAND,), about=(COMMAND,)),
        COMMAND,
        _payload(),
    )
    assert [name for name, _ in join.calls] == [COMMAND], "one subject is joined once"


@pytest.mark.anyio
async def test_a_failing_joiner_never_fails_the_outcome() -> None:
    join = _Join(fail=True)
    await note_outcome(join, _work(), COMMAND, _payload())


@pytest.mark.anyio
async def test_nothing_is_joined_without_a_joiner() -> None:
    join = _Join()
    await note_outcome(None, _work(), COMMAND, _payload())
    assert join.calls == []


@pytest.mark.anyio
async def test_a_command_with_no_work_record_is_still_named_by_itself() -> None:
    join = _Join()
    await note_outcome(join, None, COMMAND, _payload())
    assert [name for name, _ in join.calls] == [COMMAND]
