"""One Commander wake, committed once (plan §9.1 rules 4 and 5).

``Wake.run`` reads the space's wake records, asks the Commander once, and commits the decision:
calibrated commands with their open-work records and durable expiry timers, the dispatch, the
plan deltas, the skeleton nodes, the deletion of the wake records it consumed, the closing of
the finished work it saw (``work.closed``, #377), and the retiring of the rule 2 episode of each
``user.request`` it answered (rule 14, #691). Before the
commit it re-reads the keys the Commander relied on; a key that changed reruns the ask (at most
three times), any other newer version only rebuilds the deltas. A failed ask is recorded and the
wake records are consumed, so a dead wake never loops.
"""

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime

from ppma.core.commander.commander import Commander
from ppma.core.commander.plan_ops import apply_ops
from ppma.core.commander.proposal import CommandProposal
from ppma.core.commander.tools import MANIFESTS_PREFIX
from ppma.core.commander.wakes import WAKE_PREFIX, woke_by_from
from ppma.core.commander.work import WorkRecord, closed
from ppma.core.commit import PPMA_TRIGGER_FAILED, command_id
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, BasisRef, CommandDraft, DecisionKind, Delta
from ppma.core.facade.commits import Commit, decision, decision_kind
from ppma.core.flow import state as flow_state
from ppma.core.ingestor.applying import core_actor
from ppma.core.ingestor.proposal import USER_REQUEST_WAKE, until_timer_key
from ppma.core.ingestor.surfaces import entry_key
from ppma.core.ingestor.user_words import answered_requests
from ppma.core.records import SYSTEM_SPACE
from ppma.core.skeleton.nodes import Node, entry_node
from ppma.core.surface import holding
from ppma.core.surface.entry import Hold
from ppma.core.surface.primitives import set_holder
from ppma.storage.ports.read import StateRecord
from ppma_contracts.standard import UI_ASK

logger = logging.getLogger(__name__)

RERUNS = 3
"""How often a wake reruns its ask because a relied-on key changed meanwhile (spec §15)."""

COMMAND_EXPIRY = "command_expiry"


class ReliedOnChanged(Exception):
    """A key the Commander relied on changed between its read and the commit."""


@dataclass(frozen=True, slots=True)
class WakeInput:
    """What the facade adds to the wake records: kinds, refs and text of its own trigger."""

    kinds: tuple[str, ...] = ()
    refs: tuple[str, ...] = ()
    text: str = ""
    deltas: tuple[Delta, ...] = ()
    """Deltas the facade wants in the same commit (a fired timer's completion)."""


NO_INPUT = WakeInput()
"""A wake with nothing added by the facade (a plain surface change)."""


