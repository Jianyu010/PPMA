"""The connector's tools: run one PPMA command against the store and say what changed.

Graph writes cannot commit with their outcome (the effect is upstream, not in the SDK store),
so each write tool registers a ``reconcile`` hook before its handler (#898): a command
interrupted mid-effect — a crash, or a handler that raised after writing — is resolved by
asking the world what landed, never by running the handler again. Graph assigns ids, so a
create carries its command's id as a marker and the hook finds it by that marker. The App SDK
still owns the execution policy (a command below its tool's threshold waits in the dialog
loop), at-most-once handling and the one durable outcome; a domain refusal raises ``Refused``,
which the SDK reports as ``rejected`` — the assertion that nothing was applied.
"""

import sqlite3
from datetime import datetime, timedelta
from typing import Annotated, Any, Self

from ppma_bridge.sdk import AppRuntime, Refused, ToolCall
from ppma_bridge.sdk.dialogs import Asker, severity_kind
from pydantic import AfterValidator, Field, model_validator

from ppma_contracts.base import ContractModel, NonEmptyStr, UtcDatetime
from ppma_contracts.envelope import Message
from ppma_contracts.standard import CommandOutcomePayload, OutcomePath, OutcomeStatus
from ppma_outlook import local_state
from ppma_outlook.manifest import APP
from ppma_outlook.store import Event, NotFound, NotPpmaItem, Store, Task
from ppma_outlook.sync import event_payload, task_payload


def _whole_seconds(value: datetime) -> datetime:
    """The store keeps whole seconds (Graph's ``dateTime`` has no fraction); a command's
    sub-second precision would not survive the round trip, so it is dropped here — the
    args, the adopted snapshot and the reconcile comparison then all agree."""
    return value.replace(microsecond=0)


WholeSeconds = Annotated[UtcDatetime, AfterValidator(_whole_seconds)]
"""A command time at the whole-second precision the store keeps."""


class _Span(ContractModel):
    start: WholeSeconds
    end: WholeSeconds

    @model_validator(mode="after")
    def _ordered(self) -> Self:
        if self.end <= self.start:
            raise ValueError("end must be after start")
        return self


class AddBlock(_Span):
    title: NonEmptyStr
    location: str | None = None


class MoveBlock(_Span):
    id: NonEmptyStr


class ById(ContractModel):
    id: NonEmptyStr


class AddReminder(ContractModel):
    title: NonEmptyStr
    due: WholeSeconds | None = None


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
    item: Event | Task | None = None,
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
            local_state.put_task(conn, item)
            if item.id not in state.snapshot.tasks:
                state.created_by[item.id] = command_id
                local_state.set_created_by(conn, item.id, command_id)
            state.snapshot.tasks[item.id] = item
    if removed is not None:
        state.snapshot.events.pop(removed, None)
        state.snapshot.tasks.pop(removed, None)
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


