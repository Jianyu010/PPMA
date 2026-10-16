"""Plan timers: the committed timer records a plan arms (plan §8.1, §9.3).

Timer records use the Runtime's shape (``scheduler/timers/<id>``: ``timer_id``, ``due_at``,
``status``, ``payload``). A step occurrence is ``plan:<plan_id>:<step_id>:<occurrence>`` with
payload ``{"kind": "plan_step", "plan_id", "plan_version", "step_id", "at"}``; a plan's end is
``plan:<plan_id>:end:v<version>`` with ``{"kind": "plan_end", "plan_id", "plan_version"}``.
``discard`` marks a plan's pending timers ``discarded`` (amend, stop). Pure builders of
``Delta``s.
"""

from collections.abc import Iterable
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ppma.core.decisions import Delta
from ppma.storage.ports.read import StateRecord

if TYPE_CHECKING:
    from ppma.core.commander.plans import Plan, Step

TIMERS_PREFIX = "scheduler/timers/"
"""Prefix of the committed timers (the Runtime's scheduler reads them)."""

PLAN_STEP = "plan_step"
PLAN_END = "plan_end"
"""Timer payload kinds of a plan."""


def timer_key(timer_id: str) -> str:
    """``scheduler/timers/<timer_id>``."""
    return f"{TIMERS_PREFIX}{timer_id}"


def step_timer_id(plan_id: str, step_id: str, at: datetime) -> str:
    """``plan:<plan_id>:<step_id>:<occurrence>`` (the occurrence as ``YYYYMMDDTHHMMSSZ``)."""
    return f"plan:{plan_id}:{step_id}:{at.strftime('%Y%m%dT%H%M%SZ')}"


def end_timer_id(plan_id: str, version: int) -> str:
    """``plan:<plan_id>:end:v<version>``."""
    return f"plan:{plan_id}:end:v{version}"


def timer_record(timer_id: str, due_at: datetime, status: str, payload: dict[str, Any]) -> Delta:
    """One timer record in the Runtime's shape."""
    return Delta(
        key=timer_key(timer_id),
        value={
            "timer_id": timer_id,
            "due_at": due_at.isoformat(),
            "status": status,
            "payload": payload,
        },
    )


def step_timer(plan: "Plan", step: "Step", at: datetime, *, status: str = "pending") -> Delta:
    """The timer record of one occurrence of ``step``."""
    return timer_record(
        step_timer_id(plan.plan_id, step.step_id, at),
        at,
        status,
        {
            "kind": PLAN_STEP,
            "plan_id": plan.plan_id,
            "plan_version": plan.version,
            "step_id": step.step_id,
            "at": at.isoformat(),
        },
    )


def end_timer(plan: "Plan", *, status: str = "pending") -> Delta | None:
    """The ``plan_end`` timer of ``plan``, when it has an ``ends``."""
    if plan.ends is None:
        return None
    return timer_record(
        end_timer_id(plan.plan_id, plan.version),
        plan.ends,
        status,
        {"kind": PLAN_END, "plan_id": plan.plan_id, "plan_version": plan.version},
    )


def discard(pending: Iterable[StateRecord], *, plan_id: str, now: datetime) -> list[Delta]:
    """Mark the pending timers of ``plan_id`` among ``pending`` as ``discarded``."""
    deltas: list[Delta] = []
    for record in pending:
        payload = record.value.get("payload")
        if not isinstance(payload, dict) or payload.get("plan_id") != plan_id:
            continue
        if record.value.get("status") != "pending":
            continue
        deltas.append(
            Delta(
                key=record.key,
                value={**record.value, "status": "discarded", "discarded_at": now.isoformat()},
            )
        )
    return deltas
