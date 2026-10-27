"""The connector's tools: run one PPMA command against the store and say what changed.

The App SDK applies the execution policy (a command below its tool's threshold is asked through
the dialog loop, `dialogs.py`) and reports the one outcome, so this module only validates the
arguments, calls the store and adopts the change. A domain refusal (an item outside PPMA's own
calendar or list, a missing item) raises the SDK's ``Refused``, which the runtime reports as
``rejected`` — the assertion that nothing was applied.

A move, a delete and a completion are ``runtime.tool`` handlers with a ``reconcile`` hook
registered before them (#630): the EventKit call runs off the event loop and its effect cannot
commit with the outcome, so a command interrupted mid-effect — a crash, or a handler that raised
after writing — is resolved by reading the item back, never by running the handler again. The two
creates stay ``runtime.local_tool`` handlers, where the change and the outcome commit together:
EventKit gives an item no invisible field to carry its command's id, so a hook could not tell
whether an interrupted create landed (#1727).
"""

import asyncio
import sqlite3
from contextlib import AbstractAsyncContextManager, nullcontext
from datetime import datetime, timedelta
from typing import Any, Self

from ppma_bridge.sdk import AppRuntime, Refused, ToolCall
from ppma_bridge.sdk.dialogs import Asker, severity_kind
from pydantic import Field, model_validator

from ppma_contracts.base import ContractModel, NonEmptyStr, UtcDatetime
from ppma_contracts.envelope import Message
from ppma_contracts.standard import CommandOutcomePayload, OutcomePath, OutcomeStatus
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


def _executed(result: dict[str, Any]) -> CommandOutcomePayload:
    return CommandOutcomePayload(
        status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result=result
    )


def _not_repeated(what: str) -> CommandOutcomePayload:
    """The outcome for an interrupted write that did not land: failed, never re-run."""
    return CommandOutcomePayload(
        status=OutcomeStatus.FAILED,
        path=OutcomePath.AUTO,
        detail=f"Interrupted {what} was not repeated.",
    )


def _same_instant(a: datetime, b: datetime) -> bool:
    """EventKit keeps times as a float of seconds, so a round trip may shift a microsecond."""
    return abs((a - b).total_seconds()) < 0.001


def register(
    runtime: AppRuntime,
    store: Store,
    state: local_state.State,
    asker: Asker,
    lock: AbstractAsyncContextManager[Any] | None = None,
) -> None:
    """Register this connector's tools, their reconcile hooks, and ``ui.notify``.

    ``lock`` is the connector's poll lock: an EventKit write and its adoption hold it, so a poll
    never reads the store between the two and reports PPMA's own change as news.
    """
    serial: AbstractAsyncContextManager[Any] = lock if lock is not None else nullcontext()

    # Creates stay local_tool: no marker on an EventKit item to reconcile them by (#1727).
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

    @runtime.reconcile("eventkit.move_block")
    async def reconcile_move_block(command: Message) -> CommandOutcomePayload:
        """A move that died mid-effect: executed only if the new span is what landed.

        Today's write scope is not asked: the handler checked it before writing, and a scope not
        read yet after a restart (or switched off since) would turn a landed move into a failure.
        """
        args = MoveBlock.model_validate(command.payload)
        async with serial:
            found = await asyncio.to_thread(store.event, args.id)
            if (
                found is None
                or not _same_instant(found.start, args.start)
                or not _same_instant(found.end, args.end)
            ):
                return _not_repeated("Calendar move")
            with runtime.transaction() as conn:
                adopt(conn, state, command.id, item=found)
        return _executed(event_payload(found))

    @runtime.tool("eventkit.move_block")
    async def move_block(call: ToolCall) -> dict[str, Any]:
        args = MoveBlock.model_validate(call.args)
        async with serial:
            try:
                event = await asyncio.to_thread(store.move_event, args.id, args.start, args.end)
            except (NotPpmaItem, NotFound) as exc:
                raise Refused(str(exc)) from exc
            with runtime.transaction() as conn:
                adopt(conn, state, call.command_id, item=event)
        return event_payload(event)

    @runtime.reconcile("eventkit.remove_block")
    async def reconcile_remove_block(command: Message) -> CommandOutcomePayload:
        """A delete is done when the item is gone; still there means it never landed."""
        item_id = ById.model_validate(command.payload).id
        async with serial:
            if await asyncio.to_thread(store.event, item_id) is not None:
                return _not_repeated("Calendar delete")
            with runtime.transaction() as conn:
                adopt(conn, state, command.id, removed=item_id)
        return _executed({"id": item_id})

    @runtime.tool("eventkit.remove_block")
    async def remove_block(call: ToolCall) -> dict[str, Any]:
        item_id = ById.model_validate(call.args).id
        async with serial:
            try:
                await asyncio.to_thread(store.remove_event, item_id)
            except (NotPpmaItem, NotFound) as exc:
                raise Refused(str(exc)) from exc
            with runtime.transaction() as conn:
                adopt(conn, state, call.command_id, removed=item_id)
        return {"id": item_id}

    @runtime.local_tool("eventkit.add_reminder")
    def add_reminder(call: ToolCall, conn: sqlite3.Connection) -> dict[str, Any]:
        args = AddReminder.model_validate(call.args)
        reminder = store.add_reminder(args.title, args.due)
        adopt(conn, state, call.command_id, item=reminder)
        return reminder_payload(reminder)

    @runtime.reconcile("eventkit.complete_reminder")
    async def reconcile_complete_reminder(command: Message) -> CommandOutcomePayload:
        """A completion that died mid-effect: executed only if the reminder is done."""
        item_id = ById.model_validate(command.payload).id
        async with serial:
            found = await asyncio.to_thread(store.reminder, item_id)
            if found is None or not found.completed:
                return _not_repeated("Reminders completion")
            with runtime.transaction() as conn:
                adopt(conn, state, command.id, item=found)
        return _executed(reminder_payload(found))

    @runtime.tool("eventkit.complete_reminder")
    async def complete_reminder(call: ToolCall) -> dict[str, Any]:
        item_id = ById.model_validate(call.args).id
        async with serial:
            try:
                reminder = await asyncio.to_thread(store.complete_reminder, item_id)
            except (NotPpmaItem, NotFound) as exc:
                raise Refused(str(exc)) from exc
            with runtime.transaction() as conn:
                adopt(conn, state, call.command_id, item=reminder)
        return reminder_payload(reminder)

    @runtime.reconcile("eventkit.remove_reminder")
    async def reconcile_remove_reminder(command: Message) -> CommandOutcomePayload:
        """A delete is done when the reminder is gone; still there means it never landed."""
        item_id = ById.model_validate(command.payload).id
        async with serial:
            if await asyncio.to_thread(store.reminder, item_id) is not None:
                return _not_repeated("Reminders delete")
            with runtime.transaction() as conn:
                adopt(conn, state, command.id, removed=item_id)
        return _executed({"id": item_id})

    @runtime.tool("eventkit.remove_reminder")
    async def remove_reminder(call: ToolCall) -> dict[str, Any]:
        item_id = ById.model_validate(call.args).id
        async with serial:
            try:
                await asyncio.to_thread(store.remove_reminder, item_id)
            except (NotPpmaItem, NotFound) as exc:
                raise Refused(str(exc)) from exc
            with runtime.transaction() as conn:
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
