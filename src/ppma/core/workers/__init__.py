"""Workers: Core-owned checkpoints of mission work, one per exact work ID (ADR-0041).

A Worker is a record, not a process or a session: a key, a partition it never crosses, an
append-only transcript the next mission replays, the handoff note the Core accepted, and a
watermark into the space's delta track. Records are Core state, written only by ``core.commit``,
and on no surface. This package holds the pure types and the state layout; routing, the delta
track and the lifecycle build on it (#910).
"""

from ppma.core.workers.keys import (
    LIVE_PREFIX,
    TRACK_PREFIX,
    WORKERS_PREFIX,
    entry_key,
    is_work_key,
    parse_worker,
    track_key,
    track_sequence,
    work_key,
    worker_delta,
    worker_of,
    worker_record_key,
)
from ppma.core.workers.model import (
    MessageKind,
    Owed,
    OwedReason,
    Partition,
    PendingInput,
    TranscriptMessage,
    WorkerRecord,
    WorkerStatus,
)

__all__ = [
    "LIVE_PREFIX",
    "TRACK_PREFIX",
    "WORKERS_PREFIX",
    "MessageKind",
    "Owed",
    "OwedReason",
    "Partition",
    "PendingInput",
    "TranscriptMessage",
    "WorkerRecord",
    "WorkerStatus",
    "entry_key",
    "is_work_key",
    "parse_worker",
    "track_key",
    "track_sequence",
    "work_key",
    "worker_delta",
    "worker_of",
    "worker_record_key",
]