class Wake:
    """Runs and commits Commander wakes for the facade."""

    def __init__(self, commit: Commit, commander: Commander, *, ids: Callable[[], str]) -> None:
        self._commit = commit
        self._commander = commander
        self._ids = ids

    async def due(self, space: str) -> list[StateRecord]:
        """The wake records of ``space``."""
        return list(await self._commit.state.list(space, prefix=WAKE_PREFIX))

    async def run(self, space: str, *, trigger: str, extra: WakeInput = NO_INPUT) -> Handled | None:
        """One wake; ``None`` when nothing woke the Commander (no records, nothing extra)."""
        for _ in range(RERUNS):
            wakes = await self.due(space)
            if not wakes and not extra.kinds:
                return None
            woke_by = woke_by_from(wakes, kinds=extra.kinds, refs=extra.refs, text=extra.text)
            # The versions the Commander reads are taken *before* the ask: an entry intake rewrites
            # while the model is thinking must rerun the ask, not pass the pre-commit check.
            before = await self._surface_versions(space)
            manifests = await self._manifest_versions()
            flows = await flow_state.versions(self._commit.state, space)
            proposal = await self._commander.wake(space, woke_by)
            snapshot: dict[str, int | None] = {}
            for key in proposal.relied_on:
                if key in before:
                    snapshot[key] = before[key]
                elif key.startswith("surface/"):
                    # Appeared during the ask: the commit-time check sees it and reruns.
                    snapshot[key] = None
                else:
                    snapshot[key] = (await self._versions(space, (key,)))[key]
            try:
                return await self._commit_proposal(
                    space,
                    proposal,
                    wakes,
                    snapshot,
                    manifests=manifests,
                    flows=flows,
                    trigger=trigger,
                    extra=extra,
                )
            except ReliedOnChanged:
                logger.info("v0 wake on %s: a relied-on entry changed; asking again", trigger)
        raise AssertionError("unreachable")

    async def _versions(self, space: str, keys: Sequence[str]) -> dict[str, int | None]:
        found: dict[str, int | None] = {}
        for key in keys:
            record = await self._commit.state.get(space, key)
            found[key] = None if record is None else record.version
        return found

    async def _manifest_versions(self) -> dict[str, int]:
        """Every app manifest's version: the tools a proposal was validated against."""
        found = await self._commit.state.list(SYSTEM_SPACE, prefix=MANIFESTS_PREFIX)
        return {record.key: record.version for record in found}

    async def _surface_versions(self, space: str) -> dict[str, int | None]:
        """Every ``surface/`` record's version (entries, work, plans), one read."""
        records = await self._commit.state.list(space, prefix="surface/")
        return {record.key: record.version for record in records}

    async def _commit_proposal(
        self,
        space: str,
        proposal: CommandProposal,
        wakes: Sequence[StateRecord],
        snapshot: dict[str, int | None],
        *,
        manifests: dict[str, int],
        flows: dict[str, int],
        trigger: str,
        extra: WakeInput,
    ) -> Handled:
        consumed = tuple(Delta(key=record.key, value=None) for record in wakes)
        # A failed ask decided nothing, so the finished work it read stays open: the next decision
        # that sees it settles it (#377), instead of the silence or answer vanishing unseen.
        if proposal.skipped is not None:
            return await self._record_failure(
                space, proposal, consumed, trigger=trigger, extra=extra
            )
        # The decision that woke us (the Ingestor's) is the readable cause of this one; a timer
        # or a surface version has no node to read.
        decision_id = self._ids()
        issued = self._commit.issue(proposal.commands)
        now = self._commit.clock()
        command_ids = [command_id(decision_id, index) for index in range(len(issued.commands))]
        # ``nodes`` aligns ids with the proposal's drafts: a withheld draft keeps its position.
        aligned = [""] * len(proposal.commands)
        for issued_id, position in zip(command_ids, issued.kept, strict=True):
            aligned[position] = issued_id
        dispatch_id = self._ids() if proposal.dispatch is not None else None
        plan_result = await apply_ops(
            self._commit.state, space, proposal.plans, decision_id=decision_id, now=now
        )
        rationale = proposal.rationale
        if issued.withheld:
            rationale = f"{rationale} — not issued: {'; '.join(issued.withheld)}"
        if plan_result.notes:
            rationale = f"{rationale} — plans: {'; '.join(plan_result.notes)}"
        basis = (*proposal.basis, *plan_result.unmet)

        async def build(version: int) -> ActivationDecision:
            if await self._versions(space, tuple(snapshot)) != snapshot:
                raise ReliedOnChanged
            if (issued.commands or proposal.plans) and await self._manifest_versions() != manifests:
                # An app re-registered while the model was thinking: its tools may have changed.
                raise ReliedOnChanged
            if (
                issued.commands or proposal.plans or proposal.dispatch or proposal.flow_pending
            ) and await flow_state.versions(self._commit.state, space) != flows:
                # The owner changed a clearance or a label: rule 13 must see the new answer.
                raise ReliedOnChanged
            deltas: list[Delta] = [*extra.deltas, *consumed, *plan_result.deltas]
            if proposal.flow_pending:
                current = await flow_state.load(self._commit.state, space)
                deltas.extend(flow_state.pending_deltas(proposal.flow_pending, current, at=now))
            seen = {record.id: record for record in proposal.work}
            deltas.extend(
                self._commit.work_delta(record) for record in closed(seen.values(), seen, at=now)
            )
            for issued_id, draft in zip(command_ids, issued.commands, strict=True):
                deltas.append(
                    self._commit.work_delta(
                        WorkRecord(
                            kind="command",
                            id=issued_id,
                            about=draft.about,
                            target=draft.target,
                            type=draft.type,
                            title=f"{draft.type} to {draft.target}",
                            issued_at=now,
                            decision_id=decision_id,
                            expires_at=draft.expires_at,
                            asks_in_row=draft.asks_in_row,
                            question=ask_question(draft),
                        )
                    )
                )
                if draft.expires_at is not None:
                    deltas.append(self._commit.expiry_timer(issued_id, draft.expires_at))
            if proposal.dispatch is not None and dispatch_id is not None:
                deltas.append(
                    self._commit.work_delta(
                        WorkRecord(
                            kind="dispatch",
                            id=dispatch_id,
                            about=proposal.dispatch.sources,
                            goal=proposal.dispatch.goal,
                            title=proposal.dispatch.title,
                            issued_at=now,
                            decision_id=decision_id,
                            expires_at=proposal.dispatch.deadline,
                        )
                    )
                )
            kind = decision_kind(deltas, issued.commands, proposal.dispatch)
            nodes = proposal.nodes(
                decision_id,
                kind.value,
                caused_by=wakes[0].key.removeprefix(WAKE_PREFIX) if wakes else trigger,
                at=now,
                command_ids=aligned,
                dispatch_id=dispatch_id,
                plans=plan_result.plans,
            )
            held = await self._holds(
                space, proposal, aligned, decision_id=decision_id, trigger=trigger
            )
            deltas.extend(held.deltas)
            nodes = (*nodes, *held.nodes)
            answered = await self._answered(
                space, wakes, proposal, decision_id=decision_id, trigger=trigger
            )
            deltas.extend(answered.deltas)
            nodes = (*nodes, *answered.nodes)
            deltas.extend(await self._commit.nodes_deltas(space, nodes))
            return decision(
                decision_id,
                rationale=f"{rationale}{answered.note}",
                basis=basis,
                deltas=deltas,
                commands=issued.commands,
                dispatch=proposal.dispatch,
                expected_version=version,
            )

        return await self._commit.apply(
            space,
            build,
            trigger=trigger,
            confidences=issued.confidences,
            dispatch_id=dispatch_id,
            requested_by="ppma" if dispatch_id is not None else None,
        )

    async def _holds(
        self,
        space: str,
        proposal: CommandProposal,
        aligned: Sequence[str],
        *,
        decision_id: str,
        trigger: str,
    ) -> "_Answered":
        """Rule 15's holder changes (ADR-0039), with the ids of the commands that made them; a
        change whose command was withheld at issue is dropped."""
        if not proposal.holds:
            return _Answered()
        entries = await self._commit.entries(space)
        now = self._commit.clock()
        actor = core_actor(trigger, at=now)
        changed: dict[str, None] = {}
        for change in proposal.holds:
            command = aligned[change.command] if change.command is not None else None
            if change.command is not None and not command:
                continue
            entry = entries.get(change.entry_id)
            if entry is None or not entry.active or entry.hold is None:
                continue
            hold = held_after(entry.hold, change.kind, command, decision_id=decision_id, now=now)
            if hold != entry.hold:
                set_holder(entries, actor, entry.entry_id, hold)
                changed[entry.entry_id] = None
        if not changed:
            return _Answered()
        return _Answered(
            deltas=tuple(
                Delta(key=entry_key(entry_id), value=entries[entry_id].model_dump(mode="json"))
                for entry_id in changed
            ),
            nodes=tuple(entry_node(entries[entry_id]) for entry_id in changed),
        )

    async def _answered(
        self,
        space: str,
        wakes: Sequence[StateRecord],
        proposal: CommandProposal,
        *,
        decision_id: str,
        trigger: str,
    ) -> "_Answered":
        """Rule 14 (#691): the request episodes this decision answered, retired by the Core.

        The episodes are among the refs of the consumed ``user_request`` wake records (the entries
        the request's intake changed); one a plan of this decision is bound to stays.
        """
        named = [
            str(ref)
            for record in wakes
            if USER_REQUEST_WAKE in record.value.get("kinds", ())
            for ref in record.value.get("refs", ())
        ]
        if not named:
            return _Answered()
        entries = await self._commit.entries(space)
        keep = {entry_id for op in proposal.plans for entry_id in op.about}
        actor = core_actor(trigger, at=self._commit.clock())
        retired = answered_requests(entries, named, actor, decision_id=decision_id, keep=keep)
        if not retired:
            return _Answered()
        deltas: list[Delta] = []
        for entry in retired:
            deltas.append(Delta(key=entry_key(entry.entry_id), value=entry.model_dump(mode="json")))
            timer = await self._commit.state.get(space, until_timer_key(entry.entry_id))
            if timer is not None and timer.value.get("status") == "pending":
                deltas.append(Delta(key=timer.key, value={**timer.value, "status": "discarded"}))
        ids = ", ".join(entry.entry_id for entry in retired)
        return _Answered(
            deltas=tuple(deltas),
            nodes=tuple(entry_node(entry) for entry in retired),
            note=f" — rule 14: answered, retired {ids}",
        )

    async def _record_failure(
        self,
        space: str,
        proposal: CommandProposal,
        consumed: tuple[Delta, ...],
        *,
        trigger: str,
        extra: WakeInput,
    ) -> Handled:
        """Rule 9: the failed ask is recorded and its wake records consumed, nothing issued."""
        reason = proposal.skipped or "the Commander's ask failed"
        decision_id = self._ids()
        rationale = f"could not decide on {trigger} because {reason}"

        async def build(version: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale=rationale,
                basis=(*proposal.basis, BasisRef("failure", trigger, reason)),
                deltas=(*extra.deltas, *consumed),
                expected_version=version,
            )

        handled = await self._commit.apply(space, build, trigger=trigger)
        await self._commit.committer.emit(
            space,
            PPMA_TRIGGER_FAILED,
            {"trigger": trigger, "reason": reason, "decision_id": decision_id},
        )
        return handled


