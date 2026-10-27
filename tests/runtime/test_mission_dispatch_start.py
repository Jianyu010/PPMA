"""Host dispatch preparation: a refused dispatch is final, a queued one stays retried (#170 F20)."""

from datetime import UTC, datetime
from typing import Any, cast

import pytest

from ppma.core import records
from ppma.runtime.mission_host import MissionHost
from ppma.storage.adapters.memory import InMemoryStateStore
from ppma.storage.ports.read import CommitProvenance
from ppma.storage.ports.write import StateChange
from ppma_contracts.dispatches import DispatchStatus

NOW = datetime(2026, 10, 27, tzinfo=UTC)
SPACE = "s1"
DISPATCH = "01JGF7V3B6Q0K3M5N7P9R1T2V4"


async def _state(status: str) -> InMemoryStateStore:
    state = InMemoryStateStore(clock=lambda: NOW)
    await state.commit(
        SPACE,
        (StateChange(records.dispatch_key(DISPATCH), {"dispatch_id": DISPATCH, "status": status}),),
        CommitProvenance(actor="test", trigger="test", decision_id=None, basis=(), at=NOW),
    )
    return state


def _host(
    monkeypatch: pytest.MonkeyPatch, state: InMemoryStateStore, refusal: Exception | None
) -> tuple[MissionHost, list[str]]:
    """A Host whose Core lane is stubbed, so only the dispatch bookkeeping is under test."""
    host = MissionHost(
        cast(Any, None),
        state,
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        cast(Any, None),
        clock=lambda: NOW,
    )
    calls: list[str] = []

    async def operation(space: str, kind: str, task_id: str, **values: Any) -> Any:
        calls.append(kind)
        if refusal is not None:
            raise refusal
        return None

    monkeypatch.setattr(host, "operation", operation)
    return host, calls


@pytest.mark.anyio
async def test_a_refused_dispatch_is_not_prepared_again(monkeypatch: pytest.MonkeyPatch) -> None:
    """A committed refusal fails the dispatch, so it must leave the waiting set (#170 F20)."""
    host, calls = _host(monkeypatch, await _state(DispatchStatus.FAILED.value), None)

    await host.start_dispatch(SPACE, DISPATCH)

    assert calls == ["prepare"]
    assert (SPACE, DISPATCH) not in host._waiting


@pytest.mark.anyio
async def test_a_blocked_prepare_keeps_the_queued_dispatch_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A dispatch still queued without a task is blocked, not dead (#170 F20)."""
    host, _ = _host(monkeypatch, await _state(DispatchStatus.QUEUED.value), None)

    await host.start_dispatch(SPACE, DISPATCH)

    assert (SPACE, DISPATCH) in host._waiting


@pytest.mark.anyio
async def test_a_dispatch_still_queued_after_an_error_stays_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Dropping a still-queued dispatch would orphan it outside every retry path (#170 F20)."""
    host, _ = _host(
        monkeypatch, await _state(DispatchStatus.QUEUED.value), ValueError("lane unavailable")
    )

    await host.start_dispatch(SPACE, DISPATCH)

    assert (SPACE, DISPATCH) in host._waiting
