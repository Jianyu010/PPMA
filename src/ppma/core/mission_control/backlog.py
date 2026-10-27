"""Return unconsumed task inputs to normal Core consideration exactly once."""

from datetime import datetime

from ppma.core.commander.wakes import wake_key
from ppma.core.ingestor.proposal import WakeNote
from ppma.core.mission_control import keys
from ppma.core.mission_control.models import InputDisposition, MissionInput
from ppma.core.mission_control.plan import MissionWrite
from ppma.storage.ports.read import StateReader


async def return_backlog(
    state: StateReader, space: str, task_id: str, *, now: datetime, wake_id: str
) -> tuple[tuple[MissionInput, ...], tuple[MissionWrite, ...]]:
    """Retain event provenance and wake on refs; never re-ingest or claim agent processing."""
    pending = tuple(
        MissionInput.model_validate(record.value)
        for record in await state.list(space, prefix=keys.inputs_prefix(task_id))
    )
    pending = tuple(item for item in pending if item.open)
    if not pending:
        return (), ()
    changed = tuple(
        item.model_copy(
            update={
                "disposition": InputDisposition.DISPOSED,
                "disposition_reason": "returned to normal Core consideration",
                "updated_at": now,
            }
        )
        for item in pending
    )
    note = WakeNote(
        kinds=("mission_backlog",), refs=tuple(item.event_id for item in pending), at=now
    )
    return changed, (
        MissionWrite(
            wake_key(wake_id),
            note.model_dump(mode="json")
            | {
                "text": (
                    f"Mission {task_id} ended with {len(pending)} unconsumed inputs; "
                    "review their refs."
                )
            },
        ),
    )
