"""The connector's tools: run one PPMA command against the store and say what changed.

The App SDK applies the execution policy (a command below its tool's threshold is asked through
the dialog loop, `dialogs.py`) and reports the one outcome, so this module only validates the
arguments, calls the store and adopts the change. EventKit calls are synchronous, so the write
tools are ``runtime.local_tool`` handlers: the change and the command's outcome commit together.
A domain refusal (an item outside PPMA's own calendar or list, a missing item) raises the SDK's
``Refused``, which the runtime reports as ``rejected`` — the assertion that nothing was applied.
"""

import asyncio
import sqlite3
from datetime import datetime, timedelta
from typing import Any, Self

from ppma_bridge.sdk import AppRuntime, Refused, ToolCall
from ppma_bridge.sdk.dialogs import Asker, severity_kind
from pydantic import Field, model_validator

from ppma_contracts.base import ContractModel, NonEmptyStr, UtcDatetime
from ppma_eventkit import local_state
from ppma_eventkit.manifest import APP
from ppma_eventkit.store import Event, NotFound, NotPpmaItem, Reminder, Store
from ppma_eventkit.sync import event_payload, reminder_payload


class _Span(ContractModel):
    start: UtcDatetime
    end: UtcDatetime

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self


class AddBlock(_Span):
    title: NonEmptyStr
    location: str | None = None
    calendar_id: str | None = None


class MoveBlock(_Span):
    id: NonEmptyStr


class ById(ContractModel):
    id: NonEmptyStr


class AddReminder(ContractModel):
    title: NonEmptyStr
    due: UtcDatetime | None = None


class FreeTime(_Span):
    min_minutes: int = Field(default=30, ge=1)


def free_slots(events: list[Event], span: FreeTime) -> list[dict[str, str]]:
    """Gaps of at least ``min_minutes`` between timed events inside the span."""
    busy = sorted((max(e.start, span.start), min(e.end, span.end)) for e in events if not e.all_day)
    slots, cursor = [], span.start
    for start, end in [*busy, (span.end, span.end)]:
        if start - cursor >= timedelta(minutes=span.min_minutes):
            slots.append({"start": cursor.isoformat(), "end": start.isoformat()})
        cursor = max(cursor, end)
    return slots


def adopt(
    conn: sqlite3.Connection,
    state: local_state.State,
    command_id: str,
    *,
    item: Event | Reminder | None = None,
    removed: str | None = None,
) -> None:
    """Put a command's own change into the saved snapshot, so it is never reported as news."""
    state.writes += 1
    if item is not None:
        if isinstance(item, Event):
            local_state.put_event(conn, item)
            if item.id not in state.snapshot.events:
                state.created_by[item.id] = command_id
                local_state.set_created_by(conn, item.id, command_id)
            state.snapshot.events[item.id] = item
        else:
            local_state.put_reminder(conn, item)
            if item.id not in state.snapshot.reminders:
                state.created_by[item.id] = command_id
                local_state.set_created_by(conn, item.id, command_id)
            state.snapshot.reminders[item.id] = item
    if removed is not None:
        state.snapshot.events.pop(removed, None)
        state.snapshot.reminders.pop(removed, None)
        state.created_by.pop(removed, None)
        local_state.delete_item(conn, removed)


def register(
    runtime: AppRuntime,
    store: Store,
    state: local_state.State,
    asker: Asker,
) -> None:
    """Register this connector's tools and its ``ui.notify`` command on ``runtime``."""

    @runtime.local_tool("eventkit.add_block")
    def add_block(call: ToolCall, conn: sqlite3.Connection) -> dict[str, Any]:
        args = AddBlock.model_validate(call.args)
        try:
            event = store.add_event(
                args.title, args.start, args.end, args.location, args.calendar_id
            )
        except (NotPpmaItem, NotFound) as exc:
            raise Refused(str(exc)) from exc
        adopt(conn, state, call.command_id, item=event)
        return event_payload(event)

    @runtime.local_tool("eventkit.move_block")
    def move_block(call: ToolCall, conn: sqlite3.Connection) -> dict[str, Any]:
        args = MoveBlock.model_validate(call.args)
        try:
            event = store.move_event(args.id, args.start, args.end)
        except (NotPpmaItem, NotFound) as exc:
            raise Refused(str(exc)) from exc
        adopt(conn, state, call.command_id, item=event)
        return event_payload(event)

    @runtime.local_tool("eventkit.remove_block")
    def remove_block(call: ToolCall, conn: sqlite3.Connection) -> dict[str, Any]:
        item_id = ById.model_validate(call.args).id
        try:
            store.remove_event(item_id)
        except (NotPpmaItem, NotFound) as exc:
            raise Refused(str(exc)) from exc
        adopt(conn, state, call.command_id, removed=item_id)
        return {"id": item_id}

    @runtime.local_tool("eventkit.add_reminder")
    def add_reminder(call: ToolCall, conn: sqlite3.Connection) -> dict[str, Any]:
        args = AddReminder.model_validate(call.args)
        reminder = store.add_reminder(args.title, args.due)
        adopt(conn, state, call.command_id, item=reminder)
        return reminder_payload(reminder)

    @runtime.local_tool("eventkit.complete_reminder")
    def complete_reminder(call: ToolCall, conn: sqlite3.Connection) -> dict[str, Any]:
        try:
            reminder = store.complete_reminder(ById.model_validate(call.args).id)
        except (NotPpmaItem, NotFound) as exc:
            raise Refused(str(exc)) from exc
        adopt(conn, state, call.command_id, item=reminder)
        return reminder_payload(reminder)

    @runtime.local_tool("eventkit.remove_reminder")
    def remove_reminder(call: ToolCall, conn: sqlite3.Connection) -> dict[str, Any]:
        item_id = ById.model_validate(call.args).id
        try:
            store.remove_reminder(item_id)
        except (NotPpmaItem, NotFound) as exc:
            raise Refused(str(exc)) from exc
        adopt(conn, state, call.command_id, removed=item_id)
        return {"id": item_id}

    @runtime.tool("eventkit.find_free_time")
    async def find_free_time(call: ToolCall) -> dict[str, Any]:
        span = FreeTime.model_validate(call.args)
        events = await asyncio.to_thread(store.events, span.start, span.end)
        return {"slots": free_slots(events, span)}

    @runtime.standard("ui.notify")
    async def notify(call: ToolCall) -> dict[str, Any]:
        severity = call.args.get("severity")
        await asker.notify(
            str(call.args.get("title", "")),
            str(call.args.get("body", "")),
            kind=severity_kind(str(severity) if severity is not None else None),
            app=APP,
            ref=call.command_id,
        )
        return {"shown": True}


def seconds_left(expires_at: datetime | None, now: datetime, cap: float) -> float:
    """Seconds until a command's deadline, or ``cap`` when it has none; never below one second."""
    if expires_at is None:
        return cap
    return max(1.0, min((expires_at - now).total_seconds(), cap))
