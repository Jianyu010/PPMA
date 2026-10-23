"""Wire the backend-agnostic persistence port suite to the in-memory storage adapters.

Each ``check_*`` scenario in ``tests.storage.kit`` is run here against a fresh in-memory
adapter factory via ``asyncio.run``. A future SQLite/Postgres adapter re-runs the same kit with
its own factories instead of duplicating the scenarios.
"""

import asyncio

import pytest

from ppma.storage.adapters import (
    InMemoryEventLedger,
    InMemoryFileStore,
    InMemoryIndex,
    InMemoryStateStore,
)
from ppma.storage.adapters.memory import InMemoryLedgerBoundary, in_memory_storage
from ppma.storage.ports.write import BoundaryStore, BoundaryUnavailable
from tests.storage import kit


@pytest.mark.parametrize(
    "check",
    kit.LEDGER_CHECKS,
    ids=[check.__name__ for check in kit.LEDGER_CHECKS],
)
def test_event_ledger(check: kit.LedgerCheck) -> None:
    asyncio.run(check(InMemoryEventLedger))


@pytest.mark.parametrize(
    "check",
    kit.STATE_CHECKS,
    ids=[check.__name__ for check in kit.STATE_CHECKS],
)
def test_state_store(check: kit.StateCheck) -> None:
    asyncio.run(check(InMemoryStateStore))


@pytest.mark.parametrize(
    "check",
    kit.FILE_CHECKS,
    ids=[check.__name__ for check in kit.FILE_CHECKS],
)
def test_file_store(check: kit.FileCheck) -> None:
    asyncio.run(check(InMemoryFileStore))


@pytest.mark.parametrize(
    "check",
    kit.INDEX_CHECKS,
    ids=[check.__name__ for check in kit.INDEX_CHECKS],
)
def test_index(check: kit.IndexCheck) -> None:
    asyncio.run(check(InMemoryIndex))


def _boundary_factory() -> tuple[InMemoryEventLedger, InMemoryStateStore, BoundaryStore]:
    ledger, state, boundary = in_memory_storage()
    return ledger, state, boundary


@pytest.mark.parametrize(
    "check",
    kit.BOUNDARY_CHECKS,
    ids=[check.__name__ for check in kit.BOUNDARY_CHECKS],
)
def test_boundary_store(check: kit.BoundaryCheck) -> None:
    asyncio.run(check(_boundary_factory))


def test_boundary_refuses_stores_that_do_not_share_one_ordering() -> None:
    """A boundary over unshared stores could name a sequence a concurrent append then takes."""
    ledger = InMemoryEventLedger()
    state = InMemoryStateStore()
    with pytest.raises(BoundaryUnavailable, match="in_memory_storage"):
        InMemoryLedgerBoundary(ledger, state)


def test_boundary_and_append_share_one_space_lock() -> None:
    """The factory's three parts order one space's appends, commits and boundaries together."""

    async def scenario() -> None:
        ledger, state, boundary = in_memory_storage()
        space = "space1"
        await ledger.append(space, kit._message(space))
        async with state._locks.for_space(space):
            prepared = asyncio.create_task(
                boundary.commit_with_boundary(
                    space, lambda head: [kit._boundary_change(head)], kit._provenance()
                )
            )
            append = asyncio.create_task(ledger.append(space, kit._message(space)))
            await asyncio.sleep(0)
            # Holding this space's ordering blocks both: no append can slip between the boundary
            # read and the state write that carries it.
            assert not prepared.done()
            assert not append.done()
        result = await prepared
        appended = await append
        assert result.boundary == 1
        assert appended.entry.seq == 2

    asyncio.run(scenario())