def held_after(
    hold: Hold, kind: str, command: str | None, *, decision_id: str, now: datetime
) -> Hold:
    """The holder record after one of rule 15's changes."""
    if kind == "claim" and command is not None:
        return holding.claimed(hold, command)
    if kind == "ask" and command is not None:
        return holding.ask_issued(hold, command)
    if kind == "internal":
        return holding.claimed_internally(hold, decision_id, now=now)
    if kind == "release":
        return holding.released(hold, trigger=command or f"decision:{decision_id}", now=now)
    return hold


def ask_question(draft: CommandDraft) -> str:
    """A ``ui.ask``'s question, kept on its work record (#690); ``""`` for other commands."""
    if draft.type != UI_ASK:
        return ""
    return str(draft.args.get("question", ""))


@dataclass(frozen=True, slots=True)
class _Answered:
    """What retiring the answered request episodes adds to a decision's commit."""

    deltas: tuple[Delta, ...] = ()
    nodes: tuple[Node, ...] = ()
    note: str = ""


def noop(decision_id: str, rationale: str, *, basis: Sequence[BasisRef] = ()) -> ActivationDecision:
    """A NOOP decision (nothing committed) for a trigger that needs no work."""
    return ActivationDecision(
        decision_id=decision_id,
        kind=DecisionKind.NOOP,
        rationale=rationale,
        basis=tuple(basis) or (BasisRef("trigger", decision_id),),
    )
