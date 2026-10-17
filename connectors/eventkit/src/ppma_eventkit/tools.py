"""Run one PPMA command against the store and say how it turned out (docs/contract.md §4, §6).

Execution policy (ADR-0006): a command runs on its own when its calibrated confidence reaches the
tool's threshold. The connector has no way to ask the user yet, so a command below the threshold
is rejected with that reason, never run. Writes touch only PPMA's own calendar and list.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Self

from pydantic import Field, ValidationError, model_validator

from ppma_contracts.base import ContractModel, NonEmptyStr, UtcDatetime
from ppma_contracts.envelope import Message
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import CommandOutcomePayload, OutcomePath, OutcomeStatus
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


class MoveBlock(_Span):
    id: NonEmptyStr


class ById(ContractModel):
    id: NonEmptyStr


class AddReminder(ContractModel):
    title: NonEmptyStr
    due: UtcDatetime | None = None


class FreeTime(_Span):
    min_minutes: int = Field(default=30, ge=1)


@dataclass(frozen=True)
class Done:
    """A command's outcome plus what it changed, so the snapshot can absorb it (no echo)."""

    outcome: CommandOutcomePayload
    item: Event | Reminder | None = None
    removed: str | None = None


def _outcome(status: OutcomeStatus, *, result: Any = None, detail: str | None = None) -> Done:
    return Done(
        CommandOutcomePayload(status=status, path=OutcomePath.AUTO, result=result, detail=detail)
    )


def free_slots(events: list[Event], span: FreeTime) -> list[dict[str, str]]:
    """Gaps of at least ``min_minutes`` between timed events inside the span."""
    busy = sorted((max(e.start, span.start), min(e.end, span.end)) for e in events if not e.all_day)
    slots, cursor = [], span.start
    for start, end in [*busy, (span.end, span.end)]:
        if start - cursor >= timedelta(minutes=span.min_minutes):
            slots.append({"start": cursor.isoformat(), "end": start.isoformat()})
        cursor = max(cursor, end)
    return slots


class Executor:
    """Validate, apply the policy, run the tool."""

    def __init__(self, store: Store, manifest: AppManifest, clock: Callable[[], datetime]) -> None:
        self.store = store
        self.manifest = manifest
        self.clock = clock

    def run(self, command: Message) -> Done:
        """Always an outcome, never an exception: an unanswered command would stall the stream."""
        try:
            return self._run(command)
        except Exception as exc:
            return _outcome(OutcomeStatus.FAILED, detail=f"{type(exc).__name__}: {exc}")

    def _run(self, command: Message) -> Done:
        tool = self.manifest.tool(command.type)
        if tool is None:
            return _outcome(OutcomeStatus.REJECTED, detail=f"{APP} has no tool {command.type}.")
        if command.expires_at is not None and self.clock() >= command.expires_at:
            return _outcome(OutcomeStatus.EXPIRED, detail="The command arrived after its deadline.")
        confidence = command.confidence or 0.0
        if confidence < tool.default_threshold:
            return _outcome(
                OutcomeStatus.REJECTED,
                detail=(
                    f"Confidence {confidence:.2f} is below this tool's threshold "
                    f"{tool.default_threshold:.2f}, and the connector cannot ask the user yet."
                ),
            )
        try:
            return self._apply(command.type.removeprefix(f"{APP}."), command.payload)
        except ValidationError as exc:
            return _outcome(OutcomeStatus.REJECTED, detail=f"Invalid arguments: {exc.errors()}")
        except (NotPpmaItem, NotFound) as exc:
            return _outcome(OutcomeStatus.REJECTED, detail=str(exc))
        except Exception as exc:  # the store's own failure: report it, never crash the stream
            return _outcome(OutcomeStatus.FAILED, detail=f"{type(exc).__name__}: {exc}")

    def _apply(self, name: str, args: dict[str, Any]) -> Done:
        store = self.store
        if name == "add_block":
            a = AddBlock.model_validate(args)
            event = store.add_event(a.title, a.start, a.end, a.location)
            return Done(_executed(event_payload(event)), item=event)
        if name == "move_block":
            m = MoveBlock.model_validate(args)
            event = store.move_event(m.id, m.start, m.end)
            return Done(_executed(event_payload(event)), item=event)
        if name == "remove_block":
            item_id = ById.model_validate(args).id
            store.remove_event(item_id)
            return Done(_executed({"id": item_id}), removed=item_id)
        if name == "add_reminder":
            r = AddReminder.model_validate(args)
            reminder = store.add_reminder(r.title, r.due)
            return Done(_executed(reminder_payload(reminder)), item=reminder)
        if name == "complete_reminder":
            reminder = store.complete_reminder(ById.model_validate(args).id)
            return Done(_executed(reminder_payload(reminder)), item=reminder)
        if name == "remove_reminder":
            item_id = ById.model_validate(args).id
            store.remove_reminder(item_id)
            return Done(_executed({"id": item_id}), removed=item_id)
        if name == "find_free_time":
            span = FreeTime.model_validate(args)
            slots = free_slots(store.events(span.start, span.end), span)
            return _outcome(OutcomeStatus.EXECUTED, result={"slots": slots})
        return _outcome(OutcomeStatus.REJECTED, detail=f"{APP} has no tool {name}.")


def _executed(result: dict[str, Any]) -> CommandOutcomePayload:
    return CommandOutcomePayload(
        status=OutcomeStatus.EXECUTED, path=OutcomePath.AUTO, result=result
    )
