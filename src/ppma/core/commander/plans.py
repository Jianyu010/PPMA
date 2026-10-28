"""Plans: versioned state attached to entries' open work, run on committed timers (spec §8.5,
plan §8.1).

A plan is ``surface/plans/<plan_id>`` (``Plan.model_dump(mode="json", by_alias=True)``). Each
due occurrence of a step is a timer record in the Runtime's shape (``scheduler/timers/<id>``:
``timer_id``, ``due_at``, ``status``, ``payload``) with id ``plan:<plan_id>:<step_id>:<occurrence>``
and payload ``{"kind": "plan_step", "plan_id", "plan_version", "step_id", "at"}``; a plan with
``ends`` also arms ``plan:<plan_id>:end:v<version>`` (``{"kind": "plan_end", ...}``). An
**effect** step fires its pre-approved command with no model call; a **review** step wakes the
Commander with its question. ``amend`` bumps the version and discards the old version's pending
timers; ``stop`` ends the plan. A fired timer of another version, or of a plan that is not
active, is stale: its record is discarded and nothing issues (rule 10). Pure: the deltas are
proposals the facade commits.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from ppma.core.commander.answers import StepCommandModel, StepModel
from ppma.core.commander.plan_timers import (
    discard,
    end_timer,
    step_timer,
    step_timer_id,
    timer_key,
)
from ppma.core.decisions import Delta
from ppma.core.surface.entry import AwareUtc, EventSource, JsonValue
from ppma.storage.ports.read import StateRecord

PLANS_PREFIX = "surface/plans/"
"""Prefix of every plan record in a space."""

_DURATION = re.compile(
    r"^P(?:(?P<weeks>\d+)W)?(?:(?P<days>\d+)D)?"
    r"(?:T(?:(?P<hours>\d+)H)?(?:(?P<minutes>\d+)M)?(?:(?P<seconds>\d+(?:\.\d+)?)S)?)?$"
)


def plan_key(plan_id: str) -> str:
    """``surface/plans/<plan_id>``."""
    return f"{PLANS_PREFIX}{plan_id}"


class StepCommand(StepCommandModel):
    """The pre-approved command of an effect step, as stored."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)


class Step(StepModel):
    """One plan step as stored (plan §8.1); ``from_`` is written and read as ``from``."""

    model_config = ConfigDict(frozen=True, extra="ignore", populate_by_name=True)

    command: StepCommand | None = None
    copied_args: tuple[str, ...] = ()
    """Arguments of an effect step's command that copied surface content when the plan was
    installed (rule 12). A fire under a ``limited`` clearance drops them even when their schema
    property would keep them, because the source entry may have left the surface since and the
    text still carries its value (#446)."""

    @property
    def recurring(self) -> bool:
        """True when the step repeats (``every`` set)."""
        return self.every is not None


class PlanOp(BaseModel):
    """A validated plan operation the Commander proposes (plan §8)."""

    model_config = ConfigDict(frozen=True)

    op: Literal["install", "amend", "stop"]
    plan_id: str
    about: tuple[str, ...] = ()
    ends: AwareUtc | None = None
    steps: tuple[Step, ...] = ()
    flow_sources: tuple[EventSource, ...] = ()
    """What the decision that installs or amends the plan carried beyond ``about`` (its wake):
    every later step is checked against these too (ADR-0033 rule 13)."""


