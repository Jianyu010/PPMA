"""Plan operations: validating what the model answered and turning the ops into deltas.

Effect steps are validated at install and amend with the same per-command check as commands
(``tools.check_command``): a step no registered app can execute is dropped with a
``BasisRef("unmet", ...)``, and an op left with no valid step is dropped with the reason, so a
plan never issues to a target that cannot answer (rules 9 and 10). ``apply_ops`` reads the
plans and pending timers the ops touch and returns the deltas the facade commits.
"""

import logging
import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime

from pydantic import ValidationError

from ppma.core.commander.answers import PlanOpAnswer, StepModel
from ppma.core.commander.plan_timers import PLAN_END, PLAN_STEP, TIMERS_PREFIX
from ppma.core.commander.plans import (
    PLANS_PREFIX,
    Plan,
    PlanOp,
    Step,
    amend,
    install,
    parse_duration,
    stop,
)
from ppma.core.commander.tools import check_command
from ppma.core.decisions import BasisRef, Delta
from ppma.storage.ports.read import StateReader, StateRecord
from ppma_contracts.manifest import AppManifest

logger = logging.getLogger(__name__)

KEY_SAFE = re.compile(r"[A-Za-z0-9_.-]{1,64}")
KEY_RULE = "must be 1-64 letters, digits, '_', '.' or '-' (ids are joined with ':' in timer keys)"


def _step_problem(
    step: StepModel, manifests: Mapping[str, AppManifest], now: datetime, space: str | None
) -> str | None:
    if step.every is not None:
        try:
            parse_duration(step.every)
        except ValueError as exc:
            return str(exc)
    elif step.at is None:
        return "a step needs `at` or `every`"
    elif step.at < now:
        return f"`at` {step.at.isoformat()} is in the past"
    if step.kind == "effect":
        if step.command is None:
            return "an effect step needs `command`"
        return check_command(
            step.command.target, step.command.type, step.command.args, manifests, space=space
        )
    if not step.question:
        return "a review step needs `question`"
    return None


def validate_op(
    answered: PlanOpAnswer,
    manifests: Mapping[str, AppManifest],
    *,
    now: datetime,
    ids: Callable[[], str],
    space: str | None,
) -> tuple[PlanOp | None, tuple[BasisRef, ...]]:
    """The op with its valid steps, or ``None`` with the reason; unmet refs for dropped steps.

    ``space`` is where the plan would run (``None`` only where no space applies, a pure unit
    test): a step naming an app that answers nowhere in it (the inbox outside the space it
    follows, #646) is dropped like any other unmet step."""
    plan_id = answered.plan_id.strip() or (ids() if answered.op == "install" else "")
    if not plan_id:
        return None, (BasisRef("unmet", f"plan.{answered.op}", "no plan_id"),)
    if not KEY_SAFE.fullmatch(plan_id):
        return None, (BasisRef("unmet", f"plan.{answered.op}", f"plan_id {plan_id!r} {KEY_RULE}"),)
    unmet: list[BasisRef] = []
    steps: list[Step] = []
    seen: set[str] = set()
    for step in answered.steps:
        ref = f"plan.{plan_id}.{step.step_id}"
        if step.step_id in seen:
            unmet.append(BasisRef("unmet", ref, "duplicate step_id"))
            continue
        if not KEY_SAFE.fullmatch(step.step_id):
            unmet.append(BasisRef("unmet", ref, f"step_id {step.step_id!r} {KEY_RULE}"))
            continue
        problem = _step_problem(step, manifests, now, space)
        if problem is not None:
            unmet.append(BasisRef("unmet", ref, problem))
            continue
        seen.add(step.step_id)
        steps.append(Step.model_validate(step.model_dump(by_alias=True)))
    if answered.op != "stop" and not steps:
        reason = "no valid step" if answered.steps else "no steps"
        unmet.append(BasisRef("unmet", f"plan.{plan_id}", f"{answered.op} dropped: {reason}"))
        return None, tuple(unmet)
    op = PlanOp(
        op=answered.op,
        plan_id=plan_id,
        about=tuple(dict.fromkeys(answered.about)),
        ends=answered.ends,
        steps=tuple(steps),
    )
    return op, tuple(unmet)


