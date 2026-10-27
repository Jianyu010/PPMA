"""Behavioural tests for ``AppRuntime`` (AGENTS.md §6, ARCHITECTURE.md §2).

Every test is deterministic, offline and free: ``httpx.MockTransport`` fakes PPMA, ``ManualClock``
fakes time, and each store lives in ``tmp_path``. No real model calls, no network.
"""

from __future__ import annotations

import asyncio
import json
import sqlite3
from collections.abc import Callable, Coroutine
from contextlib import suppress
from datetime import timedelta
from pathlib import Path
from typing import Any

import jsonschema
import pytest
from ppma_bridge.sdk import (
    AppRuntime,
    ManualClock,
    Refused,
    ToolCall,
    accept,
    dismiss,
    modify,
    reject,
)
from ppma_bridge.sdk.store import CommandState
from pydantic import ValidationError

from ppma_contracts.envelope import Message
from ppma_contracts.manifest import (
    AppManifest,
    EventTypeDecl,
    PolicyEntry,
    PolicyOrigin,
    ToolDecl,
    ToolEffect,
)
from ppma_contracts.standard import (
    CommandOutcomePayload,
    OutcomePath,
    OutcomeStatus,
    check_inbound,
)

from .conftest import DEMO_MANIFEST

pytestmark = pytest.mark.anyio

CommandFactory = Callable[..., Message]
RuntimeFactory = Callable[..., AppRuntime]


def _app_rows(runtime: AppRuntime) -> list[str]:
    """The ids in the demo app table, read through the runtime's own transaction."""
    with runtime.transaction() as conn:
        return [row["id"] for row in conn.execute("SELECT id FROM demo_rows").fetchall()]


async def test_auto_path_executes_and_reports_executed(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    calls: list[dict[str, Any]] = []

    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.args)
        return {"ok": True}

    cmd = command("demo.do_thing", args={"x": 1}, confidence=0.9)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert calls == [{"x": 1}]
    outcome = backend.outcome_posts()[-1]
    assert outcome["causation_id"] == cmd.id
    assert outcome["payload"]["status"] == "executed"
    assert outcome["payload"]["path"] == "auto"
    assert outcome["payload"]["result"] == {"ok": True}


