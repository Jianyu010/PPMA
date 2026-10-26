"""Bind a bounded pending-input batch to the exact execution Core is authorizing."""

from datetime import datetime

from ppma.core import records
from ppma.core.flow.labels import SENSITIVE
from ppma.core.flow.load import load_labeller
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import (
    InputDisposition,
    MissionInput,
    MissionInputAttempt,
    MissionTask,
)
from ppma.core.surface.entry import EventSource
from ppma.storage.ports.read import StateReader
from ppma_contracts.envelope import Message


async def assign_context(
    state: StateReader, space: str, task: MissionTask, *, now: datetime
) -> tuple[tuple[MissionInputAttempt, ...], tuple[str, ...]]:
    """A label change cannot smuggle newly sensitive data into a previously approved envelope."""
    assert task.binding is not None
    source = await state.get(space, records.dispatch_key(task.source_dispatch_id or ""))
    request = records.dispatch_request(source.value) if source else None
    if request is None:
        raise ValueError("authorized context envelope is missing")
    allowed = request.sensitivity if request.sensitivity is not None else SENSITIVE
    labeller = await load_labeller(state, space)
    logical = sorted(
        (
            MissionInput.model_validate(r.value)
            for r in await state.list(space, prefix=keys.inputs_prefix(task.task_id))
        ),
        key=lambda item: item.ledger_seq,
    )
    assignments, context_keys = [], []
    binding = keys.binding_key(task.owner_epoch, task.binding.dispatch_id, task.binding.attempt_id)
    for item in [
        item for item in logical if item.open and item.disposition is InputDisposition.NONE
    ][:64]:
        if item.content is None or item.content.text is None:
            raise ValueError("pending input content is unavailable")
        event = Message.model_validate_json(item.content.text)
        labels = labeller.labels(EventSource(app=event.source.app, type=event.type))
        if not (labels - {"general"}) <= set(allowed):
            raise ValueError("pending input clearance changed")
        input_key = keys.input_key(item.event_id, item.input_kind)
        key = keys.input_attempt_key(input_key, binding)
        previous = await state.get(space, key)
        if previous is None:
            assignments.append(
                MissionInputAttempt(
                    input_key=input_key,
                    task_id=task.task_id,
                    binding=binding,
                    owner_epoch=task.owner_epoch,
                    dispatch_id=task.binding.dispatch_id,
                    attempt_id=task.binding.attempt_id,
                    send_message_id=task.binding.attempt_id,
                    created_at=now,
                )
            )
        context_keys.append(key)
    return tuple(assignments), tuple(context_keys)