def parse_plans(records: Iterable[StateRecord]) -> dict[str, Plan]:
    """The plans among ``records``, by id; one that does not parse is skipped."""
    found: dict[str, Plan] = {}
    for record in records:
        try:
            plan = Plan.model_validate(record.value)
        except ValidationError as exc:
            logger.warning("Plan record %r does not parse; skipped: %s", record.key, exc)
            continue
        found[plan.plan_id] = plan
    return found


async def load_plans(state: StateReader, space: str) -> dict[str, Plan]:
    """Every plan of ``space`` (any status), by id."""
    return parse_plans(await state.list(space, prefix=PLANS_PREFIX))


async def pending_timers(state: StateReader, space: str) -> list[StateRecord]:
    """The pending ``plan_step`` and ``plan_end`` timers of ``space``."""
    found: list[StateRecord] = []
    for record in await state.list(space, prefix=TIMERS_PREFIX):
        payload = record.value.get("payload")
        if not isinstance(payload, Mapping) or payload.get("kind") not in (PLAN_STEP, PLAN_END):
            continue
        if record.value.get("status") == "pending":
            found.append(record)
    return found


@dataclass(frozen=True, slots=True)
class PlanResult:
    """What applying the ops yields: the deltas, the plans as they will be, unmet refs."""

    deltas: tuple[Delta, ...] = ()
    plans: tuple[Plan, ...] = ()
    unmet: tuple[BasisRef, ...] = ()
    notes: tuple[str, ...] = field(default=())


async def apply_ops(
    state: StateReader,
    space: str,
    ops: Sequence[PlanOp],
    *,
    decision_id: str,
    now: datetime,
    proposed_by: tuple[str, ...] = (),
) -> PlanResult:
    """Turn validated ops into deltas against the space's plans and pending timers.

    ``install`` of an existing plan amends it; ``amend`` or ``stop`` of an unknown plan is
    unmet. The facade commits the deltas with its decision; ``proposed_by`` is the missions whose
    reports the decision answered, recorded on a plan it installs (#774).
    """
    if not ops:
        return PlanResult()
    plans = await load_plans(state, space)
    pending = await pending_timers(state, space)
    deltas: list[Delta] = []
    touched: list[Plan] = []
    unmet: list[BasisRef] = []
    notes: list[str] = []
    for op in ops:
        existing = plans.get(op.plan_id)
        if op.op == "stop":
            if existing is None or not existing.active:
                unmet.append(BasisRef("unmet", f"plan.{op.plan_id}", "stop: no active plan"))
                continue
            plan, new = stop(existing, now=now, pending=pending)
        elif existing is not None and existing.active:
            # An install over an active plan amends it; only an install took a mission's report
            # (a plain amend keeps the missions the plan already names, #774).
            plan, new = amend(
                existing,
                op,
                now=now,
                pending=pending,
                proposed_by=proposed_by if op.op == "install" else (),
            )
            if op.op == "install":
                notes.append(f"plan {op.plan_id} exists: installed as version {plan.version}")
        elif op.op == "amend":
            unmet.append(BasisRef("unmet", f"plan.{op.plan_id}", "amend: no active plan"))
            continue
        else:
            version = 1 if existing is None else existing.version + 1
            plan = Plan(
                plan_id=op.plan_id,
                version=version,
                about=op.about,
                ends=op.ends,
                steps=op.steps,
                flow_sources=op.flow_sources,
                installed_by=decision_id,
                installed_at=now,
                updated_at=now,
                proposed_by=proposed_by,
            )
            new = install(plan, now=now)
        plans[op.plan_id] = plan
        touched.append(plan)
        deltas.extend(new)
    return PlanResult(tuple(deltas), tuple(touched), tuple(unmet), tuple(notes))


__all__ = [
    "PlanResult",
    "apply_ops",
    "load_plans",
    "parse_plans",
    "pending_timers",
    "validate_op",
]
