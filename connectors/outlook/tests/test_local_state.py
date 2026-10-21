"""The connector's own durable state in ``outlook_*`` tables inside the SDK's sqlite file."""

import sqlite3
from datetime import UTC, datetime

from ppma_outlook.local_state import (
    State,
    delete_item,
    load_state,
    prepare,
    put_event,
    put_task,
    save_state,
    set_created_by,
)
from ppma_outlook.store import Event, Task
from ppma_outlook.sync import Snapshot

NOW = datetime(2026, 10, 20, 9, 0, tzinfo=UTC)


def conn() -> sqlite3.Connection:
    """A fresh in-memory database with the connector's tables, rows addressable by name."""
    connection = sqlite3.connect(":memory:")
    connection.row_factory = sqlite3.Row
    prepare(connection)
    prepare(connection)  # idempotent: the SDK may open the same file twice
    return connection


def state() -> State:
    return State(
        snapshot=Snapshot(
            {"e1": Event("e1", "Focus", NOW, NOW, False, "PPMA", "Desk", True, NOW, "cal-1")},
            {"t1": Task("t1", "Call mum", "PPMA", NOW, True, NOW, True, NOW, "list-1")},
        ),
        created_by={"e1": "CMD-1", "t1": "CMD-2"},
        imported=True,
        linked_to="http://127.0.0.1:8765",
    )


def test_state_round_trips_with_every_field() -> None:
    connection = conn()
    save_state(connection, state())
    loaded = load_state(connection)
    assert loaded == state()
    assert loaded.snapshot.events["e1"].calendar_id == "cal-1"
    assert loaded.snapshot.tasks["t1"].list_id == "list-1"
    assert loaded.snapshot.events["e1"].location == "Desk"
    assert loaded.snapshot.tasks["t1"].completed_at == NOW


def test_the_writes_counter_is_per_process_not_saved() -> None:
    connection = conn()
    saving = state()
    saving.writes = 5
    save_state(connection, saving)
    assert load_state(connection).writes == 0


def test_put_and_delete_update_the_saved_items() -> None:
    connection = conn()
    save_state(connection, State())
    item = Event("e9", "Focus", NOW, NOW, False, "PPMA", ppma=True, calendar_id="cal-1")
    put_event(connection, item)
    task = Task("t9", "Call mum", "PPMA", ppma=True, list_id="list-1")
    put_task(connection, task)
    set_created_by(connection, "e9", "CMD-9")
    loaded = load_state(connection)
    assert loaded.snapshot.events["e9"] == item
    assert loaded.snapshot.tasks["t9"] == task
    assert loaded.created_by["e9"] == "CMD-9"
    delete_item(connection, "e9")
    loaded = load_state(connection)
    assert "e9" not in loaded.snapshot.events
    assert "e9" not in loaded.created_by
    assert loaded.snapshot.tasks["t9"] == task


def test_set_created_by_overwrites_the_creating_command() -> None:
    connection = conn()
    save_state(connection, state())
    set_created_by(connection, "e1", "CMD-LATER")
    assert load_state(connection).created_by["e1"] == "CMD-LATER"
