"""The Core's review of a mission on its Worker (ADR-0041 points 2 and 7).

Deterministic, no model asked. The mission's report is ingested like any other event; how that
went is the **verdict**: rejected when the mission did not complete (or its report could not be
read), modified when it proposed a change the Core did not commit, accepted otherwise. The review
appends the mission's input, its report and the verdict to the transcript the mission ran on, in
that order. Only an accepted or modified mission's handoff note replaces the Worker's; after a
rejection the previous note stays.

Topic drift (``handoff_applied: false``, or two missions in a row rejected for their own failure)
and a transcript past the size threshold are recorded as owed, beside whatever fell due while the
mission ran; ``settle`` applies them.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from ppma.core.workers.compact import over_threshold
from ppma.core.workers.model import (
    MessageKind,
    Owed,
    OwedReason,
    TranscriptMessage,
    WorkerRecord,
    WorkerStatus,
)
from ppma.hyper_agent.ports.harness import DispatchOutcome, DispatchResult

REPORT_WORDS = 200
"""The most words a report keeps when the mission wrote no ``report_for_worker`` (point 2)."""

DRIFT_REJECTIONS = 2
"""Missions rejected in a row that count as topic drift (point 7)."""


class Verdict(StrEnum):
    """The Core's verdict on a mission's proposals."""

    ACCEPTED = "accepted"
    MODIFIED = "modified"
    REJECTED = "rejected"


@dataclass(frozen=True, slots=True)
class Review:
    """A verdict and why; ``own_failure``: a rejection the mission caused (it counts for drift)."""

    verdict: Verdict
    why: str
    own_failure: bool = False


def judge(result: DispatchResult, *, skipped: str | None, changed: Sequence[str]) -> Review:
    """The verdict on ``result``, from how its report's intake went."""
    if result.outcome is not DispatchOutcome.COMPLETED:
        return Review(Verdict.REJECTED, f"the mission ended {result.outcome.value}", True)
    if skipped is not None:
        return Review(Verdict.REJECTED, f"its report could not be read: {skipped}")
    if changed:
        return Review(Verdict.ACCEPTED, f"committed changes to {', '.join(sorted(changed))}")
    if result.proposed_delta:
        return Review(Verdict.MODIFIED, "the report was read; none of its proposed change holds")
    return Review(Verdict.ACCEPTED, "the report was read; nothing needed to change")


def _bounded(text: str) -> str:
    words = text.split()
    return " ".join(words[:REPORT_WORDS]) + (" …" if len(words) > REPORT_WORDS else "")


def report_text(result: DispatchResult) -> str:
    """What the mission says it did and found: its ``report_for_worker``, else its report."""
    return (result.report_for_worker or _bounded(result.report)).strip() or "(no report)"


def _input_kept(given: TranscriptMessage, result: DispatchResult) -> TranscriptMessage:
    """The mission's input as appended: the exact body the harness sent when it reported one
    (ADR-0041 Amendment 1, #1009), else the rendered ``Mission:`` text — same kind, labels
    and sources either way."""
    if result.sent_input:
        return given.model_copy(update={"text": result.sent_input})
    return given


def reviewed(
    worker: WorkerRecord,
    result: DispatchResult,
    review: Review,
    *,
    version: int,
    at: datetime,
    compact_factor: float,
    compact_floor: int,
) -> WorkerRecord:
    """``worker`` once its running mission is reviewed: no longer running, the review appended."""
    given = worker.current
    labels = given.labels if given is not None else worker.partition.labels
    sources = given.sources if given is not None else ()
    note_kept = worker.handoff_note
    verdict = f"Review of that mission: {review.verdict.value} — {review.why}."
    if review.verdict is not Verdict.REJECTED and result.handoff_note:
        note_kept = TranscriptMessage(
            kind=MessageKind.NOTE,
            text=(
                f"Handoff note, as of change #{version} (where the base above or a later change "
                f"disagrees, they win):\n{result.handoff_note.strip()}"
            ),
            sources=sources,
            labels=labels,
        )
        verdict = f"{verdict} Its handoff note was accepted."
    elif result.handoff_note:
        verdict = f"{verdict} Its handoff note was not; the previous one stays."
    messages = (
        *((_input_kept(given, result),) if given is not None else ()),
        TranscriptMessage(
            kind=MessageKind.REPORT, text=report_text(result), sources=sources, labels=labels
        ),
        TranscriptMessage(kind=MessageKind.VERDICT, text=verdict, sources=sources, labels=labels),
    )
    streak = worker.rejected_in_row + 1 if review.own_failure else 0
    done = worker.appended(*messages).model_copy(
        update={
            "handoff_note": note_kept,
            "rejected_in_row": streak,
            "status": WorkerStatus.PENDING if worker.pending else WorkerStatus.IDLE,
            "running": None,
            "current": None,
        }
    )
    owed = list(done.owed)
    if result.handoff_applied is False or streak >= DRIFT_REJECTIONS:
        owed.append(Owed(reason=OwedReason.DRIFT, at=at))
    if over_threshold(done, compact_factor, compact_floor):
        owed.append(Owed(reason=OwedReason.SIZE, at=at))
    return done.model_copy(update={"owed": tuple(owed)})