def register(
    runtime: AppRuntime,
    store: Store,
    state: local_state.State,
    asker: Asker,
) -> None:
    """Register this connector's tools, their reconcile hooks, and ``ui.notify``."""

    @runtime.reconcile("outlook.add_block")
    async def reconcile_add_block(command: Message) -> CommandOutcomePayload:
        """A create that died before its outcome: the marker says whether it landed."""
        found = await store.find_event_by_command(command.id)
        if found is None:
            return _not_repeated("Calendar write")
        with runtime.transaction() as conn:
            adopt(conn, state, command.id, item=found)
        return _executed(event_payload(found))

    @runtime.tool("outlook.add_block")
    async def add_block(call: ToolCall) -> dict[str, Any]:
        args = AddBlock.model_validate(call.args)
        event = await store.add_event(
            args.title, args.start, args.end, args.location, call.command_id
        )
        with runtime.transaction() as conn:
            adopt(conn, state, call.command_id, item=event)
        return event_payload(event)

    @runtime.reconcile("outlook.move_block")
    async def reconcile_move_block(command: Message) -> CommandOutcomePayload:
        """A move that died mid-effect: executed only if the new span is what landed."""
        args = MoveBlock.model_validate(command.payload)
        found = await store.event(args.id)
        if found is None or not found.ppma or (found.start, found.end) != (args.start, args.end):
            return _not_repeated("Calendar move")
        with runtime.transaction() as conn:
            adopt(conn, state, command.id, item=found)
        return _executed(event_payload(found))

    @runtime.tool("outlook.move_block")
    async def move_block(call: ToolCall) -> dict[str, Any]:
        args = MoveBlock.model_validate(call.args)
        try:
            event = await store.move_event(args.id, args.start, args.end)
        except (NotPpmaItem, NotFound) as exc:
            raise Refused(str(exc)) from exc
        with runtime.transaction() as conn:
            adopt(conn, state, call.command_id, item=event)
        return event_payload(event)

    @runtime.reconcile("outlook.remove_block")
    async def reconcile_remove_block(command: Message) -> CommandOutcomePayload:
        """A delete is done when the item is gone; still there means it never landed."""
        item_id = ById.model_validate(command.payload).id
        if await store.event(item_id) is not None:
            return _not_repeated("Calendar delete")
        with runtime.transaction() as conn:
            adopt(conn, state, command.id, removed=item_id)
        return _executed({"id": item_id})

    @runtime.tool("outlook.remove_block")
    async def remove_block(call: ToolCall) -> dict[str, Any]:
        item_id = ById.model_validate(call.args).id
        try:
            await store.remove_event(item_id)
        except (NotPpmaItem, NotFound) as exc:
            raise Refused(str(exc)) from exc
        with runtime.transaction() as conn:
            adopt(conn, state, call.command_id, removed=item_id)
        return {"id": item_id}

    @runtime.reconcile("outlook.add_reminder")
    async def reconcile_add_reminder(command: Message) -> CommandOutcomePayload:
        """A create that died before its outcome: the extension says whether it landed."""
        found = await store.find_task_by_command(command.id)
        if found is None:
            return _not_repeated("To Do write")
        with runtime.transaction() as conn:
            adopt(conn, state, command.id, item=found)
        return _executed(task_payload(found))

    @runtime.tool("outlook.add_reminder")
    async def add_reminder(call: ToolCall) -> dict[str, Any]:
        args = AddReminder.model_validate(call.args)
        task = await store.add_task(args.title, args.due, call.command_id)
        with runtime.transaction() as conn:
            adopt(conn, state, call.command_id, item=task)
        return task_payload(task)

    @runtime.reconcile("outlook.complete_reminder")
    async def reconcile_complete_reminder(command: Message) -> CommandOutcomePayload:
        """A completion that died mid-effect: executed only if the task is done upstream."""
        item_id = ById.model_validate(command.payload).id
        known = state.snapshot.tasks.get(item_id)
        found = await store.task(item_id, known.list_id) if known is not None else None
        if found is None or not found.completed:
            return _not_repeated("To Do completion")
        with runtime.transaction() as conn:
            adopt(conn, state, command.id, item=found)
        return _executed(task_payload(found))

    @runtime.tool("outlook.complete_reminder")
    async def complete_reminder(call: ToolCall) -> dict[str, Any]:
        try:
            task = await store.complete_task(ById.model_validate(call.args).id)
        except (NotPpmaItem, NotFound) as exc:
            raise Refused(str(exc)) from exc
        with runtime.transaction() as conn:
            adopt(conn, state, call.command_id, item=task)
        return task_payload(task)

    @runtime.reconcile("outlook.remove_reminder")
    async def reconcile_remove_reminder(command: Message) -> CommandOutcomePayload:
        """A delete is done when the task is gone; still there means it never landed."""
        item_id = ById.model_validate(command.payload).id
        known = state.snapshot.tasks.get(item_id)
        found = await store.task(item_id, known.list_id) if known is not None else None
        if found is not None:
            return _not_repeated("To Do delete")
        with runtime.transaction() as conn:
            adopt(conn, state, command.id, removed=item_id)
        return _executed({"id": item_id})

    @runtime.tool("outlook.remove_reminder")
    async def remove_reminder(call: ToolCall) -> dict[str, Any]:
        item_id = ById.model_validate(call.args).id
        try:
            await store.remove_task(item_id)
        except (NotPpmaItem, NotFound) as exc:
            raise Refused(str(exc)) from exc
        with runtime.transaction() as conn:
            adopt(conn, state, call.command_id, removed=item_id)
        return {"id": item_id}

    @runtime.tool("outlook.find_free_time")
    async def find_free_time(call: ToolCall) -> dict[str, Any]:
        span = FreeTime.model_validate(call.args)
        events = await store.events(span.start, span.end)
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
