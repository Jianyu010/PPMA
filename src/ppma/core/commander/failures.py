"""What PPMA tried lately and how it ended: the failed commands and dispatches (#1046).

A work record stays in state after it is settled, so the Commander can see, across wakes, what
PPMA already tried. :func:`past_outcomes` reads the finished command and dispatch records (a
``ui.*`` command is not one of them: ``ASKED`` shows the asks) and keeps both the ones that
succeeded and the ones that did not: the ``RECENT_FAILURES`` block shows the failures (the tool
or mission goal, when, the entries served, a short reason; the last ``FAILURES_WINDOW`` days, at
most ``FAILURES_LIMIT``, newest first), and rule 17's backstop reads the same records to hold
back a ``ui.ask`` whose answer PPMA could not act on — unless a newer successful outcome of the
same tool served one of the same entries (:func:`overcome`). An expired or dismissed command is
not a failure (it never ran), and neither is a silent one (no answer ever came). Pure functions
over work records; the facade writes the records.
"""

import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from ppma.core.commander.work import WorkRecord

FAILURES_WINDOW = timedelta(days=14)
"""How far back the Commander sees its finished commands and dispatches (#1046)."""

FAILURES_LIMIT = 8
"""The most failures the ``RECENT_FAILURES`` block lists."""

OUTCOMES_LIMIT = 30
"""The most finished outcomes of the window kept in view, successes included: rule 17's escape
(:func:`overcome`) reads them beside the failures."""

COMMAND_FAILED = frozenset({"failed", "rejected"})
"""How a command ends that did not run as issued: the block lists it, and rule 17 reads it."""

COMMAND_OK = frozenset({"executed", "modified"})
"""How a command ends that ran: it may be the newer success that lifts a rule 17 hold."""

MISSION_FAILED = frozenset({"failed", "stopped", "budget_exceeded", "cancelled", "timed_out"})
"""How a dispatch ends that did not complete its work: every mission outcome but
``completed``, and a cancelled run."""

REASON_LIMIT = 140
"""The most characters of a failure's short reason (the block is compact)."""

MISSION = "mission"
"""The ``tool`` of a dispatch: rule 17's escape compares it with a completed mission."""

_REASON_KEYS = ("reason", "error", "detail", "message")


@dataclass(frozen=True, slots=True)
class PastOutcome:
    """One finished command or dispatch as the Commander sees it (#1046)."""

    id: str
    kind: Literal["command", "dispatch"]
    tool: str
    """What ran: the tool's full name (``<app>.<tool>``) for a command, ``mission`` for a
    dispatch."""
    app: str | None
    """The app that answered a command; ``None`` for a dispatch (PPMA's own report)."""
    what: str
    """The line the block shows: the tool, or the dispatch's goal."""
    about: tuple[str, ...]
    at: datetime
    """When the outcome or report came in."""
    outcome: str
    ok: bool
    reason: str

    def rendered(self) -> dict[str, Any]:
        """The failure as the ``RECENT_FAILURES`` block shows it."""
        return {
            "kind": self.kind,
            "what": self.what,
            "outcome": self.outcome,
            "at": self.at.isoformat(),
            "about": list(self.about),
            "reason": self.reason,
        }


def _clip(text: str) -> str:
    """One bounded, whitespace-collapsed line of ``text``."""
    line = " ".join(text.split())
    if len(line) <= REASON_LIMIT:
        return line
    return line[: REASON_LIMIT - 3] + "..."


def _reason(result: Any) -> str:
    """A short reason out of an outcome's result, when it carries one."""
    if isinstance(result, str):
        return _clip(result)
    if isinstance(result, dict):
        for key in _REASON_KEYS:
            value = result.get(key)
            if isinstance(value, str) and value.strip():
                return _clip(value)
    if result is None:
        return ""
    return _clip(json.dumps(result, sort_keys=True, ensure_ascii=False, default=str))


def _command(record: WorkRecord, answer: dict[str, Any]) -> PastOutcome | None:
    status = str(answer.get("status", ""))
    ok = status in COMMAND_OK
    if not ok and status not in COMMAND_FAILED:
        return None
    tool = record.type or ""
    return PastOutcome(
        id=record.id,
        kind="command",
        tool=tool,
        app=record.target,
        what=tool,
        about=record.about,
        at=record.answered_at or record.issued_at,
        outcome=status,
        ok=ok,
        reason=_reason(answer.get("result")),
    )


def _dispatch(record: WorkRecord, answer: dict[str, Any]) -> PastOutcome | None:
    outcome = str(answer.get("outcome", ""))
    ok = outcome == "completed"
    if not ok and outcome not in MISSION_FAILED:
        return None
    return PastOutcome(
        id=record.id,
        kind="dispatch",
        tool=MISSION,
        app=None,
        what=record.goal or record.title,
        about=record.about,
        at=record.answered_at or record.issued_at,
        outcome=outcome,
        ok=ok,
        reason=_reason(answer.get("report") or answer.get("log")),
    )


def past_outcomes(records: Iterable[WorkRecord]) -> tuple[PastOutcome, ...]:
    """The finished command and dispatch records among ``records`` that ended as issued or
    badly (not silent, expired or dismissed, and no ``ui.*`` command), newest first."""
    found: list[PastOutcome] = []
    for record in records:
        if not isinstance(record.answer, dict):
            continue
        if record.kind == "command":
            if record.target is None or record.type is None or record.type.startswith("ui."):
                continue
            outcome = _command(record, record.answer)
        elif record.kind == "dispatch":
            outcome = _dispatch(record, record.answer)
        else:
            continue
        if outcome is not None:
            found.append(outcome)
    return tuple(sorted(found, key=lambda outcome: (outcome.at, outcome.id), reverse=True))


def recent(outcomes: Sequence[PastOutcome], now: datetime) -> tuple[PastOutcome, ...]:
    """The outcomes of the last ``FAILURES_WINDOW``, at most ``OUTCOMES_LIMIT``, newest first."""
    since = now - FAILURES_WINDOW
    return tuple(outcome for outcome in outcomes if outcome.at >= since)[:OUTCOMES_LIMIT]


def recent_failures(outcomes: Sequence[PastOutcome], now: datetime) -> tuple[PastOutcome, ...]:
    """The failures the ``RECENT_FAILURES`` block lists: the window's, at most
    ``FAILURES_LIMIT``, newest first."""
    return tuple(outcome for outcome in recent(outcomes, now) if not outcome.ok)[:FAILURES_LIMIT]


def overcome(failure: PastOutcome, outcomes: Sequence[PastOutcome]) -> bool:
    """Whether something changed since ``failure``: a newer successful outcome of the same tool
    (the same command, or a completed mission after a failed one) served one of the entries it
    served (#1046)."""
    return any(
        later.ok
        and later.tool == failure.tool
        and later.at > failure.at
        and set(later.about) & set(failure.about)
        for later in outcomes
    )


__all__ = [
    "FAILURES_LIMIT",
    "FAILURES_WINDOW",
    "MISSION",
    "OUTCOMES_LIMIT",
    "PastOutcome",
    "overcome",
    "past_outcomes",
    "recent",
    "recent_failures",
]
