"""The plan check: what a wake shows the model when plans and what they are about disagree
(#909, spec §14 rule 16).

Pure functions over the entries, plans and open work a wake already reads. A **stale** gap is an
active plan with a next step to come while an entry it is about has moved on: the entry is
missing or retired, or it changed after the plan was last set, or the plan's next step falls
after the entry's ``until``. An **uncovered** gap is a commitment the user stated, still ahead,
that no active plan and no open non-``ui.*`` command keeps. The facade puts each due gap's
``line`` in ``WOKE_BY.must_answer``; each (entry version, plan version) is shown to at most two
decisions — the wake that found it and one ``plan_check`` wake — and is then recorded as unmet
and dropped (:func:`due`, the ``surface/plan_check/`` markers).
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from ppma.core.commander.plans import Plan, first_occurrence
from ppma.core.commander.work import WorkRecord
from ppma.core.decisions import CommandDraft
from ppma.core.surface.entry import Entry, Origin

PLAN_CHECK_PREFIX = "surface/plan_check/"
"""Prefix of the plan check's markers (#909): one per gap, at ``<prefix><gap.key>``."""

MAX_GAPS = 8
"""The most gaps one wake shows the model (#909), counted after the answered ones are left out
(:func:`due`), so the rest are shown on a later wake once these are answered."""


@dataclass(frozen=True, slots=True)
class Gap:
    """One thing the Core found out of step (#909): a plan against an entry it is about, or a
    commitment with nothing keeping it."""

    kind: Literal["stale", "uncovered"]
    entry_id: str
    plan_id: str | None
    key: str
    """The marker's key part: ``stale:<plan_id>:<entry_id>`` or ``uncovered:<entry_id>``."""
    stamp: str
    """The versions checked: the entry's ``times.last_changed`` (``missing`` with no entry), plus
    ``|v<version>`` of the plan for a stale gap. A changed stamp makes the gap due again."""
    line: str
    """The sentence ``WOKE_BY.must_answer`` shows the model."""


def marker_key(gap: Gap) -> str:
    """``surface/plan_check/<gap.key>``."""
    return f"{PLAN_CHECK_PREFIX}{gap.key}"


def next_step(plan: Plan, *, now: datetime) -> datetime | None:
    """The plan's earliest step occurrence at or after ``now`` (``None`` when it has none)."""
    found = [at for step in plan.steps if (at := first_occurrence(step, now=now)) is not None]
    return min(found) if found else None


def find_gaps(
    entries: Mapping[str, Entry],
    plans: Mapping[str, Plan],
    work: Mapping[str, WorkRecord],
    *,
    scope: Iterable[str],
    now: datetime,
) -> tuple[Gap, ...]:
    """The gaps among ``scope``'s entries (#909), sorted by key (:func:`due` caps them).

    Only an entry in ``scope`` counts. A stale gap needs an active plan with a next occurrence
    at or after ``now`` and one of its ``about`` entries in scope that is missing, retired,
    newer than the plan's last change, or ending (``until``) before the plan's next step. An
    uncovered gap needs an active user-stated commitment in scope whose ``until`` lies ahead,
    with no active plan about it and no open non-``ui.*`` command about it. An ``until`` the Core
    set as its default is attention, not a date someone stated (``until_default``): rule 16
    leaves it out of both kinds, so the Core's own week never reads as the user's deadline
    (#1279 review F2).
    """
    scoped = frozenset(scope)
    found: list[Gap] = []
    for plan_id in sorted(plans):
        plan = plans[plan_id]
        if not plan.active:
            continue
        next_at = next_step(plan, now=now)
        if next_at is None:
            continue
        for entry_id in plan.about:
            if entry_id not in scoped:
                continue
            gap = _stale_gap(plan, entry_id, entries.get(entry_id), next_at)
            if gap is not None:
                found.append(gap)
    for entry_id in sorted(scoped):
        entry = entries.get(entry_id)
        if (
            entry is not None
            and entry.active
            and entry.category == "commitment"
            and entry.origin is Origin.USER
            and entry.until is not None
            and not entry.until_default
            and entry.until > now
            and not _kept(entry_id, plans, work)
        ):
            found.append(
                Gap(
                    kind="uncovered",
                    entry_id=entry_id,
                    plan_id=None,
                    key=f"uncovered:{entry_id}",
                    stamp=entry.times.last_changed.isoformat(),
                    line=(
                        f'commitment {entry_id} "{entry.claim.text}" '
                        f"(until {entry.until.isoformat()}) that the user stated has no plan "
                        "and no command keeping it. Install a reminder plan at a sensible "
                        "default time now and say that time in review, even while a question "
                        "about the time is open (amend it when the answer comes), or say in "
                        "review why it needs none."
                    ),
                )
            )
    return tuple(sorted(found, key=lambda gap: gap.key))


