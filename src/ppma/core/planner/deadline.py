"""One settled assignment deadline becomes one bounded study-block proposal (#1946).

The planner consumes a ``gmail.assignment_notice`` (#1003), asks for one bounded availability
read of the selected calendar (#1001) and proposes one block inside a free window that ends
before the deadline. Nothing here asks a model, guesses a date or touches an event PPMA did not
create: an unsettled deadline becomes a "waiting on the date" state, and a block that already
exists for the assignment is offered as a move rather than a second block.
"""

import hashlib
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

NOTICE = "gmail.assignment_notice"
"""The event type this planner consumes; every other event is not its business."""

STATE_PREFIX = "planner/deadline/"
"""Where one assignment's plan lives, keyed by the assignment rather than by an event."""

BLOCK = timedelta(minutes=60)
"""How long one study block is: bounded, so a suggestion reads as one sitting."""

LEAD = timedelta(minutes=30)
"""Never propose a block starting sooner than this: the owner has to see it first."""

HORIZON = timedelta(days=7)
"""How far back from the deadline the planner looks for a free window."""

MAX_WINDOW = timedelta(days=14)
"""The longest availability range one plan may read, well inside the calendar's own limit."""

PROPOSAL_CONFIDENCE = 0.4
"""The proposal's fixed, already-calibrated confidence (#1946).

It sits below the calendar create's own threshold, which is the honest statement: PPMA picked
one window out of many and the owner has to accept it. A calibrated value is not learned from
labels, so a run of acceptances can never turn a suggestion into an automatic write.
"""


@dataclass(frozen=True, slots=True)
class Waiting:
    """The mail names no settled deadline: say so once, and create nothing."""

    key: str
    task: str
    reason: str


@dataclass(frozen=True, slots=True)
class Deadline:
    """A settled deadline for one assignment, with the deadline it replaced when there was one."""

    key: str
    task: str
    course: str | None
    work: str
    due: datetime
    previous_due: datetime | None

    @property
    def moved(self) -> bool:
        """Whether this report moves the deadline rather than settling it for the first time."""
        return self.previous_due is not None and self.previous_due != self.due


@dataclass(frozen=True, slots=True)
class Slot:
    """One block of free time before the deadline."""

    start: datetime
    end: datetime


def _instant(value: Any) -> datetime | None:
    """The aware instant a payload field names, else ``None`` (a naive time names none)."""
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo is not None else None


def key_of(payload: dict[str, Any]) -> str:
    """The assignment a notice speaks of: one thread and one task, like the connector's (#1003)."""
    thread = str(payload.get("thread_id") or "")
    task = str(payload.get("task") or "").strip().lower()
    return hashlib.sha256(f"{thread}\0{task}".encode()).hexdigest()[:32]


def plan_of(payload: dict[str, Any]) -> Waiting | Deadline | None:
    """What this notice asks for: a settled deadline to plan around, a waiting state, or nothing.

    ``None`` means the payload is not an assignment notice at all, so the planner leaves the
    event to the ordinary intake path.
    """
    if not isinstance(payload, dict) or not payload.get("task"):
        return None
    key = key_of(payload)
    task = str(payload["task"])
    due = payload.get("due")
    at = _instant(due.get("at")) if isinstance(due, dict) else None
    ambiguous = payload.get("ambiguous")
    reason = ambiguous.get("reason") if isinstance(ambiguous, dict) else None
    if at is None:
        # An unresolved deadline is data for PPMA to ask about, never a date to invent
        # (AGENTS.md §4 inv. 1).
        return Waiting(key=key, task=task, reason=str(reason or "no_settled_date"))
    return Deadline(
        key=key,
        task=task,
        course=payload.get("course") if isinstance(payload.get("course"), str) else None,
        work=str(payload.get("work") or ""),
        due=at,
        previous_due=_instant(payload.get("previous_due")),
    )


def window(deadline: Deadline, now: datetime) -> tuple[datetime, datetime] | None:
    """The bounded range one availability read asks about, or ``None`` when it is not worth one.

    The window starts at the later of now and the planner's horizon and ends at the deadline,
    never running longer than ``MAX_WINDOW``, so a read stays bounded whatever the deadline is.
    A deadline already past or closer than ``LEAD`` yields no proposal rather than a stale one.
    """
    start = max(now + LEAD, deadline.due - HORIZON)
    end = min(deadline.due, start + MAX_WINDOW)
    if end - start < BLOCK:
        return None
    return start, end


def choose(free: Any, *, not_before: datetime, deadline: datetime) -> Slot | None:
    """The first reported free window that fits one block and ends by the deadline.

    Only the provider's own free windows are used, so a busy interval is never overlapped; the
    planner has no way to see, and never asks about, anything outside the read range.
    """
    if not isinstance(free, list):
        return None
    for item in free:
        if not isinstance(item, dict):
            continue
        start = _instant(item.get("start"))
        end = _instant(item.get("end"))
        if start is None or end is None:
            continue
        begin = max(start, not_before)
        finish = min(end, deadline)
        if finish - begin >= BLOCK:
            return Slot(start=begin, end=begin + BLOCK)
    return None


def title(deadline: Deadline) -> str:
    """The block's title: which assignment, and which deadline it was planned against."""
    course = f"{deadline.course}: " if deadline.course else ""
    return f"Study {course}{deadline.task} (due {deadline.due.date().isoformat()})"


def rationale(deadline: Deadline, slot: Slot, busy: int = 0) -> str:
    """Why this block, in the owner's terms: the assignment, the deadline and the one it moved."""
    moved = (
        f"; the deadline moved from {deadline.previous_due.isoformat()}"
        if deadline.moved and deadline.previous_due is not None
        else ""
    )
    conflicts = f" ({busy} busy window{'s' if busy != 1 else ''} avoided)" if busy else ""
    return (
        f"{deadline.task} is due {deadline.due.isoformat()}{moved}; "
        f"{slot.start.isoformat()}-{slot.end.isoformat()} was free before it{conflicts}"
    )
