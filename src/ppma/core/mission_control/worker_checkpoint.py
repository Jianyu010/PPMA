"""Attach an explicitly resumed mission to its existing reviewed Worker checkpoint."""

from collections.abc import Sequence
from datetime import datetime

from ppma.core import records
from ppma.core.mission_control.plan import MissionWrite
from ppma.core.workers.keys import parse_worker, worker_record_key
from ppma.core.workers.model import WorkerStatus
from ppma.core.workers.route import render_input
from ppma.storage.ports.read import StateReader


async def resume_worker(
    state: StateReader,
    space: str,
    dispatch_id: str,
    writes: Sequence[MissionWrite],
    *,
    now: datetime,
) -> tuple[MissionWrite, ...]:
    """Preserve transcript and pending work; bind only the owner's newly approved attempt."""
    source = next(
        (item.value for item in writes if item.key == records.dispatch_key(dispatch_id)), None
    )
    request = records.dispatch_request(source) if source else None
    if request is None or request.work is None:
        return ()
    key = worker_record_key(request.work)
    stored = await state.get(space, key)
    if stored is None:
        return ()
    worker = parse_worker(stored.value)
    if worker.running is not None:
        raise ValueError("Worker still owns another execution")
    updated = worker.model_copy(
        update={
            "running": dispatch_id,
            "current": render_input(request),
            "status": WorkerStatus.RUNNING,
            "last_input_at": now,
            "missions": worker.missions + 1,
            "dispatches": (*worker.dispatches, dispatch_id),
        }
    )
    return (MissionWrite(key, updated.model_dump(mode="json")),)
