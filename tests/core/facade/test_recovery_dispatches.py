"""``core.facade.recovery``: which in-flight dispatches a restart re-queues (#171)."""

from datetime import UTC, datetime
from typing import Any

import pytest

from ppma.core import records
from ppma.core.commit import Applied, Committer
from ppma.core.facade.recovery import Recovery
from ppma.storage.adapters.memory import InMemoryEventLedger, InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.dispatches import DispatchStatus

NOW = datetime(2026, 10, 17, 9, tzinfo=UTC)
SPACE = "s"


def _record(**override: Any) -> dict[str, Any]:
    value: dict[str, Any] = {
        "title": "t",
        "status": "running",
        "decision_id": "dec",
        "requested_by": "notes",
        "goal": "g",
        "budget": {"max_wall_seconds": 60, "max_cost_usd": None, "max_tokens": None},
        "attempt": 1,
    }
    value.update(override)
    return value


async def _stores(
    **dispatches: dict[str, Any],
) -> tuple[Committer, InMemoryStateStore, InMemoryEventLedger]:
    ledger = InMemoryEventLedger(clock=lambda: NOW)
    state = InMemoryStateStore(clock=lambda: NOW)
    await state.commit(
        SPACE,
        [StateChange(key=records.dispatch_key(k), value=v) for k, v in dispatches.items()],
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW),
    )
    return Committer(ledger, state, clock=lambda: NOW), state, ledger


@pytest.mark.anyio
async def test_a_capped_budget_or_a_bad_record_is_not_resumed_and_stops_nothing() -> None:
    committer, state, ledger = await _stores(
        capped=_record(budget={"max_wall_seconds": 60, "max_tokens": 1000}),
        unstarted=_record(
            status="queued", attempt=0, budget={"max_wall_seconds": 60, "max_tokens": 1000}
        ),
        bad=_record(attempt="two"),
        ok=_record(),
    )
    resumed = await Recovery(committer, state, ledger).resume_dispatches(SPACE)
    assert [(r.dispatch_id, r.attempt) for r in resumed] == [("ok", 2), ("unstarted", 1)]
    capped = await state.get(SPACE, records.dispatch_key("capped"))
    assert capped is not None
    assert capped.value["status"] == DispatchStatus.FAILED.value
    assert "unknown spend" in capped.value["summary"]


@pytest.mark.anyio
async def test_a_requeue_that_committed_before_its_event_failed_is_still_handed_over() -> None:
    committer, state, ledger = await _stores(d=_record())
    original = committer.update_dispatch

    async def half(*args: Any, **kwargs: Any) -> Applied:
        await original(*args, **kwargs)
        raise RuntimeError("the ledger append failed")

    committer.update_dispatch = half  # type: ignore[method-assign]  # a fault after the commit
    resumed = await Recovery(committer, state, ledger).resume_dispatches(SPACE)
    assert [(r.dispatch_id, r.attempt) for r in resumed] == [("d", 2)]


@pytest.mark.anyio
async def test_the_fallback_hand_over_keeps_the_attempt_cap() -> None:
    committer, state, ledger = await _stores(
        d=_record(status="queued", attempt=3, summary="interrupted by a restart; resumed as 3")
    )

    async def broken(*args: Any, **kwargs: Any) -> Applied:
        raise RuntimeError("database is locked")

    committer.update_dispatch = broken  # type: ignore[method-assign]  # the fail cannot commit
    assert await Recovery(committer, state, ledger).resume_dispatches(SPACE) == []
