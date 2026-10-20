"""A run of identical failures is one ledger event, not one per trigger (#955)."""

import asyncio
from datetime import UTC, datetime, timedelta

from ppma.core.commit import PPMA_TRIGGER_FAILED, Committer
from ppma.core.failure_runs import IDLE, FailureRuns
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore

_SPACE = "me"
_T0 = datetime(2026, 10, 20, 1, 0, tzinfo=UTC)


def test_a_run_reports_its_first_failure_then_powers_of_ten() -> None:
    runs = FailureRuns()
    reported = [
        runs.note(_SPACE, "not cleared", _T0 + timedelta(seconds=i)) for i in range(1, 1001)
    ]
    assert [count for count in reported if count is not None] == [1, 10, 100, 1000]


def test_a_different_reason_or_space_is_its_own_run() -> None:
    runs = FailureRuns()
    assert runs.note(_SPACE, "a", _T0) == 1
    assert runs.note(_SPACE, "b", _T0) == 1
    assert runs.note("other", "a", _T0) == 1
    assert runs.note(_SPACE, "a", _T0) is None


def test_a_run_ends_after_it_goes_idle() -> None:
    runs = FailureRuns()
    assert runs.note(_SPACE, "a", _T0) == 1
    assert runs.note(_SPACE, "a", _T0 + IDLE) is None
    assert runs.note(_SPACE, "a", _T0 + IDLE + IDLE + timedelta(seconds=1)) == 1


def test_record_failure_keeps_every_decision_but_coalesces_the_ledger() -> None:
    async def scenario() -> tuple[int, int, list[dict[str, object]]]:
        now = [_T0]
        ledger = InMemoryEventLedger(clock=lambda: now[0])
        state = InMemoryStateStore(clock=lambda: now[0])
        counter = iter(range(10_000))
        committer = Committer(
            ledger, state, clock=lambda: now[0], ids=lambda: f"01J{next(counter):023d}"
        )
        for index in range(12):
            now[0] = _T0 + timedelta(seconds=index)
            await committer.record_failure(
                _SPACE,
                decision_id=f"d{index}",
                trigger=f"event-{index}",
                reason="ingest.gate: codex (cloud) is not cleared for personal; nothing was sent",
            )
        decisions = [
            record
            for record in await state.list(_SPACE, prefix="decisions/")
            if record.value is not None
        ]
        failed = [
            entry.message.payload
            for entry in await ledger.read(_SPACE)
            if entry.message.type == PPMA_TRIGGER_FAILED
        ]
        return len(decisions), len(failed), failed

    decisions, events, payloads = asyncio.run(scenario())
    assert decisions == 12, "every trigger keeps its own explainable decision"
    assert events == 2, "the run's first failure and its tenth"
    assert "repeats" not in payloads[0]
    assert payloads[1]["repeats"] == 10
    assert payloads[1]["trigger"] == "event-9"
    assert payloads[1]["since"] == _T0.isoformat()


def test_the_table_stays_bounded_while_every_run_is_live() -> None:
    """#956 review F1: distinct reasons inside the idle window cannot grow it past ``KEPT``."""
    from ppma.core.failure_runs import KEPT

    runs = FailureRuns()
    for index in range(10 * KEPT):
        assert runs.note(_SPACE, f"reason {index}", _T0 + timedelta(seconds=index)) == 1
        assert len(runs._runs) <= KEPT + 1


def test_a_lost_report_is_owed_to_the_next_failure() -> None:
    """#956 review F2/F4: a report whose append failed is made by the next failure; no recount."""
    runs = FailureRuns()
    assert runs.note(_SPACE, "a", _T0) == 1
    run = runs.run(_SPACE, "a")
    assert run is not None
    assert runs.note(_SPACE, "a", _T0) is None  # a concurrent failure, noted meanwhile
    FailureRuns.owe(run)
    assert runs.note(_SPACE, "a", _T0) == 3
    assert runs.note(_SPACE, "a", _T0) is None


def test_the_run_being_noted_survives_the_cut() -> None:
    """#956 review F3: trimming the table never restarts the run of the failure being noted."""
    from ppma.core.failure_runs import KEPT

    runs = FailureRuns()
    assert runs.note(_SPACE, "old", _T0) == 1
    for index in range(KEPT):  # the table is now one past KEPT: the next note cuts it
        runs.note(_SPACE, f"reason {index}", _T0 + timedelta(seconds=index + 1))
    assert runs.note(_SPACE, "old", _T0 + timedelta(seconds=KEPT + 5)) is None