class Plan(BaseModel):
    """A plan's stored shape: its version, entries, end, steps and status."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    plan_id: str
    version: int = Field(ge=1)
    about: tuple[str, ...] = ()
    ends: AwareUtc | None = None
    steps: tuple[Step, ...] = ()
    flow_sources: tuple[EventSource, ...] = ()
    """The install-time flow beyond ``about`` (ADR-0033): checked again at every step."""
    status: Literal["active", "stopped", "ended"] = "active"
    installed_by: str
    installed_at: AwareUtc
    updated_at: AwareUtc
    proposed_by: tuple[str, ...] = ()
    """The dispatch work ids whose reports proposed the plan (the ``mission_report`` wakes the
    installing decision woke on, #774); an effect step copies them onto its work record. Kept
    across ``amend`` like ``installed_by``, and ``()`` on plans installed before it."""

    @property
    def key(self) -> str:
        """The record's state key."""
        return plan_key(self.plan_id)

    @property
    def active(self) -> bool:
        """True while the plan's steps may run (rule 10)."""
        return self.status == "active"

    def step(self, step_id: str) -> Step | None:
        """The step named ``step_id``, or ``None``."""
        return next((step for step in self.steps if step.step_id == step_id), None)

    def stored(self) -> dict[str, Any]:
        """The record value (``from`` by alias)."""
        return self.model_dump(mode="json", by_alias=True)

    def rendered(self) -> dict[str, JsonValue]:
        """The plan as ``OPEN_WORK`` shows it."""
        rendered: dict[str, JsonValue] = {
            "kind": "plan",
            "id": self.plan_id,
            "version": self.version,
            "status": self.status,
            "about": list(self.about),
            "ends": None if self.ends is None else self.ends.isoformat(),
            "steps": [
                step.model_dump(mode="json", by_alias=True, exclude={"copied_args"})
                for step in self.steps
            ],
            "installed_at": self.installed_at.isoformat(),
        }
        return rendered

    def delta(self) -> Delta:
        """The plan record as a delta."""
        return Delta(key=self.key, value=self.stored())


def parse_duration(text: str) -> timedelta:
    """An ISO 8601 duration (``PnWnDTnHnMnS`` subset) as a ``timedelta``; ``ValueError`` else."""
    match = _DURATION.match(text.strip().upper())
    if match is None or text.strip().upper() in {"P", "PT"}:
        raise ValueError(f"not an ISO 8601 duration: {text!r}")
    parts = {name: float(value) for name, value in match.groupdict().items() if value is not None}
    if not parts:
        raise ValueError(f"not an ISO 8601 duration: {text!r}")
    duration = timedelta(
        weeks=parts.get("weeks", 0.0),
        days=parts.get("days", 0.0),
        hours=parts.get("hours", 0.0),
        minutes=parts.get("minutes", 0.0),
        seconds=parts.get("seconds", 0.0),
    )
    if duration <= timedelta(0):
        raise ValueError(f"a duration must be positive: {text!r}")
    return duration


def next_occurrence(step: Step, *, after: datetime) -> datetime | None:
    """The step's first occurrence strictly after ``after``, or ``None`` when it has none.

    One-shot: ``at`` when it lies after ``after``. Recurring: ``from`` (``after`` itself when
    unset) plus whole multiples of ``every``, within ``until``.
    """
    if step.every is None:
        return step.at if step.at is not None and step.at > after else None
    try:
        every = parse_duration(step.every)
    except ValueError:
        return None
    start = step.from_ if step.from_ is not None else after
    if start > after:
        candidate = start
    else:
        periods = int((after - start) / every) + 1
        candidate = start + every * periods
    if step.until is not None and candidate > step.until:
        return None
    return candidate


def first_occurrence(step: Step, *, now: datetime) -> datetime | None:
    """The occurrence a fresh install arms: a one-shot at or after ``now`` fires at its ``at``;
    a recurring step follows :func:`next_occurrence`."""
    if step.every is None:
        return step.at if step.at is not None and step.at >= now else None
    return next_occurrence(step, after=now)


def _arm(plan: Plan, *, now: datetime) -> list[Delta]:
    deltas = [
        step_timer(plan, step, at)
        for step in plan.steps
        if (at := first_occurrence(step, now=now)) is not None
    ]
    end = end_timer(plan)
    if end is not None:
        deltas.append(end)
    return deltas


# ------------------------------------------------------------------ operations
def install(plan: Plan, *, now: datetime) -> tuple[Delta, ...]:
    """The plan record plus one pending timer per step's first occurrence (and the end)."""
    return (plan.delta(), *_arm(plan, now=now))


def amend(
    plan: Plan,
    op: PlanOp,
    *,
    now: datetime,
    pending: Sequence[StateRecord],
    proposed_by: tuple[str, ...] = (),
) -> tuple[Plan, tuple[Delta, ...]]:
    """The next version of ``plan`` with ``op``'s steps, the old version's pending timers
    discarded and the new steps armed.

    ``proposed_by`` joins the missions the plan already names: an ``install`` over an active plan
    is a mission's update, and the plan keeps every mission that proposed it (#774).
    """
    amended = Plan(
        plan_id=plan.plan_id,
        version=plan.version + 1,
        about=op.about or plan.about,
        ends=op.ends if op.ends is not None else plan.ends,
        steps=op.steps,
        flow_sources=tuple(dict.fromkeys((*plan.flow_sources, *op.flow_sources))),
        status="active",
        installed_by=plan.installed_by,
        installed_at=plan.installed_at,
        updated_at=now,
        proposed_by=tuple(dict.fromkeys((*plan.proposed_by, *proposed_by))),
    )
    deltas = (
        amended.delta(),
        *discard(pending, plan_id=plan.plan_id, now=now),
        *_arm(amended, now=now),
    )
    return amended, deltas


def stop(
    plan: Plan, *, now: datetime, pending: Sequence[StateRecord], status: str = "stopped"
) -> tuple[Plan, tuple[Delta, ...]]:
    """The plan ``stopped`` (or ``ended``) and its pending timers discarded."""
    stopped = plan.model_copy(update={"status": status, "updated_at": now})
    return stopped, (stopped.delta(), *discard(pending, plan_id=plan.plan_id, now=now))


@dataclass(frozen=True, slots=True)
class Fired:
    """What firing one occurrence yields: the pre-approved command or the review question,
    the fired record's completion and the next occurrence's timer; ``stale`` says why nothing
    issues (the record is then discarded)."""

    command: StepCommand | None
    question: str | None
    deltas: tuple[Delta, ...]
    next_at: datetime | None
    stale: str | None = None


def fire(
    plan: Plan, step: Step, at: datetime, *, now: datetime, version: int | None = None
) -> Fired:
    """Fire the occurrence ``at`` of ``step``; ``version`` is the fired timer's plan version."""
    stale: str | None = None
    if not plan.active:
        stale = f"plan {plan.plan_id} is {plan.status}"
    elif version is not None and version != plan.version:
        stale = f"plan {plan.plan_id} is at version {plan.version}, the timer at {version}"
    elif plan.step(step.step_id) is None:
        stale = f"plan {plan.plan_id} has no step {step.step_id}"
    if stale is not None:
        fired = plan.model_copy(update={"version": version}) if version is not None else plan
        record = step_timer(fired, step, at, status="discarded")
        return Fired(None, None, (record,), None, stale=stale)
    deltas = [
        Delta(
            key=timer_key(step_timer_id(plan.plan_id, step.step_id, at)),
            value={
                **_value(step_timer(plan, step, at)),
                "status": "completed",
                "fired_at": now.isoformat(),
            },
        )
    ]
    next_at = next_occurrence(step, after=at)
    if next_at is not None:
        deltas.append(step_timer(plan, step, next_at))
    command = step.command if step.kind == "effect" else None
    question = step.question if step.kind == "review" else None
    return Fired(command, question, tuple(deltas), next_at)


def _value(delta: Delta) -> dict[str, Any]:
    return dict(delta.value or {})
