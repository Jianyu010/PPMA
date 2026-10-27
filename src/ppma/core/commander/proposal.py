"""``CommandProposal``: what one wake wants committed, and the skeleton nodes it implies.

The Commander never commits (plan §9.1): the facade calibrates the drafts, fills deadlines,
withholds expired commands, applies the plan ops (``plan_ops.apply_ops``), writes the work and
wake records and commits once. Command ids exist only then (``commit.command_id(decision_id,
index)``), so the skeleton nodes are built by :meth:`CommandProposal.nodes` once the facade
knows them: the simpler of the two options the plan leaves open, and the proposal stays a
value.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from ppma.core.asking import Cost
from ppma.core.commander.filter_ops import FilterOp
from ppma.core.commander.holding import HoldChange
from ppma.core.commander.mission_ops import MissionCommand
from ppma.core.commander.plans import Plan, PlanOp
from ppma.core.commander.work import WorkRecord
from ppma.core.decisions import BasisRef, CommandDraft, DispatchRequest, Refusal
from ppma.core.skeleton.nodes import Node, command_node, decision_node, mission_node, plan_node


@dataclass(frozen=True, slots=True)
class HeldDispatch:
    """A decided mission the Core holds until its own decision's answers are in (#252).

    The proposal cannot carry the ``DispatchRequest`` (nothing is dispatched yet), but the owner
    should still see the work that is coming. ``waiting`` holds the positions, in
    ``CommandProposal.commands``, of the queries and asks whose answers release the mission.
    """

    title: str
    goal: str
    about: tuple[str, ...]
    waiting: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class CommandProposal:
    """One wake's result: the drafts, the unmet capabilities, the plan ops and the basis.

    ``relied_on`` lists the state keys whose version the facade re-checks before committing
    (plan §9.1 rule 4); ``skipped`` is set, with nothing issued, when the ask failed for good.
    """

    review: str
    commands: tuple[CommandDraft, ...] = ()
    unmet: tuple[str, ...] = ()
    dispatch: DispatchRequest | None = None
    held_dispatch: HeldDispatch | None = None
    """The mission this decision holds for its own queries or asks (#252, #839)."""
    plans: tuple[PlanOp, ...] = ()
    filters: tuple[FilterOp, ...] = ()
    """Intake filter installs and lifts (ADR-0042): the facade commits them with the decision."""
    missions: tuple[MissionCommand, ...] = ()
    mission_notes: tuple[str, ...] = ()
    silence: str | None = None
    basis: tuple[BasisRef, ...] = ()
    cost: Cost = field(default_factory=Cost)
    relied_on: tuple[str, ...] = ()
    skipped: str | None = None
    refusal: Refusal | None = None
    """The engine-clearance refusal behind ``skipped``, when the failed ask was one (#559)."""
    plugin_refs: tuple[str, ...] = ()
    """The plug-in versions in force (the decision node's ``used`` links)."""
    about: tuple[str, ...] = ()
    """Every entry id the commands, dispatch and plan ops are bound to (distinct, in order)."""
    work: tuple[WorkRecord, ...] = ()
    """The open work the Commander saw (its keys are in ``relied_on``): the facade settles the
    finished records among it (``work.closed``, #377)."""
    flow_pending: tuple[tuple[str, str, str], ...] = ()
    """``(label, target, command type)`` of each command held because the owner has not decided
    whether the label may reach the target (ADR-0033): the facade records them as pending."""
    holds: tuple[HoldChange, ...] = ()
    """Rule 15's changes to holder records (ADR-0039): the facade commits them with the issued
    commands' ids."""

    @property
    def acts(self) -> bool:
        """True when something is issued, dispatched or planned."""
        return bool(
            self.commands
            or self.dispatch is not None
            or self.plans
            or self.filters
            or self.missions
        )

    @property
    def rationale(self) -> str:
        """The decision's one-line rationale: the failure, the silence or the review."""
        if self.skipped is not None:
            return self.skipped
        if self.silence is not None and not self.acts:
            return f"silence: {self.silence}"
        return self.review or "no review given"

    def nodes(
        self,
        decision_id: str,
        kind: str,
        *,
        caused_by: str,
        at: datetime,
        command_ids: Sequence[str] = (),
        dispatch_id: str | None = None,
        plans: Sequence[Plan] = (),
    ) -> tuple[Node, ...]:
        """The skeleton nodes of this decision once the facade knows the ids it committed.

        ``command_ids`` align with ``commands`` (the facade's ``command_id(decision_id, i)``,
        only for the commands it actually issued, with ``""`` for a withheld one); ``plans``
        are the plans as ``apply_ops`` left them.
        """
        produced = [command_id for command_id in command_ids if command_id]
        if dispatch_id is not None:
            produced.append(dispatch_id)
        produced.extend(plan.plan_id for plan in plans)
        nodes: list[Node] = [
            decision_node(
                decision_id,
                kind,
                self.rationale,
                at=at,
                caused_by=caused_by,
                produced=produced,
                used=self.plugin_refs,
                relied_on=self.about,
            )
        ]
        for command_id, draft in zip(command_ids, self.commands, strict=False):
            if not command_id:
                continue
            nodes.append(
                command_node(
                    command_id,
                    decision_id,
                    draft.target,
                    draft.type,
                    draft.about,
                    at=at,
                    summary=f"{draft.type} -> {draft.target}: {draft.rationale}",
                )
            )
        if dispatch_id is not None and self.dispatch is not None:
            nodes.append(
                mission_node(
                    dispatch_id,
                    decision_id,
                    self.dispatch.goal,
                    at=at,
                    about=self.dispatch.sources,
                )
            )
        for plan in plans:
            nodes.append(
                plan_node(
                    plan.plan_id,
                    plan.version,
                    decision_id,
                    plan.about,
                    at=at,
                    summary=f"plan v{plan.version} ({plan.status}): {len(plan.steps)} step(s)",
                )
            )
        return tuple(nodes)
