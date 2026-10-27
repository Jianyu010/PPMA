"""``AppRuntime.record_handled``: a command an earlier app version handled never re-runs (#1725)."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from typing import Any

import pytest
from ppma_bridge.sdk import AppRuntime, ManualClock, ToolCall

from ppma_contracts.envelope import Kind, Message, Source
from ppma_contracts.ids import new_ulid

from .conftest import SPACE

pytestmark = pytest.mark.anyio

type CommandFactory = Callable[..., Message]


def _saved_outcome(clock: ManualClock, command_id: str, *, app: str = "demo") -> Message:
    """An outcome as an earlier, pre-SDK version of the app saved it."""
    now = clock.now()
    return Message(
        id=new_ulid(now),
        kind=Kind.EVENT,
        type="command.outcome",
        space=SPACE,
        source=Source(app=app, app_version="0.0.9"),
        occurred_at=now,
        causation_id=command_id,
        payload={"status": "executed", "path": "auto", "result": {"ok": True}},
    )


async def test_a_recorded_command_replays_its_saved_outcome_and_never_runs(
    runtime: AppRuntime, backend: Any, command: CommandFactory, clock: ManualClock
) -> None:
    calls: list[dict[str, Any]] = []

    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.args)
        return {"ok": True}

    cmd = command("demo.do_thing", args={"x": 1})
    saved = _saved_outcome(clock, cmd.id)
    with runtime.transaction() as conn:
        assert runtime.record_handled(conn, saved) is True
    await runtime.deliver_outbox()
    assert backend.outcome_posts() == []  # recording queues nothing

    await runtime._handle_command(cmd)  # PPMA redelivers the command
    await runtime.deliver_outbox()

    assert calls == []
    posted = backend.outcome_posts()
    assert [m["id"] for m in posted] == [saved.id]
    assert posted[0]["causation_id"] == cmd.id
    recorded = runtime.recorded_outcome(cmd.id)
    assert recorded is not None
    assert recorded.id == saved.id


async def test_recording_never_overwrites_a_known_command(
    runtime: AppRuntime, command: CommandFactory, clock: ManualClock
) -> None:
    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        return {"ok": True}

    cmd = command("demo.do_thing", args={"x": 1})
    await runtime._handle_command(cmd)
    own = runtime.recorded_outcome(cmd.id)
    assert own is not None

    with runtime.transaction() as conn:
        assert runtime.record_handled(conn, _saved_outcome(clock, cmd.id)) is False
    after = runtime.recorded_outcome(cmd.id)
    assert after is not None
    assert after.id == own.id


async def test_recording_rolls_back_with_the_callers_transaction(
    runtime: AppRuntime, clock: ManualClock
) -> None:
    command_id = new_ulid(clock.now())

    def migrate() -> None:
        with runtime.transaction() as conn:
            runtime.record_handled(conn, _saved_outcome(clock, command_id))
            raise RuntimeError("migration failed")

    with pytest.raises(RuntimeError, match="migration failed"):
        migrate()
    assert runtime.known_command(command_id) is None


async def test_only_this_apps_outcomes_naming_their_command_are_recorded(
    runtime: AppRuntime, clock: ManualClock
) -> None:
    command_id = new_ulid(clock.now())
    unnamed = _saved_outcome(clock, command_id).model_copy(update={"causation_id": None})
    foreign = _saved_outcome(clock, command_id, app="other")
    not_outcome = _saved_outcome(clock, command_id).model_copy(update={"type": "demo.thing"})
    elsewhere = _saved_outcome(clock, command_id).model_copy(update={"space": "other-space"})
    with runtime.transaction() as conn:
        for bad, why in (
            (unnamed, "causation_id"),
            (foreign, "not the demo app"),
            (not_outcome, "command.outcome"),
            (elsewhere, "not 'space'"),
        ):
            with pytest.raises(ValueError, match=why):
                runtime.record_handled(conn, bad)
    assert runtime.known_command(command_id) is None