def addressed(gap: Gap, plans_touched: Sequence[Plan], commands: Sequence[CommandDraft]) -> bool:
    """Whether the decision that touched ``plans_touched`` and issued ``commands`` answered
    ``gap`` (#909): a stale one by amending, stopping or rebinding its plan (the decision names
    the plan or the entry), an uncovered one by installing a plan about the entry or issuing a
    non-``ui.*`` command that keeps it."""
    if gap.kind == "stale":
        return any(
            plan.plan_id == gap.plan_id or gap.entry_id in plan.about for plan in plans_touched
        )
    if any(gap.entry_id in plan.about for plan in plans_touched):
        return True
    return any(
        not command.type.startswith("ui.") and gap.entry_id in command.about for command in commands
    )


def due(gaps: Sequence[Gap], markers: Mapping[str, Mapping[str, Any]]) -> tuple[Gap, ...]:
    """The gaps still to show (#909): each (entry version, plan version) is shown to at most two
    decisions — the wake that found it and one ``plan_check`` wake.

    A marker whose ``stamp`` still matches ends the matter when it is ``resolved``: the model
    answered the gap, or it was already rewoken and seen by a second decision, which recorded it
    as unmet (``resolved`` with ``gave_up``). A marker written by the first decision (``rewoken``
    alone) keeps the gap due for exactly that one ``plan_check`` wake; a changed stamp (the entry
    or the plan moved again) makes it due again. ``markers`` maps the full record keys
    (:func:`marker_key`) to their values. At most :data:`MAX_GAPS` are kept, counted after the
    answered ones are left out, so a gap past the cap is shown once those before it are answered
    (#971 review F1).
    """
    kept: list[Gap] = []
    for gap in gaps:
        marker = markers.get(marker_key(gap))
        if (
            isinstance(marker, Mapping)
            and marker.get("stamp") == gap.stamp
            and marker.get("resolved") is True
        ):
            continue
        kept.append(gap)
    return tuple(kept[:MAX_GAPS])


def is_overrun(
    gap: Gap, entries: Mapping[str, Entry], plans: Mapping[str, Plan], *, now: datetime
) -> bool:
    """Whether ``gap`` is the stale kind whose plan's next step falls after its entry's ``until``
    (case (c), #909): the one a decision can create by amending a plan away from the entry it is
    about. A Core default is not such an end (#1279 review F2)."""
    if gap.kind != "stale" or gap.plan_id is None:
        return False
    plan = plans.get(gap.plan_id)
    entry = entries.get(gap.entry_id)
    if plan is None or entry is None or not entry.active or entry.until is None:
        return False
    if entry.until_default:
        return False
    at = next_step(plan, now=now)
    return at is not None and at > entry.until


def _stale_gap(plan: Plan, entry_id: str, entry: Entry | None, next_at: datetime) -> Gap | None:
    """The stale gap of ``plan`` against one entry of its ``about``, or ``None`` when the plan
    still fits it."""
    reason: str | None = None
    stamp = "missing"
    if entry is None:
        reason = "is missing"
    else:
        stamp = entry.times.last_changed.isoformat()
        if entry.lifecycle.state == "retired":
            reason = "was retired"
            if entry.lifecycle.replaced_by is not None:
                reason = f"{reason} and replaced by {entry.lifecycle.replaced_by}"
        elif entry.times.last_changed > plan.updated_at:
            reason = "changed after the plan was set"
        elif entry.until is not None and not entry.until_default and next_at > entry.until:
            reason = f"ends ({entry.until.isoformat()}) before the plan's next step"
    if reason is None:
        return None
    about = f'{entry_id} "{entry.claim.text}"' if entry is not None else entry_id
    until = ""
    if entry is not None and entry.until is not None:
        end = "PPMA's default end" if entry.until_default else "until"
        until = f" ({end} {entry.until.isoformat()})"
    return Gap(
        kind="stale",
        entry_id=entry_id,
        plan_id=plan.plan_id,
        key=f"stale:{plan.plan_id}:{entry_id}",
        stamp=f"{stamp}|v{plan.version}",
        line=(
            f"plan {plan.plan_id} (next step {next_at.isoformat()}) is about {about}{until}, "
            f"which {reason}. Amend its steps to fit what the entry says now, stop it, or say "
            "in review why it still fits. If the entry is behind the plan, tell the user which "
            "time holds."
        ),
    )


def _kept(entry_id: str, plans: Mapping[str, Plan], work: Mapping[str, WorkRecord]) -> bool:
    """Whether an active plan or an open non-``ui.*`` command keeps the commitment (#909).

    An open question (a ``ui.*`` command, an ask included) does not keep it: the reminder is
    installed at a default time even while the question is open.
    """
    if any(plan.active and entry_id in plan.about for plan in plans.values()):
        return True
    return any(
        record.kind == "command"
        and record.open
        and record.type is not None
        and not record.type.startswith("ui.")
        and entry_id in record.about
        for record in work.values()
    )
