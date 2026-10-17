"""Deterministic id tests: ``IdSource`` and ``AppRuntime``'s use of it.

The suite's simulated world must replay identically, so two fresh runtimes fed the same actions at
the same clock mint identical ids, and a restarted runtime continues above the ids it already
minted (never re-minting one). Everything here is offline and deterministic.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from ppma_bridge.sdk import AppRuntime, IdSource

from ppma_contracts.envelope import Message

pytestmark = pytest.mark.anyio

ULID_RE = re.compile(r"^[0-7][0-9A-HJKMNP-TV-Z]{25}$")
RuntimeFactory = Callable[[Path], AppRuntime]
CommandFactory = Callable[..., Message]


def _now() -> datetime:
    return datetime(2026, 10, 13, 12, 0, 0, tzinfo=UTC)


def test_two_fresh_sources_mint_identical_ids() -> None:
    first = IdSource("diet")
    second = IdSource("diet")
    for _ in range(5):
        assert first.new_id(_now()) == second.new_id(_now())


def test_ids_are_unique_and_sortable_within_an_app() -> None:
    source = IdSource("calendar")
    ids = [source.new_id(_now()) for _ in range(10)]
    assert len(set(ids)) == len(ids)
    assert ids == sorted(ids)


def test_distinct_apps_never_collide() -> None:
    diet = IdSource("diet")
    calendar = IdSource("calendar")
    assert diet.new_id(_now()) != calendar.new_id(_now())


def test_ids_are_valid_ulids() -> None:
    source = IdSource("mail")
    assert ULID_RE.match(source.new_id(_now())) is not None


def test_naive_now_is_rejected() -> None:
    source = IdSource("health")
    with pytest.raises(ValueError, match="timezone-aware"):
        source.new_id(datetime(2026, 10, 13, 12, 0, 0))


def test_counter_seeds_from_a_starting_value() -> None:
    seeded = IdSource("workout", start=7)
    assert seeded.counter == 7
    assert seeded.new_id(_now()) != IdSource("workout").new_id(_now())


async def test_fresh_runtimes_mint_identical_ids(
    runtime_factory: RuntimeFactory, tmp_path: Path
) -> None:
    first = runtime_factory(tmp_path / "a.db")
    second = runtime_factory(tmp_path / "b.db")
    assert [first.new_id() for _ in range(4)] == [second.new_id() for _ in range(4)]


async def test_emit_is_deterministic_across_fresh_runtimes(
    runtime_factory: RuntimeFactory, tmp_path: Path
) -> None:
    first = runtime_factory(tmp_path / "a.db")
    second = runtime_factory(tmp_path / "b.db")
    message_a = await first.emit("demo.thing_happened", {"name": "x", "kcal": 10})
    message_b = await second.emit("demo.thing_happened", {"name": "x", "kcal": 10})
    assert message_a.id == message_b.id


async def test_outcome_id_is_deterministic_across_fresh_runtimes(
    runtime_factory: RuntimeFactory, command: CommandFactory, tmp_path: Path
) -> None:
    first = runtime_factory(tmp_path / "a.db")
    second = runtime_factory(tmp_path / "b.db")

    @first.local_tool("demo.do_thing")
    def handler_a(call: Any, db: Any) -> dict[str, Any]:
        return {"ok": True}

    @second.local_tool("demo.do_thing")
    def handler_b(call: Any, db: Any) -> dict[str, Any]:
        return {"ok": True}

    cmd = command("demo.do_thing", args={}, confidence=0.9)
    await first._handle_command(cmd)
    await second._handle_command(cmd)

    outcome_a = first._store.get_command(cmd.space, cmd.id)
    outcome_b = second._store.get_command(cmd.space, cmd.id)
    assert outcome_a is not None
    assert outcome_b is not None
    assert outcome_a.outcome_id == outcome_b.outcome_id


async def test_restarted_runtime_continues_above_minted_ids(
    runtime_factory: RuntimeFactory, tmp_path: Path
) -> None:
    store = tmp_path / "restart.db"
    first = runtime_factory(store)
    first_ids = {first.new_id() for _ in range(5)}
    first.close()

    second = runtime_factory(store)
    assert second._store.id_counter("demo") == 5
    next_ids = [second.new_id() for _ in range(5)]
    assert set(next_ids).isdisjoint(first_ids)
    assert next_ids == sorted(next_ids)
