"""Compaction and resets: the one point a Worker's prefix changes (ADR-0041 points 6-8).

A **compaction** replaces the whole transcript with one new base, the accepted handoff note folded
into it and dated so the base wins, and moves the watermark to the current version: no message
before the new base remains. A **reset** is a compaction into a partition (the same or a new
one) that keeps the note only when the reason allows it and the new partition's labels cover it.

Operations that fall due while a mission runs are ``owed``; :func:`due` reads them in the ADR's
order: a retirement wins, else one reset if any is owed, else one compaction if owed. Every
reason is kept, so each is counted.
"""

from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass

from ppma.core.surface.render import estimate_tokens
from ppma.core.workers.model import (
    MessageKind,
    Owed,
    OwedReason,
    Partition,
    TranscriptMessage,
    WorkerRecord,
)
from ppma_contracts.flow import Sensitivity

KEEPS_NOTE = frozenset({OwedReason.MODEL, OwedReason.CLEARANCE, OwedReason.PARTITION})
"""Reset reasons that may keep the note, if the new partition covers it; a trust generation
change and topic drift always drop it (point 7)."""

ENGINE = "roster"
"""The partition's engine before a mission has run: the Core never picks one (ADR-0041 point 7).
The first result's engine string replaces it; until then it is a placeholder, never a real name."""


def covered(labels: Iterable[Sensitivity], partition: Partition) -> bool:
    """Whether the partition's labels cover ``labels`` (``general`` always is)."""
    allowed = {*partition.labels, Sensitivity.GENERAL}
    return all(label in allowed for label in labels)


def over_threshold(worker: WorkerRecord, factor: float, floor: int) -> bool:
    """Whether the transcript passed ``factor`` times its base, measured from at least ``floor``.

    The floor keeps a small base from compacting on one or two missions alone (#1010, point 6)."""
    return worker.size > factor * max(worker.base_tokens, floor, 1)


def with_note(base: TranscriptMessage, note: TranscriptMessage | None) -> TranscriptMessage:
    """The base with the handoff note after it, in one message; its labels and sources join."""
    if note is None:
        return base
    return TranscriptMessage(
        kind=MessageKind.BASE,
        text=f"{base.text}\n\n{note.text}",
        sources=tuple(dict.fromkeys((*base.sources, *note.sources))),
        labels=(*base.labels, *note.labels),
    )


def _rebased(
    worker: WorkerRecord,
    base: TranscriptMessage,
    note: TranscriptMessage | None,
    *,
    version: int,
) -> WorkerRecord:
    folded = with_note(base, note)
    return worker.model_copy(
        update={
            "transcript": (folded,),
            "base_tokens": estimate_tokens(folded.text),
            "watermark": max(worker.watermark, version),
            "handoff_note": note,
        }
    )


def compacted(worker: WorkerRecord, base: TranscriptMessage, *, version: int) -> WorkerRecord:
    """``worker`` compacted onto ``base``, rendered now for its own partition."""
    return _rebased(worker, base, worker.handoff_note, version=version)


def reset(
    worker: WorkerRecord,
    partition: Partition,
    base: TranscriptMessage,
    reasons: Collection[OwedReason],
    *,
    version: int,
) -> WorkerRecord:
    """``worker`` reset into ``partition`` onto ``base``, rendered for that partition.

    The note survives only if every reason allows it and ``partition`` covers its labels."""
    note = worker.handoff_note
    if note is not None and not (set(reasons) <= KEEPS_NOTE and covered(note.labels, partition)):
        note = None
    rebuilt = _rebased(worker, base, note, version=version)
    return rebuilt.model_copy(update={"partition": partition, "rejected_in_row": 0})


def _identity(engine: str) -> str:
    """``engine`` without the `` trust=<n>`` suffix older builds stored (#1054).

    The generation travels in ``Partition.trust_generation`` now. A Worker persisted before that
    change still names the same engine, so comparing its raw string with a new identity would
    report a spurious ``model`` reset on its first review after the upgrade.
    """
    head, sep, tail = engine.rpartition(" trust=")
    return head if sep and tail.isdigit() else engine


def reset_reason(old: Partition, new: Partition) -> OwedReason:
    """Why a Worker in ``old`` must reset to run in ``new`` (point 7).

    The engine and model come first because the trust generation is meaningless across engines:
    a switch from one engine to another (the fallback included, #1054) is a ``model`` reset even
    when both engines' pins differ. ``trust`` is reported only when the engine and model are the
    same and the pin moved: the same engine re-pinned, so its transcript must be re-checked.
    """
    if (_identity(old.engine), old.model) != (_identity(new.engine), new.model):
        return OwedReason.MODEL
    if old.trust_generation != new.trust_generation:
        return OwedReason.TRUST
    if not set(old.labels) <= set(new.labels):
        return OwedReason.CLEARANCE
    return OwedReason.PARTITION


def repartition(
    partition: Partition, *, engine: str | None, model: str | None, trust_generation: int
) -> tuple[Partition, OwedReason | None]:
    """The partition after a mission ran on ``engine``, and the reset reason it asks for.

    ``engine`` is the opaque identity the roster recorded, with ``trust_generation`` beside it
    (ADR-0041 point 7); ``None`` (no engine named the run) leaves the partition as it is. A
    partition that has never carried a real engine — the ``ENGINE`` placeholder, no model,
    generation zero — is filled in without a reset: the first write-back records, it does not
    reset. Otherwise a different engine, model or trust generation is a reset, in
    ``reset_reason``'s order.
    """
    if engine is None:
        return partition, None
    # Compare identities, not raw strings: a partition stored before #1054 still carries a
    # `` trust=<n>`` suffix that the roster has already dropped from ``engine``.
    current = partition.model_copy(update={"engine": _identity(partition.engine)})
    filled = current.model_copy(
        update={"engine": engine, "model": model, "trust_generation": trust_generation}
    )
    if filled == current:
        return current, None
    placeholder = current.engine == ENGINE and current.model is None
    if placeholder and current.trust_generation == 0:
        return filled, None
    return filled, reset_reason(current, filled)


@dataclass(frozen=True, slots=True)
class Due:
    """What the owed operations ask for, in the order they are applied."""

    retire: bool
    resets: tuple[OwedReason, ...]
    compactions: tuple[OwedReason, ...]


def due(owed: Sequence[Owed]) -> Due:
    """The owed operations, grouped: a retirement wins, else a reset, else a compaction."""
    reasons = [item.reason for item in owed]
    return Due(
        retire=any(reason.operation == "retire" for reason in reasons),
        resets=tuple(reason for reason in reasons if reason.operation == "reset"),
        compactions=tuple(reason for reason in reasons if reason.operation == "compact"),
    )
