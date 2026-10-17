"""A restart's catch-up: what fell due while PPMA was down, with no model call (ADR-0031 point 4).

``Core.start`` runs it once per marked space, before any lane runs. It commits at most once per
space and never asks a model:

- a pending **plan step** or **``until`` check** due at or before now is not fired one by one. The
  plan step's record becomes ``missed`` and a recurring step is re-armed at its first occurrence
  after now; an ``until`` check (one record per entry) is re-armed a day later with ``missed_at``
  naming the deadline it missed, so the entry is still re-examined.
- a **command expiry** records the app's silence (label ``no_outcome``, work ``silent``) as its
  timer handler would.
- one wake record names everything above (kinds ``missed`` and ``outcome``), so the Runtime's
  restart recovery wakes the Commander once for the space instead of once per timer.

Plan ends and import idle checks are left to fire as usual: neither asks a model, and an idle check
is how an interrupted import resumes.
"""

from datetime import datetime
from typing import Any

from ppma.core.commander.plan_ops import load_plans
from ppma.core.commander.plan_timers import PLAN_STEP, step_timer
from ppma.core.commander.plans import Step, parse_duration
from ppma.core.core import Handled
from ppma.core.decisions import BasisRef, Delta
from ppma.core.facade.commits import Commit
from ppma.core.facade.timers import RECHECK, Timers, wake_delta
from ppma.core.ingestor.proposal import UNTIL_KIND
from ppma.core.triggers import COMMAND_EXPIRY

MISSED = "missed"
"""The status of a timer that fell due while PPMA was down, and the wake kind that reports it."""

TIMER_PREFIX = "scheduler/timers/"


class CatchUp:
    """The restart catch-up of one Core."""

    def __init__(self, commit: Commit, timers: Timers) -> None:
        self._commit = commit
        self._timers = timers

    async def run(self, space: str) -> Handled | None:
        """Catch ``space`` up in one commit; ``None`` when nothing fell due."""
        now = self._commit.clock()
        overdue: list[tuple[str, dict[str, Any], str]] = []
        for record in await self._commit.state.list(space, prefix=TIMER_PREFIX):
            value = dict(record.value)
            payload = value.get("payload")
            kind = payload.get("kind") if isinstance(payload, dict) else None
            if value.get("status") != "pending" or kind not in (
                PLAN_STEP,
                UNTIL_KIND,
                COMMAND_EXPIRY,
            ):
                continue
            if datetime.fromisoformat(str(value["due_at"])) <= now:
                overdue.append((record.key, value, str(kind)))
        if not overdue:
            return None
        plans = await load_plans(self._commit.state, space)
        deltas: list[Delta] = []
        kinds: list[str] = []
        refs: list[str] = []
        basis: list[BasisRef] = []
        missed = silent = 0
        reads: list[str] = []
        for key, value, kind in overdue:
            payload = dict(value["payload"])
            basis.append(BasisRef("timer", str(value.get("timer_id", key))))
            if kind == COMMAND_EXPIRY:
                command = str(payload.get("command_id", ""))
                silence = await self._timers.silence(space, key, value, command)
                if silence is None:
                    deltas.append(self._done(key, value, "discarded", now))
                    continue
                deltas.extend(silence)
                silent += 1
                reads.append(command)
                continue
            missed += 1
            _add(kinds, MISSED)
            if kind == UNTIL_KIND:
                _add(refs, str(payload.get("entry_id", "")))
                deltas.append(
                    Delta(
                        key=key,
                        value={
                            **value,
                            "due_at": (now + RECHECK).isoformat(),
                            "missed_at": value["due_at"],
                        },
                    )
                )
                continue
            plan_id = str(payload.get("plan_id", ""))
            _add(refs, plan_id)
            deltas.append(self._done(key, value, MISSED, now))
            plan = plans.get(plan_id)
            step = plan.step(str(payload.get("step_id", ""))) if plan is not None else None
            if plan is None or step is None or not plan.active:
                continue
            at = datetime.fromisoformat(str(payload.get("at", value["due_at"])))
            upcoming = _after(step, at, now)
            if upcoming is not None:
                deltas.append(step_timer(plan, step, upcoming))
        # An intake read's silence resumes its held event (ADR-0036), one hold delta per event;
        # any other silent command wakes the Commander as before.
        held = await self._timers.intake_reads_silent(space, reads)
        held_reads = {read for delta in held for read in dict((delta.value or {}).get("reads", {}))}
        for command in reads:
            if command not in held_reads:
                _add(kinds, "outcome")
                _add(refs, command)
        deltas.extend(held)
        decision_id = self._timers.new_id()
        if kinds:
            # Nothing to report (only expiries whose outcomes were in): no wake, no model call.
            deltas.append(wake_delta(decision_id, tuple(kinds), tuple(refs), now))
        return await self._timers.commit_deltas(
            space,
            deltas,
            rationale=(
                f"while PPMA was down {missed} scheduled check(s) fell due (missed) and "
                f"{silent} command deadline(s) passed with no outcome"
            ),
            trigger="restart",
            basis=tuple(basis),
            decision_id=decision_id,
        )

    def _done(self, key: str, value: dict[str, Any], status: str, now: datetime) -> Delta:
        return Delta(key=key, value=self._commit.timer_done(value, status=status, at=now))


def _after(step: Step, at: datetime, now: datetime) -> datetime | None:
    """The first occurrence of ``step`` after ``now``, in the phase of the missed one at ``at``.

    Computed from the interval, so a fine-grained step after a long downtime is re-armed too. A
    one-shot step that was missed has no later occurrence.
    """
    if step.every is None:
        return None
    try:
        every = parse_duration(step.every)
    except ValueError:
        return None
    anchor = step.from_ if step.from_ is not None else at
    periods = 0 if anchor > now else int((now - anchor) / every) + 1
    upcoming = anchor + every * periods
    if step.until is not None and upcoming > step.until:
        return None
    return upcoming


def _add(found: list[str], item: str) -> None:
    if item and item not in found:
        found.append(item)
