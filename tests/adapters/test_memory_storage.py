"""Wire the backend-agnostic persistence port suite to the in-memory storage adapters.

Each ``check_*`` scenario in ``tests.persistence.kit`` is run here against a fresh in-memory
adapter factory via ``asyncio.run``. A future SQLite/Postgres adapter re-runs the same kit with
its own factories instead of duplicating the scenarios.
"""

import asyncio

import pytest

from ppma.adapters.storage import (
    InMemoryEventLedger,
    InMemoryFileStore,
    InMemoryIndex,
    InMemoryStateStore,
)
from tests.persistence import kit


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