async def test_none_effect_tool_is_always_auto(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    calls: list[dict[str, Any]] = []

    @runtime.tool("demo.query_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        calls.append(call.args)
        return {"value": 7}

    cmd = command("demo.query_thing", args={}, confidence=0.0)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert calls == [{}]
    assert backend.outcome_posts()[-1]["payload"]["path"] == "auto"


async def test_handler_failure_reports_failed(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        raise RuntimeError("boom")

    cmd = command("demo.do_thing", args={}, confidence=0.9)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "failed"
    assert "boom" in payload["detail"]


async def test_async_handler_can_refuse_with_reason(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    @runtime.tool("demo.query_thing")
    async def handler(call: ToolCall) -> None:
        raise Refused("not a PPMA item")

    cmd = command("demo.query_thing", args={}, confidence=0.0)
    await runtime._handle_command(cmd)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    posts = backend.outcome_posts()
    assert len(posts) == 1
    assert posts[0]["payload"]["status"] == "rejected"
    assert posts[0]["payload"]["path"] == "auto"
    assert posts[0]["payload"]["detail"] == "not a PPMA item"


async def test_local_handler_refusal_rolls_back_changes(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    with runtime.transaction() as conn:
        conn.execute("CREATE TABLE demo_rows (id TEXT PRIMARY KEY)")

    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> None:
        db.execute("INSERT INTO demo_rows (id) VALUES (?)", (call.command_id,))
        raise Refused("pending review belongs to someone else")

    cmd = command("demo.do_thing", args={}, confidence=0.9)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert _app_rows(runtime) == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "rejected"
    assert payload["path"] == "auto"
    assert payload["detail"] == "pending review belongs to someone else"


async def test_approved_handler_refusal_is_not_user_rejection(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    @runtime.local_tool("demo.ask_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> None:
        raise Refused("item already reviewed")

    cmd = command("demo.ask_thing", args={}, confidence=1.0)
    await runtime._handle_command(cmd)
    await runtime.confirm(cmd.id, accept)
    await runtime.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "failed"
    assert payload["path"] == "asked"
    assert payload["detail"] == "handler refused: item already reviewed"


def test_refusal_requires_reason() -> None:
    with pytest.raises(ValueError, match="non-empty reason"):
        Refused("  ")


async def test_unknown_tool_is_rejected(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    cmd = command("demo.nope", args={})
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert backend.outcome_posts()[-1]["payload"]["status"] == "rejected"


async def test_headless_runtime_rejects_unanswerable_ask(
    runtime_factory: RuntimeFactory, tmp_path: Path, backend: Any, command: CommandFactory
) -> None:
    app = runtime_factory(tmp_path / "headless.db", can_ask=False)
    calls: list[str] = []

    @app.local_tool("demo.ask_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.command_id)
        return {"ok": True}

    cmd = command("demo.ask_thing", confidence=1.0)
    await app._handle_command(cmd)
    await app._handle_command(cmd)  # replay cannot execute or duplicate a terminal outcome
    await app.deliver_outbox()

    assert calls == []
    assert app.pending_confirmations() == []
    outcomes = backend.outcome_posts()
    assert len(outcomes) == 1
    assert outcomes[0]["payload"]["status"] == "rejected"
    assert outcomes[0]["payload"]["path"] == "auto"
    assert "cannot ask" in outcomes[0]["payload"]["detail"]


async def test_headless_runtime_still_executes_auto_commands(
    runtime_factory: RuntimeFactory, tmp_path: Path, backend: Any, command: CommandFactory
) -> None:
    app = runtime_factory(tmp_path / "headless-auto.db", can_ask=False)
    calls: list[str] = []

    @app.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.command_id)
        return {"ok": True}

    cmd = command("demo.do_thing", confidence=0.9)
    await app._handle_command(cmd)
    await app.deliver_outbox()

    assert calls == [cmd.id]
    assert backend.outcome_posts()[-1]["payload"]["status"] == "executed"


async def test_headless_recovery_finishes_existing_asking_confirmation(
    runtime_factory: RuntimeFactory, tmp_path: Path, backend: Any, command: CommandFactory
) -> None:
    store = tmp_path / "headless-recovery.db"
    first = runtime_factory(store)

    @first.local_tool("demo.ask_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        raise AssertionError("must not execute")

    cmd = command("demo.ask_thing", confidence=1.0)
    await first._handle_command(cmd)
    assert len(first.pending_confirmations()) == 1

    second = runtime_factory(store, can_ask=False)
    await second._recover()
    await second._recover()
    await second.deliver_outbox()

    assert second.pending_confirmations() == []
    posts = backend.outcome_posts()
    assert len(posts) == 1
    assert posts[0]["payload"]["status"] == "rejected"
    assert posts[0]["payload"]["path"] == "auto"
    assert "confirmation required" in posts[0]["payload"]["detail"]


async def test_headless_recovery_preserves_expired_asked_outcome(
    runtime_factory: RuntimeFactory,
    tmp_path: Path,
    backend: Any,
    command: CommandFactory,
    clock: ManualClock,
) -> None:
    store = tmp_path / "headless-expired.db"
    first = runtime_factory(store)

    @first.local_tool("demo.ask_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        raise AssertionError("must not execute")

    cmd = command("demo.ask_thing", confidence=1.0, expires_in=10)
    await first._handle_command(cmd)
    clock.advance(timedelta(seconds=11))

    second = runtime_factory(store, can_ask=False)
    await second._recover()
    await second.deliver_outbox()

    assert second.pending_confirmations() == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "expired"
    assert payload["path"] == "asked"


async def test_headless_recovery_leaves_other_space_asking_untouched(
    runtime_factory: RuntimeFactory, tmp_path: Path, backend: Any, command: CommandFactory
) -> None:
    app = runtime_factory(tmp_path / "multi-space.db", can_ask=False)
    foreign = command("demo.ask_thing", confidence=1.0).model_copy(update={"space": "old-space"})
    app._store.insert_command_if_absent(
        "old-space",
        foreign.id,
        foreign.type,
        CommandState.ASKING,
        foreign.model_dump_json(),
        foreign.expires_at.isoformat() if foreign.expires_at else None,
    )

    await app._recover()
    await app.deliver_outbox()

    record = app._store.get_command("old-space", foreign.id)
    assert record is not None
    assert record.state is CommandState.ASKING
    assert backend.outcome_posts() == []


async def test_recovery_and_expiry_ignore_foreign_space(
    runtime_factory: RuntimeFactory,
    tmp_path: Path,
    backend: Any,
    command: CommandFactory,
    clock: ManualClock,
) -> None:
    app = runtime_factory(tmp_path / "foreign-sweep.db")
    foreign_started = command("demo.do_thing").model_copy(update={"space": "other-space"})
    foreign_asking = command("demo.ask_thing", expires_in=10).model_copy(
        update={"space": "other-space"}
    )
    for cmd, state in (
        (foreign_started, CommandState.STARTED),
        (foreign_asking, CommandState.ASKING),
    ):
        app._store.insert_command_if_absent(
            cmd.space,
            cmd.id,
            cmd.type,
            state,
            cmd.model_dump_json(),
            cmd.expires_at.isoformat() if cmd.expires_at else None,
        )

    clock.advance(timedelta(seconds=11))
    await app._recover()
    await app._sweep_expired()
    await app.deliver_outbox()

    for cmd, state in (
        (foreign_started, CommandState.STARTED),
        (foreign_asking, CommandState.ASKING),
    ):
        record = app._store.get_command(cmd.space, cmd.id)
        assert record is not None
        assert record.state is state
    assert backend.outcome_posts() == []


async def test_ask_accept_executes_with_path_asked(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    calls: list[dict[str, Any]] = []

    @runtime.local_tool("demo.ask_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.args)
        return {"done": True}

    cmd = command("demo.ask_thing", args={"x": 1}, confidence=1.0)
    await runtime._handle_command(cmd)

    assert calls == []
    pending = runtime.pending_confirmations()
    assert [item.command_id for item in pending] == [cmd.id]
    assert pending[0].tool == "demo.ask_thing"
    assert pending[0].args == {"x": 1}

    await runtime.confirm(cmd.id, accept)
    await runtime.deliver_outbox()

    assert calls == [{"x": 1}]
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["path"] == "asked"
    assert runtime.pending_confirmations() == []


async def test_ask_modify_executes_modified_args(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    calls: list[dict[str, Any]] = []

    @runtime.local_tool("demo.ask_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.args)
        return {"done": True}

    cmd = command("demo.ask_thing", args={"x": 1}, confidence=1.0)
    await runtime._handle_command(cmd)
    await runtime.confirm(cmd.id, modify({"x": 2}))
    await runtime.deliver_outbox()

    assert calls == [{"x": 2}]
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "modified"
    assert payload["path"] == "asked"
    assert payload["modified_args"] == {"x": 2}


async def test_ask_reject_reports_rejected(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    calls: list[dict[str, Any]] = []

    @runtime.local_tool("demo.ask_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.args)
        return {}

    cmd = command("demo.ask_thing", args={}, confidence=1.0)
    await runtime._handle_command(cmd)
    await runtime.confirm(cmd.id, reject)
    await runtime.deliver_outbox()

    assert calls == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "rejected"
    assert payload["path"] == "asked"


async def test_ask_dismiss_reports_dismissed(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    @runtime.local_tool("demo.ask_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        return {}

    cmd = command("demo.ask_thing", args={}, confidence=1.0)
    await runtime._handle_command(cmd)
    await runtime.confirm(cmd.id, dismiss)
    await runtime.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "dismissed"
    assert payload["path"] == "asked"


async def test_ask_expiry_sweeps_to_expired_asked(
    runtime: AppRuntime, backend: Any, command: CommandFactory, clock: ManualClock
) -> None:
    @runtime.local_tool("demo.ask_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        return {}

    cmd = command("demo.ask_thing", args={}, confidence=1.0, expires_in=10)
    await runtime._handle_command(cmd)
    assert runtime.pending_confirmations() != []

    clock.advance(timedelta(seconds=11))
    await runtime._sweep_expired()
    await runtime.deliver_outbox()

    assert runtime.pending_confirmations() == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "expired"
    assert payload["path"] == "asked"


async def test_expired_on_arrival_auto_path(
    runtime: AppRuntime, backend: Any, command: CommandFactory, clock: ManualClock
) -> None:
    calls: list[dict[str, Any]] = []

    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.args)
        return {}

    cmd = command("demo.do_thing", args={}, confidence=0.9, expires_in=10)
    clock.advance(timedelta(seconds=11))
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert calls == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "expired"
    assert payload["path"] == "auto"


async def test_expired_on_arrival_is_never_asked(
    runtime: AppRuntime, backend: Any, command: CommandFactory, clock: ManualClock
) -> None:
    @runtime.local_tool("demo.ask_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        return {}

    cmd = command("demo.ask_thing", args={}, confidence=1.0, expires_in=10)
    clock.advance(timedelta(seconds=11))
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert runtime.pending_confirmations() == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "expired"
    # Never shown, so never `asked`: `expired` + `asked` would tell PPMA the user ignored it.
    assert payload["path"] == "auto"
    assert "expired before" in payload["detail"]


async def test_replay_of_terminal_resends_identical_outcome(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    calls: list[dict[str, Any]] = []

    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.args)
        return {"ok": True}

    cmd = command("demo.do_thing", args={"x": 1}, confidence=0.9)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()
    assert len(backend.outcome_posts()) == 1

    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    posted = backend.outcome_posts()
    assert len(posted) == 2
    assert posted[0] == posted[1]  # identical envelope: same id, payload and causation_id
    assert calls == [{"x": 1}]  # executed exactly once


async def test_new_command_left_by_crash_is_reprocessed(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    store = tmp_path / "reprocess.db"
    first = runtime_factory(store)
    cmd = command("demo.do_thing", args={"x": 1}, confidence=0.9)
    # Simulate a crash after the command row was created but before any outcome was recorded.
    assert first._store.insert_command_if_absent(
        cmd.space, cmd.id, cmd.type, CommandState.NEW, cmd.model_dump_json(), None
    )
    first.close()

    second = runtime_factory(store)
    calls: list[dict[str, Any]] = []

    @second.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.args)
        return {"ok": True}

    await second._handle_command(cmd)
    await second.deliver_outbox()

    assert calls == [{"x": 1}]
    assert backend.outcome_posts()[-1]["payload"]["status"] == "executed"


async def test_replay_of_asking_does_not_duplicate(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    calls: list[dict[str, Any]] = []

    @runtime.local_tool("demo.ask_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.args)
        return {}

    cmd = command("demo.ask_thing", args={}, confidence=1.0)
    await runtime._handle_command(cmd)
    await runtime._handle_command(cmd)

    assert len(runtime.pending_confirmations()) == 1
    await runtime.confirm(cmd.id, accept)
    assert calls == [{}]
    assert backend.outcome_posts() == []


async def test_outbox_retries_after_failed_post(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        return {}

    backend.fail_messages = True
    cmd = command("demo.do_thing", args={})
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert backend.outcome_posts() == []
    assert len(runtime._store.pending_messages()) == 1

    backend.fail_messages = False
    await runtime.deliver_outbox()

    assert len(backend.outcome_posts()) == 1
    assert runtime._store.pending_messages() == []


async def test_restart_delivers_undelivered_outbox(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    store = tmp_path / "outbox.db"
    first = runtime_factory(store)

    @first.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        return {"ok": True}

    backend.fail_messages = True
    cmd = command("demo.do_thing", args={})
    await first._handle_command(cmd)
    await first.deliver_outbox()
    assert backend.outcome_posts() == []
    first.close()

    backend.fail_messages = False
    second = runtime_factory(store)
    await second.deliver_outbox()

    assert len(backend.outcome_posts()) == 1
    assert backend.outcome_posts()[0]["causation_id"] == cmd.id
    assert second._store.pending_messages() == []


async def _interrupt_started(
    runtime: AppRuntime,
    cmd: Message,
    drive: Coroutine[Any, Any, None] | None = None,
) -> None:
    """Leave ``cmd`` ``started`` in ``runtime``'s store, as a crash mid-handler would.

    ``drive`` is the step that starts execution: handling the command by default, or
    confirming an asked command that had been waiting for the user.
    """
    task = asyncio.create_task(drive if drive is not None else runtime._handle_command(cmd))
    try:
        for _ in range(200):
            await asyncio.sleep(0)
            record = runtime._store.get_command(cmd.space, cmd.id)
            if record is not None and record.state is CommandState.STARTED:
                break
        else:
            pytest.fail("command never reached 'started'")
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task


async def test_restart_with_started_external_reports_failed(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    store = tmp_path / "external.db"
    first = runtime_factory(store)
    gate = asyncio.Event()

    @first.tool("demo.sync_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        await gate.wait()  # never completes: simulate a crash mid-effect
        return {}

    cmd = command("demo.sync_thing", args={}, confidence=0.9)
    await _interrupt_started(first, cmd)
    first.close()

    second = runtime_factory(store)
    await second._recover()
    await second.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "failed"
    assert "interrupted" in payload["detail"]


async def test_reconcile_hook_resolves_started_external(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    store = tmp_path / "reconcile.db"
    first = runtime_factory(store)
    gate = asyncio.Event()

    @first.tool("demo.sync_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        await gate.wait()
        return {}

    cmd = command("demo.sync_thing", args={}, confidence=0.9)
    await _interrupt_started(first, cmd)
    first.close()

    second = runtime_factory(store)

    @second.reconcile("demo.sync_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        return CommandOutcomePayload(
            status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"reconciled": True}
        )

    await second._recover()
    await second.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["result"] == {"reconciled": True}


async def test_reconcile_hook_resolves_started_create(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    """Recovery verifies an interrupted create outside the SDK store through its hook (#551)."""
    store = tmp_path / "reconcile-create.db"
    first = runtime_factory(store)
    gate = asyncio.Event()

    @first.reconcile("demo.do_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        raise AssertionError("nothing to recover while the handler runs")

    @first.tool("demo.do_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        await gate.wait()  # never completes: simulate a crash mid-effect
        return {}

    cmd = command("demo.do_thing", args={}, confidence=0.9)
    await _interrupt_started(first, cmd)
    first.close()

    second = runtime_factory(store)
    rerun: list[str] = []

    @second.reconcile("demo.do_thing")
    async def reconcile_started(original: Message) -> CommandOutcomePayload:
        return CommandOutcomePayload(
            status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"reconciled": True}
        )

    @second.tool("demo.do_thing")
    async def handler_started(call: ToolCall) -> dict[str, Any]:
        rerun.append(call.command_id)
        return {}

    await second._recover()
    await second.deliver_outbox()

    assert rerun == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["result"] == {"reconciled": True}


async def test_reconciled_recovery_keeps_the_path_the_command_took(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    """A hook reports the effect's state, not how the command was routed (#551).

    A hook cannot know whether the interrupted command was auto-executed or confirmed by
    the user, so recovery records the hook's verdict on the path the command took.
    """
    store = tmp_path / "reconcile-asked.db"
    first = runtime_factory(store)
    gate = asyncio.Event()

    @first.reconcile("demo.ask_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        raise AssertionError("nothing to recover while the handler runs")

    @first.tool("demo.ask_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        await gate.wait()  # never completes: simulate a crash mid-effect
        return {}

    cmd = command("demo.ask_thing", args={}, confidence=1.0)
    await first._handle_command(cmd)  # requires_confirmation: the command waits for the user
    await _interrupt_started(first, cmd, first.confirm(cmd.id, accept))
    first.close()

    second = runtime_factory(store)

    @second.reconcile("demo.ask_thing")
    async def reconcile_started(original: Message) -> CommandOutcomePayload:
        return CommandOutcomePayload(
            status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"reconciled": True}
        )

    await second._recover()
    await second.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["result"] == {"reconciled": True}
    assert payload["path"] == "asked"


async def test_recovery_prefers_reconcile_hook_when_handler_is_gone(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    """A hook that outlives its handler is consulted, not a presumed rolled-back transaction."""
    store = tmp_path / "reconcile-legacy.db"
    first = runtime_factory(store)
    gate = asyncio.Event()

    @first.reconcile("demo.do_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        raise AssertionError("nothing to recover while the handler runs")

    @first.tool("demo.do_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        await gate.wait()  # never completes: simulate a crash mid-effect
        return {}

    cmd = command("demo.do_thing", args={}, confidence=0.9)
    await _interrupt_started(first, cmd)
    first.close()

    second = runtime_factory(store)  # a later version no longer registers the handler

    @second.reconcile("demo.do_thing")
    async def reconcile_started(original: Message) -> CommandOutcomePayload:
        return CommandOutcomePayload(
            status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"reconciled": True}
        )

    await second._recover()
    await second.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["result"] == {"reconciled": True}


async def test_recovery_without_registrations_stays_conservative_for_out_of_store_effects(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    """With neither handler nor hook left, recovery never claims a rolled-back transaction.

    A create effect no longer implies the SDK store's transaction (#551): the write may live
    upstream, so a recovering version that registers nothing must stay conservative and ask
    for reconciliation rather than report "no effect applied" for a possibly-committed write.
    """
    store = tmp_path / "reconcile-none.db"
    first = runtime_factory(store)
    gate = asyncio.Event()

    @first.reconcile("demo.do_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        raise AssertionError("nothing to recover while the handler runs")

    @first.tool("demo.do_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        await gate.wait()  # never completes: simulate a crash mid-effect
        return {}

    cmd = command("demo.do_thing", args={}, confidence=0.9)
    await _interrupt_started(first, cmd)
    first.close()

    second = runtime_factory(store)  # a later version registers neither handler nor hook

    await second._recover()
    await second.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "failed"
    assert payload["detail"] == "interrupted; needs reconciliation"


async def test_pinned_policy_ignores_set_threshold(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    runtime._store.upsert_policy(
        PolicyEntry(
            tool="demo.do_thing",
            threshold=0.7,
            always_ask=False,
            pinned=True,
            origin=PolicyOrigin.USER,
        )
    )
    cmd = command(
        "policy.set_threshold",
        args={"tool": "demo.do_thing", "threshold": 0.1, "always_ask": True},
    )
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    entry = runtime._store.get_policy("demo.do_thing")
    assert entry is not None
    assert entry.threshold == 0.7
    assert entry.always_ask is False
    assert entry.pinned is True
    assert backend.outcome_posts()[-1]["payload"]["status"] == "rejected"


async def test_a_send_is_asked_whatever_the_confidence_or_a_learned_threshold(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """#1033: PPMA may push the send's threshold to 0, but a send never runs without the user."""
    sent: list[ToolCall] = []

    @runtime.reconcile("demo.mail_thing")
    async def went_out(executed: Message) -> CommandOutcomePayload:
        return CommandOutcomePayload(status=OutcomeStatus.EXECUTED, path=OutcomePath.ASKED)

    @runtime.tool("demo.mail_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        sent.append(call)
        return {"sent": True}

    learn = command(
        "policy.set_threshold",
        args={"tool": "demo.mail_thing", "threshold": 0.0, "always_ask": False},
    )
    await runtime._handle_command(learn)
    entry = runtime._store.get_policy("demo.mail_thing")
    assert entry is not None
    assert (entry.threshold, entry.always_ask, entry.origin) == (0.0, False, PolicyOrigin.LEARNED)

    cmd = command("demo.mail_thing", args={}, confidence=1.0)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert sent == []
    assert [pending.command_id for pending in runtime.pending_confirmations()] == [cmd.id]
    await runtime.confirm(cmd.id, accept)
    await runtime.deliver_outbox()
    assert len(sent) == 1
    payload = backend.outcome_posts()[-1]["payload"]
    assert (payload["status"], payload["path"]) == ("executed", "asked")


async def test_a_send_handler_needs_a_reconcile_hook_first(runtime: AppRuntime) -> None:
    """#1033 review F1: a send cannot be taken back, so recovery must be able to check it."""
    with pytest.raises(ValueError, match=r"reconcile\('demo.mail_thing'\) before tool\(\)"):
        runtime.tool("demo.mail_thing")
    with pytest.raises(ValueError, match=r"tool\(\)"):
        runtime.local_tool("demo.mail_thing")


async def test_set_threshold_updates_unpinned_policy(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    cmd = command(
        "policy.set_threshold",
        args={"tool": "demo.do_thing", "threshold": 0.3, "always_ask": True},
    )
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    entry = runtime._store.get_policy("demo.do_thing")
    assert entry is not None
    assert entry.threshold == 0.3
    assert entry.always_ask is True
    assert entry.origin is PolicyOrigin.LEARNED
    assert backend.outcome_posts()[-1]["payload"]["status"] == "executed"


async def test_seed_policy_refreshes_a_default_row_but_not_learned_or_user_rows(
    runtime: AppRuntime,
) -> None:
    """ADR-0045 point 2: a changed manifest default reaches untouched rows only."""
    store = runtime._store
    refreshed = PolicyEntry(tool="demo.do_thing", threshold=0.6)
    store.seed_policy([refreshed])
    row = store.get_policy("demo.do_thing")
    assert row is not None
    assert (row.threshold, row.origin) == (0.6, PolicyOrigin.DEFAULT)

    for origin, pinned, threshold in (
        (PolicyOrigin.LEARNED, False, 0.2),
        (PolicyOrigin.USER, True, 0.1),
    ):
        moved = PolicyEntry(tool="demo.do_thing", threshold=threshold, pinned=pinned, origin=origin)
        store.upsert_policy(moved)
        store.seed_policy([refreshed])
        assert store.get_policy("demo.do_thing") == moved


async def test_seed_policy_leaves_a_pinned_row_alone_whatever_its_origin(
    runtime: AppRuntime,
) -> None:
    """Invariant 11 is absolute: even a pinned row still at ``origin: default`` stays."""
    pinned = PolicyEntry(tool="demo.do_thing", threshold=0.1, pinned=True)
    runtime._store.upsert_policy(pinned)
    runtime._store.seed_policy([PolicyEntry(tool="demo.do_thing", threshold=0.85)])
    assert runtime._store.get_policy("demo.do_thing") == pinned


async def test_seed_policy_inserts_a_new_tool_at_its_manifest_default(
    runtime: AppRuntime,
) -> None:
    runtime._store.seed_policy([PolicyEntry(tool="demo.new_thing", threshold=0.5)])
    row = runtime._store.get_policy("demo.new_thing")
    assert row is not None
    assert (row.threshold, row.origin) == (0.5, PolicyOrigin.DEFAULT)


async def test_a_command_without_confidence_asks_even_on_a_just_do_it_row(
    runtime: AppRuntime, command: CommandFactory
) -> None:
    """ADR-0045 point 4: reading a missing confidence as 0.0 would auto-run at threshold 0."""
    tool = runtime.manifest.tool("demo.do_thing")
    assert tool is not None
    runtime._store.upsert_policy(
        PolicyEntry(tool=tool.name, threshold=0.0, pinned=True, origin=PolicyOrigin.USER)
    )
    cmd = command("demo.do_thing", confidence=0.9).model_copy(update={"confidence": None})
    assert runtime._route(cmd, tool) is OutcomePath.ASKED


async def test_an_effect_none_command_without_confidence_still_runs(
    runtime: AppRuntime, command: CommandFactory
) -> None:
    tool = runtime.manifest.tool("demo.query_thing")
    assert tool is not None
    cmd = command("demo.query_thing", confidence=0.9).model_copy(update={"confidence": None})
    assert runtime._route(cmd, tool) is OutcomePath.AUTO

    # A hand-built manifest can hold the wire-form string; it must read as `none` too.
    raw = tool.model_copy(update={"effect": "none"})
    assert runtime._route(cmd, raw) is OutcomePath.AUTO


async def test_registered_standard_command_executes(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    seen: list[dict[str, Any]] = []

    @runtime.standard("ui.notify")
    async def notify(call: ToolCall) -> dict[str, Any]:
        seen.append(call.args)
        return {"shown": True}

    cmd = command("ui.notify", args={"title": "Hi", "body": "there"})
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert seen == [{"title": "Hi", "body": "there", "link": None, "severity": "info"}]
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["path"] == "auto"


async def test_unsupported_standard_command_is_rejected(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    cmd = command("ui.deliver_brief", args={"title": "t", "body_markdown": "b"})
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert backend.outcome_posts()[-1]["payload"]["status"] == "rejected"


async def test_resources_read_returns_inline_content(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    @runtime.resource("demo://blob/{id}")
    async def reader(uri: str) -> str:
        return f"content of {uri}"

    cmd = command("resources.read", args={"uri": "demo://blob/42"})
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["path"] == "auto"
    assert payload["result"]["text"] == "content of demo://blob/42"


async def test_resources_read_unknown_uri_is_rejected(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    cmd = command("resources.read", args={"uri": "demo://nope/1"})
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert backend.outcome_posts()[-1]["payload"]["status"] == "rejected"


async def test_emit_rejects_invalid_payload(runtime: AppRuntime) -> None:
    with pytest.raises(jsonschema.ValidationError):
        await runtime.emit("demo.thing_happened", {"name": "x", "kcal": -1})


async def test_emit_rejects_undeclared_type(runtime: AppRuntime) -> None:
    with pytest.raises(ValueError, match="not declared"):
        await runtime.emit("demo.nope", {})


async def test_emit_posts_valid_event(runtime: AppRuntime, backend: Any) -> None:
    message = await runtime.emit(
        "demo.thing_happened", {"name": "x", "kcal": 10}, resources=["demo://blob/1"]
    )
    assert backend.event_posts() == []  # emit queues; the outbox loop delivers

    await runtime.deliver_outbox()

    events = backend.event_posts()
    assert len(events) == 1
    assert events[0]["id"] == message.id
    assert events[0]["type"] == "demo.thing_happened"
    assert events[0]["resources"][0]["uri"] == "demo://blob/1"


def test_manifest_cannot_declare_a_reserved_standard_event() -> None:
    """Why the runtime (not the manifest) is where an app reports a reserved standard event.

    ``AppManifest`` confines every ``emits`` entry to the app namespace, so an app can never
    declare ``user.correction`` even though the contract lets an app send it.
    """
    with pytest.raises(ValidationError, match="outside app namespace"):
        AppManifest(
            app="demo",
            version="0.1.0",
            display_name="Demo",
            emits=(
                EventTypeDecl(
                    type="user.correction",
                    description="A user assertion.",
                    payload_schema={"type": "object"},
                ),
            ),
        )


async def test_emit_accepts_registered_app_to_ppma_standard_event(
    runtime: AppRuntime, backend: Any
) -> None:
    """An app reports a reserved app-to-PPMA standard event the manifest cannot declare."""
    payload = {
        "text": "Meetings outrank workouts",
        "structured": {"kind": "preference", "rule": "meetings_outrank_workouts", "app": "demo"},
    }
    message = await runtime.emit("user.correction", payload)
    await runtime.deliver_outbox()

    events = backend.event_posts()
    assert len(events) == 1
    assert events[0]["id"] == message.id
    assert events[0]["type"] == "user.correction"
    assert events[0]["payload"] == payload
    assert check_inbound(Message.model_validate(events[0])) == []


async def test_emit_rejects_ppma_to_app_standard_event(runtime: AppRuntime) -> None:
    """An app may not post a message PPMA is supposed to send (invariant 4)."""
    with pytest.raises(ValueError, match="apps cannot emit"):
        await runtime.emit("ppma.memory_updated", {"view": "about_me", "version": 1})


async def test_emit_rejects_a_raw_command_outcome(runtime: AppRuntime) -> None:
    """Outcomes go through the runtime's reporter (one per command), never ``emit``."""
    payload = {"status": "executed", "path": "auto"}
    with pytest.raises(ValueError, match="reported by the runtime"):
        await runtime.emit("command.outcome", payload)


async def test_emit_validates_standard_event_payload(runtime: AppRuntime) -> None:
    with pytest.raises(ValidationError):
        await runtime.emit("user.correction", {})


async def test_queued_event_retries_with_the_same_id(runtime: AppRuntime, backend: Any) -> None:
    """A lost POST retries the same queued event; delivery mints no second id."""
    backend.fail_messages = True
    with runtime.transaction() as conn:
        message = runtime.queue_event(conn, "demo.thing_happened", {"name": "x", "kcal": 10})
    assert await runtime.deliver_outbox() == 0
    assert backend.event_posts() == []
    assert [row[1] for row in runtime._store.pending_messages()] == [message.id]

    backend.fail_messages = False
    assert await runtime.deliver_outbox() == 1

    events = backend.event_posts()
    assert len(events) == 1
    assert events[0]["id"] == message.id
    assert runtime._store.pending_messages() == []


async def test_emit_survives_restart_before_delivery(
    runtime_factory: RuntimeFactory,
    backend: Any,
    tmp_path: Path,
) -> None:
    store = tmp_path / "emit-restart.db"
    first = runtime_factory(store)
    backend.fail_messages = True
    message = await first.emit("demo.thing_happened", {"name": "x", "kcal": 10})
    assert await first.deliver_outbox() == 0
    first.close()

    backend.fail_messages = False
    second = runtime_factory(store)
    assert await second.deliver_outbox() == 1

    events = backend.event_posts()
    assert len(events) == 1
    assert events[0]["id"] == message.id


async def test_run_streams_a_command_and_posts_its_outcome(
    runtime: AppRuntime, backend: Any, command: CommandFactory, sse: Callable[..., bytes]
) -> None:
    calls: list[dict[str, Any]] = []

    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.args)
        return {"ok": True}

    cmd = command("demo.do_thing", args={"x": 1}, confidence=0.9)
    backend.stream_body = sse(cmd)

    task = asyncio.create_task(runtime.run())
    try:
        for _ in range(200):
            if backend.outcome_posts():
                break
            await asyncio.sleep(0.01)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    assert calls == [{"x": 1}]
    assert backend.outcome_posts()[0]["payload"]["status"] == "executed"
    assert any(request.url.path.endswith("/manifest") for request in backend.requests)


async def test_run_waits_for_ppma_to_come_up_before_registering(
    runtime: AppRuntime,
    backend: Any,
    command: CommandFactory,
    sse: Callable[..., bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An app started before PPMA keeps trying to register, then runs as usual."""
    monkeypatch.setattr("ppma_bridge.sdk.runtime.INITIAL_BACKOFF", 0.01)
    backend.manifest_down = 3

    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        return {"ok": True}

    backend.stream_body = sse(command("demo.do_thing", args={}, confidence=0.9))
    task = asyncio.create_task(runtime.run())
    try:
        for _ in range(300):
            if backend.outcome_posts() or task.done():
                break
            await asyncio.sleep(0.01)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    manifests = [r for r in backend.requests if r.url.path.endswith("/manifest")]
    assert len(manifests) == 4
    assert backend.outcome_posts()[0]["payload"]["status"] == "executed"


async def test_confirm_racing_the_expiry_sweep_reports_one_outcome(
    runtime: AppRuntime, backend: Any, command: CommandFactory, clock: ManualClock
) -> None:
    """A sweep that fires after a confirmed command runs must not add a second outcome."""

    @runtime.local_tool("demo.ask_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        clock.advance(timedelta(seconds=11))
        return {"done": True}

    cmd = command("demo.ask_thing", args={}, confidence=1.0, expires_in=10)
    await runtime._handle_command(cmd)
    await runtime.confirm(cmd.id, accept)
    await runtime._sweep_expired()  # the deadline passes mid-execution
    await runtime.deliver_outbox()

    outcomes = [p for p in backend.outcome_posts() if p["causation_id"] == cmd.id]
    assert len(outcomes) == 1
    assert outcomes[0]["payload"]["status"] == "executed"
    with pytest.raises(KeyError):
        await runtime.confirm(cmd.id, reject)


async def test_terminal_command_cannot_be_finished_twice(
    runtime: AppRuntime, command: CommandFactory
) -> None:
    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        return {}

    cmd = command("demo.do_thing", args={"x": 1}, confidence=0.9)
    await runtime._handle_command(cmd)
    record = runtime._store.get_command(cmd.space, cmd.id)
    assert record is not None
    assert record.state is CommandState.TERMINAL
    assert not runtime._store.record_terminal(
        cmd.space, cmd.id, "01J8Z0000000000000000000ZZ", "{}", CommandState.STARTED
    )
    assert [row[1] for row in runtime._store.pending_messages()] == [record.outcome_id]


async def test_restart_with_started_local_command_is_not_rerun(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    store = tmp_path / "local.db"
    first = runtime_factory(store)
    cmd = command("demo.do_thing", args={"x": 1}, confidence=0.9)
    assert first._store.insert_command_if_absent(
        cmd.space, cmd.id, cmd.type, CommandState.NEW, cmd.model_dump_json(), None
    )
    assert first._store.claim(cmd.space, cmd.id, CommandState.NEW, CommandState.STARTED)
    first.close()  # crash after the claim, mid-effect

    second = runtime_factory(store)
    calls: list[dict[str, Any]] = []

    @second.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        calls.append(call.args)
        return {}

    await second._recover()
    await second._handle_command(cmd)  # stream replay of the same command
    await second.deliver_outbox()

    assert calls == []
    outcomes = [p for p in backend.outcome_posts() if p["causation_id"] == cmd.id]
    assert outcomes[0]["payload"]["status"] == "failed"
    assert outcomes[0]["payload"]["detail"] == "interrupted before commit; no effect applied"


async def test_local_effect_commits_with_its_outcome(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """Finding 1: a local effect and its terminal outcome commit in one transaction."""
    with runtime.transaction() as conn:
        conn.execute("CREATE TABLE demo_rows (id TEXT PRIMARY KEY)")

    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        db.execute("INSERT INTO demo_rows (id) VALUES (?)", (call.command_id,))
        return {"ok": True}

    cmd = command("demo.do_thing", args={"x": 1}, confidence=0.9)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert _app_rows(runtime) == [cmd.id]
    assert backend.outcome_posts()[-1]["payload"]["status"] == "executed"


async def test_crash_between_local_effect_and_outcome_applies_no_effect(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Finding 1: a crash writing the terminal outcome rolls back the local effect."""

    class Boom(BaseException):
        """A stand-in for a crash mid-commit."""

    store_path = tmp_path / "atomic-crash.db"
    first = runtime_factory(store_path)
    with first.transaction() as conn:
        conn.execute("CREATE TABLE demo_rows (id TEXT PRIMARY KEY)")

    @first.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        db.execute("INSERT INTO demo_rows (id) VALUES (?)", (call.command_id,))
        return {"ok": True}

    def boom(*args: Any, **kwargs: Any) -> bool:
        raise Boom("terminal write crashed")

    monkeypatch.setattr(first._store, "write_terminal", boom)

    cmd = command("demo.do_thing", args={"x": 1}, confidence=0.9)
    with pytest.raises(Boom):
        await first._handle_command(cmd)
    first.close()

    second = runtime_factory(store_path)

    @second.local_tool("demo.do_thing")
    def handler_after_recovery(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        raise AssertionError("a recovered local command must not re-run")

    await second._recover()
    await second.deliver_outbox()

    assert _app_rows(second) == []
    record = second._store.get_command(cmd.space, cmd.id)
    assert record is not None
    assert record.state is CommandState.TERMINAL
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "failed"
    assert payload["detail"] == "interrupted before commit; no effect applied"


async def test_local_handler_exception_rolls_back_and_reports_failed(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """Finding 1: a local handler raising after a write leaves no effect and reports failed."""
    with runtime.transaction() as conn:
        conn.execute("CREATE TABLE demo_rows (id TEXT PRIMARY KEY)")

    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        db.execute("INSERT INTO demo_rows (id) VALUES (?)", (call.command_id,))
        raise RuntimeError("boom")

    cmd = command("demo.do_thing", args={"x": 1}, confidence=0.9)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert _app_rows(runtime) == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "failed"
    assert "boom" in payload["detail"]


async def test_a_failed_out_of_store_handler_is_resolved_by_its_reconcile_hook(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """A live handler that stops mid-effect leaves its effect state unknown (#551).

    The write may have applied upstream before the handler raised, so the runtime asks the
    world through the reconcile hook — exactly as crash recovery would — instead of recording
    a terminal failure for an effect that may have committed.
    """
    seen: list[str] = []

    @runtime.reconcile("demo.do_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        seen.append(original.id)
        return CommandOutcomePayload(
            status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"reconciled": True}
        )

    @runtime.tool("demo.do_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        raise RuntimeError("lost the provider response after the write")

    cmd = command("demo.do_thing", args={}, confidence=0.9)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert seen == [cmd.id]
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["result"] == {"reconciled": True}


async def test_a_failed_handler_whose_hook_also_fails_reports_the_handler_failure(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """When the hook cannot verify the effect either, the handler's failure is the cause."""
    seen: list[str] = []

    @runtime.reconcile("demo.do_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        seen.append(original.id)
        raise RuntimeError("the provider is unreachable")

    @runtime.tool("demo.do_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        raise ValueError("lost the provider response after the write")

    cmd = command("demo.do_thing", args={}, confidence=0.9)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert seen == [cmd.id]
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "failed"
    assert "lost the provider response" in payload["detail"]


async def test_a_failed_modified_handler_is_reconciled_with_the_executed_args(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """The hook verifies the write as it was made: with the args the user edited, not the
    command's originals, and the outcome keeps the asked path and the edit (#551).

    A hook like gcal's matches ``command.payload`` against the upstream record; handing it
    the original args after a modified write reports a failure for a write that landed
    exactly as the user edited it.
    """
    upstream: list[dict[str, Any]] = []
    seen: list[dict[str, Any]] = []

    @runtime.reconcile("demo.ask_thing")
    async def reconcile(executed: Message) -> CommandOutcomePayload:
        seen.append(dict(executed.payload))
        if seen[-1] == upstream[-1]:
            return CommandOutcomePayload(
                status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"reconciled": True}
            )
        return CommandOutcomePayload(
            status=OutcomeStatus.FAILED, path=OutcomePath.AUTO, detail="differs upstream"
        )

    @runtime.tool("demo.ask_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        upstream.append(dict(call.args))  # the provider write lands with the edited args
        raise RuntimeError("lost the provider response after the write")

    cmd = command("demo.ask_thing", args={"x": 1}, confidence=1.0)
    await runtime._handle_command(cmd)  # requires_confirmation: the command waits for the user
    await runtime.confirm(cmd.id, modify({"x": 2}))
    await runtime.deliver_outbox()

    assert seen == [{"x": 2}]
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "modified"
    assert payload["path"] == "asked"
    assert payload["result"] == {"reconciled": True}
    assert payload["modified_args"] == {"x": 2}


async def test_a_refusal_never_consults_the_reconcile_hook(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """A refusal asserts no effect was applied, so it is reported without reconciliation.

    Routing refusals through the hook would tax every pre-effect validation refusal with
    an upstream check; the contract instead puts the burden on the handler to refuse
    before starting any part of the effect (calls.Refused).
    """
    seen: list[str] = []

    @runtime.reconcile("demo.do_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        seen.append(original.id)
        return CommandOutcomePayload(status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO)

    @runtime.tool("demo.do_thing")
    async def handler(call: ToolCall) -> None:
        raise Refused("outside business hours")

    cmd = command("demo.do_thing", args={}, confidence=0.9)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert seen == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "rejected"
    assert payload["detail"] == "outside business hours"


async def test_a_hook_that_cannot_confirm_keeps_the_handler_failure_visible(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """A hook sees only the world; the handler's error is why the command stopped (#551).

    A pre-effect failure (auth, configuration, a plain bug) is invisible upstream, so a
    hook that reports "was not found" must not overwrite the handler's own failure.
    """

    @runtime.reconcile("demo.do_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        return CommandOutcomePayload(
            status=OutcomeStatus.FAILED,
            path=OutcomePath.AUTO,
            detail="Interrupted write was not found; it was not repeated.",
        )

    @runtime.tool("demo.do_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        raise RuntimeError("quota exceeded before any write")

    cmd = command("demo.do_thing", args={}, confidence=0.9)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "failed"
    assert "was not found" in payload["detail"]
    assert "RuntimeError: quota exceeded" in payload["detail"]


@pytest.mark.parametrize("edited_args", [{"x": 2}, {}])
async def test_recovery_reconciles_a_modified_write_with_the_executed_args(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
    edited_args: dict[str, Any],
) -> None:
    """A modify that crashed mid-write recovers what was actually written (#551).

    The edited args are claimed with the command, so recovery hands the hook the write
    the handler made and the outcome carries the edit, exactly as a live failure would —
    including an edit to empty args on a schema that allows them.
    """
    store = tmp_path / "reconcile-modified.db"
    first = runtime_factory(store)
    gate = asyncio.Event()

    @first.reconcile("demo.ask_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        raise AssertionError("nothing to recover while the handler runs")

    @first.tool("demo.ask_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        await gate.wait()  # never completes: simulate a crash mid-effect
        return {}

    cmd = command("demo.ask_thing", args={"x": 1}, confidence=1.0)
    await first._handle_command(cmd)  # requires_confirmation: the command waits for the user
    await _interrupt_started(first, cmd, first.confirm(cmd.id, modify(edited_args)))
    first.close()

    second = runtime_factory(store)
    seen: list[dict[str, Any]] = []

    @second.reconcile("demo.ask_thing")
    async def reconcile_started(executed: Message) -> CommandOutcomePayload:
        seen.append(dict(executed.payload))
        return CommandOutcomePayload(
            status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"reconciled": True}
        )

    await second._recover()
    await second.deliver_outbox()

    assert seen == [edited_args]
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "modified"
    assert payload["path"] == "asked"
    assert payload["modified_args"] == edited_args


async def test_reconcile_hooks_are_for_out_of_store_effects_only(runtime: AppRuntime) -> None:
    """A hook verifies an effect outside the SDK store; a none-effect tool has none (#551).

    Without the check, a hook mistakenly registered on a query tool would be consulted
    after a plain handler bug, and a hook reporting the world could record it 'executed'.
    """
    with pytest.raises(ValueError, match="not declared"):
        runtime.reconcile("demo.nonexistent")

    with pytest.raises(ValueError, match="no effect to reconcile"):
        runtime.reconcile("demo.query_thing")

    @runtime.reconcile("demo.sync_thing")
    async def external_hook(original: Message) -> CommandOutcomePayload:
        return CommandOutcomePayload(status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO)


async def test_recovery_records_the_path_a_modify_actually_took(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    """A modify only executes after a user confirmation, whatever the policy now says (#551).

    The recomputed route reads the current policy: a threshold learned while the app was
    down would relabel a confirmed edit as auto. The claimed route is the evidence.
    """
    store = tmp_path / "reconcile-path.db"
    first = runtime_factory(store)
    gate = asyncio.Event()

    @first.reconcile("demo.do_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        raise AssertionError("nothing to recover while the handler runs")

    @first.tool("demo.do_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        await gate.wait()  # never completes: simulate a crash mid-effect
        return {}

    cmd = command("demo.do_thing", args={"x": 1}, confidence=0.1)  # below 0.7: the app asks
    await first._handle_command(cmd)
    await _interrupt_started(first, cmd, first.confirm(cmd.id, modify({"x": 2})))
    first.close()

    second = runtime_factory(store)
    second._store.upsert_policy(
        PolicyEntry(
            tool="demo.do_thing",
            threshold=0.0,
            always_ask=False,
            pinned=False,
            origin=PolicyOrigin.LEARNED,
        )
    )

    @second.reconcile("demo.do_thing")
    async def reconcile_started(executed: Message) -> CommandOutcomePayload:
        return CommandOutcomePayload(
            status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"reconciled": True}
        )

    await second._recover()
    await second.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "modified"
    assert payload["path"] == "asked"
    assert payload["modified_args"] == {"x": 2}


async def test_recovery_records_the_path_an_accept_actually_took(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    """An accept only executes after a user confirmation too, modify is not special (#551).

    ``executed_args`` marks a modify; an accept leaves it empty, so the route itself must
    be claimed with the command — else a policy learned while the app was down relabels a
    confirmed accept as auto.
    """
    store = tmp_path / "reconcile-accept-path.db"
    first = runtime_factory(store)
    gate = asyncio.Event()

    @first.reconcile("demo.do_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        raise AssertionError("nothing to recover while the handler runs")

    @first.tool("demo.do_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        await gate.wait()  # never completes: simulate a crash mid-effect
        return {}

    cmd = command("demo.do_thing", args={"x": 1}, confidence=0.1)  # below 0.7: the app asks
    await first._handle_command(cmd)
    await _interrupt_started(first, cmd, first.confirm(cmd.id, accept))
    first.close()

    second = runtime_factory(store)
    second._store.upsert_policy(
        PolicyEntry(
            tool="demo.do_thing",
            threshold=0.0,
            always_ask=False,
            pinned=False,
            origin=PolicyOrigin.LEARNED,
        )
    )

    @second.reconcile("demo.do_thing")
    async def reconcile_started(executed: Message) -> CommandOutcomePayload:
        return CommandOutcomePayload(
            status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"reconciled": True}
        )

    await second._recover()
    await second.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["path"] == "asked"
    assert payload["modified_args"] is None


async def test_recovery_records_the_path_an_auto_run_actually_took(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    """The symmetry holds for auto: a policy tightened while down must not relabel it asked (#551).

    An auto-executed command that crashed mid-effect took the auto path; recomputing the
    route under a since-tightened policy would record a confirmation that never happened.
    """
    store = tmp_path / "reconcile-auto-path.db"
    first = runtime_factory(store)
    gate = asyncio.Event()

    @first.reconcile("demo.do_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        raise AssertionError("nothing to recover while the handler runs")

    @first.tool("demo.do_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        await gate.wait()  # never completes: simulate a crash mid-effect
        return {}

    cmd = command("demo.do_thing", args={"x": 1}, confidence=0.9)  # at 0.9: auto
    await _interrupt_started(first, cmd)
    first.close()

    second = runtime_factory(store)
    second._store.upsert_policy(
        PolicyEntry(
            tool="demo.do_thing",
            threshold=0.0,
            always_ask=True,
            pinned=False,
            origin=PolicyOrigin.LEARNED,
        )
    )

    @second.reconcile("demo.do_thing")
    async def reconcile_started(executed: Message) -> CommandOutcomePayload:
        return CommandOutcomePayload(
            status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"reconciled": True}
        )

    await second._recover()
    await second.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["path"] == "auto"


async def test_a_malformed_executed_args_row_does_not_stop_recovery(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    """One corrupted row must not stop the whole recovery loop (#551).

    ``executed_args`` is written in the claim's transaction, so valid rows always parse;
    bit-rot or a future writer could still leave a malformed one. Recovery reconciles
    that row's original command and continues with the rest.
    """
    store = tmp_path / "reconcile-badrow.db"
    first = runtime_factory(store)
    gate = asyncio.Event()

    @first.reconcile("demo.ask_thing")
    async def reconcile_ask(original: Message) -> CommandOutcomePayload:
        raise AssertionError("nothing to recover while the handler runs")

    @first.tool("demo.ask_thing")
    async def ask_handler(call: ToolCall) -> dict[str, Any]:
        await gate.wait()  # never completes: simulate a crash mid-effect
        return {}

    @first.reconcile("demo.do_thing")
    async def reconcile_do(original: Message) -> CommandOutcomePayload:
        raise AssertionError("nothing to recover while the handler runs")

    @first.tool("demo.do_thing")
    async def do_handler(call: ToolCall) -> dict[str, Any]:
        await gate.wait()  # never completes: simulate a crash mid-effect
        return {}

    corrupted = command("demo.ask_thing", args={"a": 1}, confidence=1.0)
    await first._handle_command(corrupted)
    await _interrupt_started(first, corrupted, first.confirm(corrupted.id, modify({"a": 2})))
    with first.transaction() as conn:
        conn.execute(
            "UPDATE commands SET executed_args = 'not-json' WHERE command_id = ?",
            (corrupted.id,),
        )
    plain = command("demo.do_thing", args={"b": 1}, confidence=0.9)
    await _interrupt_started(first, plain)
    first.close()

    second = runtime_factory(store)
    seen: list[dict[str, Any]] = []

    @second.reconcile("demo.ask_thing")
    async def reconcile_ask_started(executed: Message) -> CommandOutcomePayload:
        seen.append(dict(executed.payload))
        return CommandOutcomePayload(
            status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"reconciled": True}
        )

    @second.reconcile("demo.do_thing")
    async def reconcile_do_started(executed: Message) -> CommandOutcomePayload:
        seen.append(dict(executed.payload))
        return CommandOutcomePayload(
            status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"reconciled": True}
        )

    await second._recover()
    await second.deliver_outbox()

    assert seen == [{"a": 1}, {"b": 1}]  # the corrupted row falls back to the original command
    assert len(backend.outcome_posts()) == 2


async def test_a_malformed_path_row_does_not_stop_recovery(
    runtime_factory: RuntimeFactory,
    backend: Any,
    command: CommandFactory,
    tmp_path: Path,
) -> None:
    """A corrupted route value must not stop the loop either; the route is recomputed (#551).

    Like executed_args, the path column is written in the claim's transaction, so valid
    rows always hold 'auto' or 'asked' — bit-rot or a future writer could still leave a
    malformed one.
    """
    store = tmp_path / "reconcile-badpath.db"
    first = runtime_factory(store)
    gate = asyncio.Event()

    @first.reconcile("demo.do_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        raise AssertionError("nothing to recover while the handler runs")

    @first.tool("demo.do_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        await gate.wait()  # never completes: simulate a crash mid-effect
        return {}

    cmd = command("demo.do_thing", args={"x": 1}, confidence=0.9)  # at 0.9: auto
    await _interrupt_started(first, cmd)
    with first.transaction() as conn:
        conn.execute(
            "UPDATE commands SET path = 'neither' WHERE command_id = ?",
            (cmd.id,),
        )
    first.close()

    second = runtime_factory(store)

    @second.reconcile("demo.do_thing")
    async def reconcile_started(executed: Message) -> CommandOutcomePayload:
        return CommandOutcomePayload(
            status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result={"reconciled": True}
        )

    await second._recover()
    await second.deliver_outbox()

    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "executed"
    assert payload["path"] == "auto"  # recomputed: the default policy still routes it auto


async def test_tool_accepts_out_of_store_effect_with_reconcile_hook(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """A create/update/delete effect outside the SDK store runs through tool() (#551)."""
    calls: list[str] = []

    @runtime.reconcile("demo.do_thing")
    async def reconcile(original: Message) -> CommandOutcomePayload:
        raise AssertionError("nothing to recover while the handler runs")

    @runtime.tool("demo.do_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        calls.append(call.command_id)
        return {"ok": True}

    cmd = command("demo.do_thing", args={}, confidence=0.9)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert calls == [cmd.id]
    assert backend.outcome_posts()[-1]["payload"]["status"] == "executed"


async def test_tool_rejects_out_of_store_effect_without_reconcile_hook(
    runtime: AppRuntime,
) -> None:
    """tool() on a create/update/delete effect needs a reconcile() hook registered first (#551)."""
    with pytest.raises(ValueError, match="reconcile"):
        runtime.tool("demo.do_thing")
    with pytest.raises(ValueError, match="reconcile"):
        runtime.tool("demo.ask_thing")


async def test_local_tool_rejects_non_local_effect(runtime: AppRuntime) -> None:
    """Finding 1: local_tool() rejects none/external manifest tools."""
    with pytest.raises(ValueError, match=r"tool\(\)"):
        runtime.local_tool("demo.sync_thing")
    with pytest.raises(ValueError, match=r"tool\(\)"):
        runtime.local_tool("demo.query_thing")


async def test_invalid_app_args_rejected_before_asking(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """Finding 2: args violating the tool schema are rejected on arrival, before any ask."""
    calls: list[ToolCall] = []

    @runtime.tool("demo.send_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        calls.append(call)
        return {}

    cmd = command("demo.send_thing", args={"to": ""}, confidence=1.0)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert calls == []
    assert runtime.pending_confirmations() == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "rejected"
    assert payload["path"] == "auto"
    assert payload["detail"].startswith("invalid args:")


async def test_modify_with_invalid_args_stays_asking(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """Finding 2: an invalid modify raises before claiming; the command stays asking."""
    calls: list[ToolCall] = []

    @runtime.tool("demo.send_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        calls.append(call)
        return {"sent": True}

    cmd = command("demo.send_thing", args={"to": "a"}, confidence=1.0)
    await runtime._handle_command(cmd)
    assert [item.command_id for item in runtime.pending_confirmations()] == [cmd.id]

    with pytest.raises(jsonschema.ValidationError):
        await runtime.confirm(cmd.id, modify({}))
    assert calls == []
    assert [item.command_id for item in runtime.pending_confirmations()] == [cmd.id]

    await runtime.confirm(cmd.id, modify({"to": "x"}))
    await runtime.deliver_outbox()

    assert len(calls) == 1
    assert calls[0].command_id == cmd.id
    assert calls[0].args == {"to": "x"}
    assert backend.outcome_posts()[-1]["payload"]["status"] == "modified"


async def test_invalid_standard_args_rejected_on_arrival(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """Finding 2: invalid standard-command args are rejected on arrival, never queued as an ask."""
    seen: list[ToolCall] = []

    @runtime.standard("ui.notify")
    async def notify(call: ToolCall) -> dict[str, Any]:
        seen.append(call)
        return {}

    cmd = command("ui.notify", args={"body": "no title"})
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert seen == []
    assert runtime.pending_confirmations() == []
    payload = backend.outcome_posts()[-1]["payload"]
    assert payload["status"] == "rejected"
    assert payload["path"] == "auto"
    assert payload["detail"].startswith("invalid args:")


async def test_external_handler_receives_command_id(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """Finding 3: every handler receives the command id in its ToolCall."""
    calls: list[ToolCall] = []

    @runtime.tool("demo.sync_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        calls.append(call)
        return {"ok": True}

    cmd = command("demo.sync_thing", args={"x": 1}, confidence=0.9)
    await runtime._handle_command(cmd)
    await runtime.deliver_outbox()

    assert len(calls) == 1
    assert calls[0].command_id == cmd.id
    assert calls[0].tool == "demo.sync_thing"
    assert calls[0].args == {"x": 1}


async def test_modify_on_finished_command_is_not_pending(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """A finished command reports "not pending" before any edited args are validated."""

    @runtime.tool("demo.send_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        return {"sent": True}

    cmd = command("demo.send_thing", args={"to": "a"}, confidence=1.0)
    await runtime._handle_command(cmd)
    await runtime.confirm(cmd.id, reject)

    with pytest.raises(KeyError):
        await runtime.confirm(cmd.id, modify({}))


async def test_emit_carries_a_correlation_id(runtime: AppRuntime) -> None:
    message = await runtime.emit(
        "demo.thing_happened", {"name": "x", "kcal": 10}, correlation_id="imp-1"
    )
    assert message.correlation_id == "imp-1"
    plain = await runtime.emit("demo.thing_happened", {"name": "y", "kcal": 1})
    assert plain.correlation_id is None


async def test_emit_accepts_an_import_session(runtime: AppRuntime) -> None:
    started = await runtime.emit(
        "import.started", {"import_id": "imp-1", "source": "history"}, correlation_id="imp-1"
    )
    assert started.type == "import.started"
    assert started.correlation_id == "imp-1"
    finished = await runtime.emit("import.finished", {"import_id": "imp-1"}, correlation_id="imp-1")
    assert finished.payload == {"import_id": "imp-1"}


async def test_registered_manifest_lists_the_ui_commands_the_app_handles(
    runtime: AppRuntime, backend: Any, sse: Callable[..., bytes]
) -> None:
    """#738: PPMA must know an app takes ``ui.notify`` but not ``ui.ask``, so the manifest the
    runtime registers lists the ``ui.*`` handlers the app opted into."""

    @runtime.standard("ui.notify")
    async def notify(call: ToolCall) -> dict[str, Any]:
        return {}

    backend.stream_body = sse()
    task = asyncio.create_task(runtime.run())
    try:
        for _ in range(200):
            if any(r.url.path.endswith("/manifest") for r in backend.requests):
                break
            await asyncio.sleep(0.01)
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    request = next(r for r in backend.requests if r.url.path.endswith("/manifest"))
    sent = AppManifest.model_validate_json(request.content)
    assert sent.ui_commands == ("ui.notify",)


async def test_malformed_stream_frame_advances_cursor_and_preserves_following_commands(
    runtime: AppRuntime,
    backend: Any,
    command: CommandFactory,
    sse: Callable[..., bytes],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """An invalid SSE payload must not replay forever or block later commands."""
    received: list[int] = []

    @runtime.local_tool("demo.do_thing")
    def handler(call: ToolCall, db: sqlite3.Connection) -> dict[str, Any]:
        received.append(call.args["x"])
        return {"ok": True}

    first = command("demo.do_thing", args={"x": 1})
    second = command("demo.do_thing", args={"x": 2})
    bad = b"id: 2\nevent: command\ndata: {not valid JSON}\n\n"
    backend.stream_body = sse(first, ids=["1"]) + bad + sse(second, ids=["3"])

    task = asyncio.create_task(runtime._stream_loop())
    try:
        for _ in range(200):
            if runtime._store.get_last_event_id(runtime._space) == "3":
                break
            await asyncio.sleep(0.01)
        assert runtime._store.get_last_event_id(runtime._space) == "3"
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task

    assert received == [1, 2]
    assert "id='2'" in caplog.text


async def test_a_replaced_manifest_validates_commands_and_is_sent_on_demand(
    runtime: AppRuntime, backend: Any, command: CommandFactory
) -> None:
    """An app whose tools describe its configuration swaps its manifest while running (#1702):
    the new declaration routes and validates commands at once, seeds policy for a new tool, and
    reaches PPMA when the app asks; another app's manifest is refused."""
    named = ToolDecl(
        name="demo.named_thing",
        description="Only the configured names are accepted.",
        effect=ToolEffect.NONE,
        reversible=True,
        default_threshold=0.0,
        input_schema={
            "type": "object",
            "properties": {"name": {"enum": ["configured"]}},
            "required": ["name"],
            "additionalProperties": False,
        },
    )
    changed = DEMO_MANIFEST.model_copy(update={"tools": (*DEMO_MANIFEST.tools, named)})
    with pytest.raises(ValueError, match="app identity"):
        runtime.replace_manifest(changed.model_copy(update={"app": "other"}))
    assert runtime.manifest.tool("demo.named_thing") is None

    runtime.replace_manifest(changed)
    assert runtime.manifest.tool("demo.named_thing") is named
    policy = runtime._store.get_policy("demo.named_thing")
    assert policy is not None
    assert policy.threshold == 0.0

    seen: list[ToolCall] = []

    @runtime.tool("demo.named_thing")
    async def handler(call: ToolCall) -> dict[str, Any]:
        seen.append(call)
        return {}

    await runtime._handle_command(command("demo.named_thing", args={"name": "unknown"}))
    await runtime._handle_command(command("demo.named_thing", args={"name": "configured"}))
    await runtime.deliver_outbox()
    assert [call.args for call in seen] == [{"name": "configured"}]
    statuses = [post["payload"]["status"] for post in backend.outcome_posts()[-2:]]
    assert statuses == ["rejected", "executed"]

    await runtime.register()
    sent = backend.requests[-1]
    assert sent.method == "PUT"
    assert sent.url.path.endswith("/apps/demo/manifest")
    body = json.loads(sent.content)
    assert [tool["name"] for tool in body["tools"]][-1] == "demo.named_thing"
