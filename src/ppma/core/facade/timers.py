"""The v0 timer handlers: command expiry, plan steps and ends, ``until`` checks (plan §9.1).

Every handler rewrites the fired timer record (``completed`` or ``discarded``, rule 3) in the one
commit it makes, so the scheduler never re-arms it. A trigger whose timer record was rewritten
since it was queued (a re-planned step, a re-armed check) is stale: it does nothing and says so.
A stale plan step issues nothing; an effect step issues its pre-approved command with no model
call; a review step and an ``until`` that needs action leave a wake record for the Commander.
"""

import logging
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta

from pydantic import ValidationError

from ppma.core import effects, proactivity
from ppma.core.commander.call import load_take_open
from ppma.core.commander.commander import Commander
from ppma.core.commander.holding import Rule15, fire_hold
from ppma.core.commander.plan_ops import load_plans, pending_timers
from ppma.core.commander.plan_timers import discard
from ppma.core.commander.plans import Plan, StepCommand, fire
from ppma.core.commander.tools import check_command, load_manifests
from ppma.core.commander.work import WorkRecord
from ppma.core.commit import command_id
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, BasisRef, Delta
from ppma.core.facade.commits import Commit, decision, label_delta
from ppma.core.facade.reads import IntakeReads
from ppma.core.facade.wake import Wake, WakeInput
from ppma.core.flow import check as flow_check
from ppma.core.flow import health as health_copy
from ppma.core.flow import state as flow_state
from ppma.core.flow.content import ContentIndex, work_parts
from ppma.core.flow.labels import Labeller, entry_sources, flow_of
from ppma.core.flow.load import load_labeller
from ppma.core.ingestor.ingestor import Ingestor
from ppma.core.ingestor.proposal import WakeNote
from ppma.core.ingestor.surfaces import Thresholds
from ppma.core.surface.entry import Entry
from ppma.core.surface.render import split
from ppma.core.triggers import TimerTrigger
from ppma.core.workers.keys import parse_worker, worker_record_key
from ppma.core.workers.lifecycle import archive, idle_timer_delta
from ppma.core.workers.model import WorkerStatus
from ppma.core.workers.stats import counted

logger = logging.getLogger(__name__)

RECHECK = timedelta(hours=24)
"""How much later an entry is re-examined when its exit check failed (plan §9.1)."""


@dataclass(frozen=True, slots=True)
class FiredTimer:
    """The committed timer record a trigger names, or why it must not run."""

    key: str | None
    value: dict[str, object] | None
    stale: bool
    """The record was rewritten (or removed) after the trigger was queued: a later commit
    re-armed or discarded this timer, so its effect belongs to that newer record."""


class _HeldAtCommit(Exception):
    """Rule 13 held a plan step inside its commit attempt; nothing was committed."""

    def __init__(
        self, reason: str, pending: tuple[Delta, ...], holds: tuple[BasisRef, ...]
    ) -> None:
        super().__init__(reason)
        self.reason = reason
        self.pending = pending
        self.holds = holds


class Timers:
    """The timer-side handlers of the facade."""

    def __init__(
        self,
        commit: Commit,
        ingestor: Ingestor,
        commander: Commander,
        wake: Wake,
        *,
        ids: Callable[[], str],
        reads: IntakeReads | None = None,
    ) -> None:
        self._commit = commit
        self._reads = reads if reads is not None else IntakeReads(commit, ingestor)
        self._ingestor = ingestor
        self._commander = commander
        self._wake = wake
        self._ids = ids

    # ------------------------------------------------------------------ helpers
    async def _fired(self, trigger: TimerTrigger) -> FiredTimer:
        """The fired record, when the trigger names a committed timer; ``stale`` when that record
        no longer is the one the scheduler read (its version moved) or is gone."""
        key = trigger.payload.get("timer_key")
        if not isinstance(key, str):
            return FiredTimer(None, None, stale=False)
        record = await self._commit.state.get(trigger.space, key)
        if record is None:
            return FiredTimer(key, None, stale=True)
        version = trigger.payload.get("timer_version")
        if isinstance(version, int) and record.version != version:
            return FiredTimer(key, None, stale=True)
        return FiredTimer(key, dict(record.value), stale=False)

    async def _stale(self, trigger: TimerTrigger, basis: tuple[BasisRef, ...]) -> Handled:
        """A superseded trigger: a NOOP on record, nothing executed."""
        return await self._commit_deltas(
            trigger.space,
            [],
            rationale=f"stale timer {trigger.timer_id}: its record was rewritten after it fired",
            trigger=f"timer:{trigger.timer_id}",
            basis=basis,
        )

    def _done(self, key: str | None, value: dict[str, object] | None, status: str) -> list[Delta]:
        if key is None or value is None:
            return []
        return [
            Delta(
                key=key,
                value=self._commit.timer_done(value, status=status, at=self._commit.clock()),
            )
        ]

    async def intake_reads_silent(self, space: str, read_ids: Sequence[str]) -> list[Delta]:
        """The hold deltas of intake reads among ``read_ids`` that went silent (ADR-0036)."""
        return await self._reads.silent(space, read_ids)

    def new_id(self) -> str:
        """A fresh decision id."""
        return self._ids()

    async def commit_deltas(
        self,
        space: str,
        deltas: list[Delta],
        *,
        rationale: str,
        trigger: str,
        basis: tuple[BasisRef, ...],
        decision_id: str | None = None,
    ) -> Handled:
        """Commit ``deltas`` as one decision (the restart catch-up's commit)."""
        return await self._commit_deltas(
            space,
            deltas,
            rationale=rationale,
            trigger=trigger,
            basis=basis,
            decision_id=decision_id,
        )

    async def _commit_deltas(
        self,
        space: str,
        deltas: list[Delta],
        *,
        rationale: str,
        trigger: str,
        basis: tuple[BasisRef, ...],
        decision_id: str | None = None,
    ) -> Handled:
        """Commit ``deltas`` as one decision; ``decision_id`` when the deltas already name it (a
        wake record, a skeleton node, a ``ppma.trigger_failed`` event), else a fresh one. No
        deltas commit a NOOP decision, so ``explain`` can read it (invariant 9)."""
        decision_id = decision_id or self._ids()

        async def build(version: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale=rationale,
                basis=basis,
                deltas=deltas,
                expected_version=version,
            )

        return await self._commit.apply(space, build, trigger=trigger)

    # ------------------------------------------------------------------ command expiry
    async def command_expiry(self, trigger: TimerTrigger) -> Handled:
        """App silence: label ``no_outcome``, the work record ``silent``, wake on the outcome."""
        space = trigger.space
        timer = await self._fired(trigger)
        basis = (BasisRef("timer", trigger.timer_id),)
        if timer.stale:
            return await self._stale(trigger, basis)
        key, value = timer.key, timer.value
        command_id_ = str(trigger.payload["command_id"])
        deltas = await self.silence(space, key, value, command_id_)
        if deltas is None:
            return await self._commit_deltas(
                space,
                self._done(key, value, "discarded"),
                rationale="Outcome already recorded",
                trigger=f"timer:{trigger.timer_id}",
                basis=basis,
            )
        held = await self._reads.silent(space, (command_id_,))
        if held:
            # An intake read (ADR-0036): the held event resumes; the Commander is not woken.
            return await self._commit_deltas(
                space,
                [*deltas, *held],
                rationale="App silence: no answer to an intake read by its deadline",
                trigger=f"timer:{trigger.timer_id}",
                basis=basis,
            )
        decision_id = self._ids()
        deltas.append(_wake_delta(decision_id, ("outcome",), (command_id_,), self._commit.clock()))
        return await self._commit_deltas(
            space,
            deltas,
            rationale="App silence: no outcome by the command's deadline",
            trigger=f"timer:{trigger.timer_id}",
            basis=basis,
            decision_id=decision_id,
        )

    async def silence(
        self, space: str, key: str | None, value: dict[str, object] | None, command_id_: str
    ) -> list[Delta] | None:
        """The deltas that record a command's silence (label ``no_outcome``, timer completed, work
        ``silent``: shown to the wake it causes, #377), or ``None`` when its outcome is already
        recorded."""
        if await self._commit.state.get(space, f"calibration/labels/{command_id_}") is not None:
            return None
        deltas = [
            label_delta(command_id_, status="no_outcome", path="none", outcome_id=""),
            *self._done(key, value, "completed"),
        ]
        work = (await self._commit.work(space)).get(command_id_)
        if work is not None:
            deltas.append(
                self._commit.work_delta(
                    # Nothing answered: ``answered_at`` stays empty (``settled_at`` comes later).
                    work.model_copy(update={"status": "silent"})
                )
            )
        return deltas

    # ------------------------------------------------------------------ plans
    async def plan_step(self, trigger: TimerTrigger) -> Handled:
        """A due step: stale → discarded; effect → its command; review → a Commander wake."""
        space = trigger.space
        payload = trigger.payload
        plan_id = str(payload.get("plan_id", ""))
        step_id = str(payload.get("step_id", ""))
        at = datetime.fromisoformat(str(payload.get("at", trigger.fired_at.isoformat())))
        version = payload.get("plan_version")
        timer = await self._fired(trigger)
        trigger_ref = f"timer:{trigger.timer_id}"
        basis = (BasisRef("timer", trigger.timer_id), BasisRef("plan", plan_id))
        if timer.stale:
            return await self._stale(trigger, basis)
        key, value = timer.key, timer.value
        plan = (await load_plans(self._commit.state, space)).get(plan_id)
        step = plan.step(step_id) if plan is not None else None
        if plan is None or step is None:
            return await self._commit_deltas(
                space,
                self._done(key, value, "discarded"),
                rationale=f"stale plan step: no plan {plan_id} with step {step_id}",
                trigger=trigger_ref,
                basis=basis,
            )
        fired = fire(
            plan,
            step,
            at,
            now=self._commit.clock(),
            version=version if isinstance(version, int) else None,
        )
        if fired.stale is not None or (fired.command is None and fired.question is None):
            return await self._commit_deltas(
                space,
                list(fired.deltas),
                rationale=f"stale plan step: {fired.stale or 'nothing to do'}",
                trigger=trigger_ref,
                basis=basis,
            )
        if fired.question is not None:
            handled = await self._wake.run(
                space,
                trigger=trigger_ref,
                extra=WakeInput(
                    kinds=("plan_step",), refs=(plan_id,), text=fired.question, deltas=fired.deltas
                ),
            )
            assert handled is not None
            return handled
        # The tool and the flow were checked when the plan was installed; the manifest, the
        # entries or the owner's clearances may have changed since (rule 13, ADR-0033).
        command = step.command
        manifests = await load_manifests(self._commit.state)
        problem = (
            "an effect step needs `command`"
            if command is None
            else check_command(command.target, command.type, command.args, manifests, space=space)
        )
        pending: tuple[Delta, ...] = ()
        holds: tuple[BasisRef, ...] = ()
        # The owner's dial (#820): a level that does not decide on plan steps (Off) holds the
        # effect too; the plan stays, and its next step is checked again when it is due.
        level = await proactivity.load(self._commit.state, space)
        if problem is None and not proactivity.allowed(level, ("plan_step",)):
            problem = f"proactivity is {level.name}"
            holds = (BasisRef("owner", f"proactivity:{level.name}"),)
        flow_refs: tuple[BasisRef, ...] = ()
        if problem is None and command is not None:
            problem, pending, holds, reduced, flow_refs = await self._flow_hold(
                space, plan, command, copied_args=step.copied_args
            )
            if reduced is not None:
                # A ``limited`` clearance (ADR-0033 decision 9): the step goes out with its
                # values removed, and the refs name what it lost.
                command = reduced
                step = step.model_copy(update={"command": reduced})
                holds = ()
        if problem is None and command is not None:
            problem, holds = await self._holder_hold(space, plan, command)
        if problem is None and command is not None:
            problem = await self._health_step(space, plan, command)

        async def not_issued(
            problem: str, pending: tuple[Delta, ...], holds: tuple[BasisRef, ...]
        ) -> Handled:
            return await self._commit_deltas(
                space,
                [*fired.deltas, *pending],
                rationale=f"plan {plan_id} step {step_id} not issued: {problem}",
                trigger=trigger_ref,
                basis=(*basis, BasisRef("unmet", f"plan.{plan_id}.{step_id}", problem), *holds),
            )

        if problem is not None or command is None:
            return await not_issued(problem or "an effect step needs `command`", pending, holds)
        draft = self._commander.effect_step(plan, step, at)
        issued = self._commit.issue((draft,))
        decision_id = self._ids()
        now = self._commit.clock()
        deltas = list(fired.deltas)
        if issued.commands:
            issued_id = command_id(decision_id, 0)
            if issued.commands[0].expires_at is not None:
                deltas.append(self._commit.expiry_timer(issued_id, issued.commands[0].expires_at))
            deltas.append(
                self._commit.work_delta(
                    WorkRecord(
                        kind="command",
                        id=issued_id,
                        about=plan.about,
                        target=draft.target,
                        type=draft.type,
                        title=f"{draft.type} to {draft.target} (plan {plan_id}/{step_id})",
                        issued_at=now,
                        decision_id=decision_id,
                        expires_at=issued.commands[0].expires_at,
                        proposed_by=plan.proposed_by,
                    )
                )
            )
            if plan.proposed_by:
                # A plan installed on a report is the mission's effect too (#774, #1809).
                deltas.append(
                    effects.record(
                        effects.issued(
                            issued_id,
                            issued.commands[0],
                            proposed_by=plan.proposed_by,
                            now=now,
                        )
                    )
                )
        rationale = f"plan {plan_id} step {step_id}: pre-approved effect"
        if issued.withheld:
            rationale = f"{rationale} — not issued: {'; '.join(issued.withheld)}"

        async def build(version_: int) -> ActivationDecision:
            if issued.commands:
                # Rule 13 again inside every attempt: a clearance, a label, a manifest or an
                # entry may have changed since the check above, or since a stale attempt.
                held, again, holds, narrowed, _ = await self._flow_hold(
                    space, plan, command, copied_args=step.copied_args
                )
                if held is not None:
                    raise _HeldAtCommit(held, again, holds)
                if narrowed is not None:
                    # The pair became ``limited`` after the check above: the command about to be
                    # committed still carries its values, and it cannot be rewritten here. Its
                    # basis names the held labels, not a reduction: nothing went out reduced.
                    raise _HeldAtCommit(
                        f"{flow_check.RULE}: the owner now allows times and generic titles only, "
                        "and this command was already approved with its values",
                        again,
                        holds,
                    )
                # Rule 15 again too: someone may have taken the work in the app meanwhile.
                taken, refs = await self._holder_hold(space, plan, command)
                if taken is not None:
                    raise _HeldAtCommit(taken, (), refs)
                # Rule 21 again too: its answer turns on the owner's labels and the manifests.
                broken = await self._health_step(space, plan, command)
                if broken is not None:
                    raise _HeldAtCommit(broken, (), ())
            return decision(
                decision_id,
                rationale=rationale,
                basis=(
                    *basis,
                    *(BasisRef("memory", entry) for entry in plan.about),
                    *flow_refs,
                ),
                deltas=deltas,
                commands=issued.commands,
                expected_version=version_,
            )

        try:
            return await self._commit.apply(
                space, build, trigger=trigger_ref, confidences=issued.confidences
            )
        except _HeldAtCommit as held:
            return await not_issued(held.reason, held.pending, held.holds)

    async def _holder_hold(
        self, space: str, plan: Plan, command: StepCommand
    ) -> tuple[str | None, tuple[BasisRef, ...]]:
        """Rule 15 for a firing effect step, read fresh (ADR-0039): the reason it is held and
        its ``holder_hold`` refs; ``None`` when PPMA holds the work it binds, or binds none."""
        rule = Rule15(
            space=space,
            entries=await self._commit.entries(space),
            manifests=await load_manifests(self._commit.state),
            take_open=await load_take_open(self._commit.state, space),
            now=self._commit.clock(),
        )
        reason = fire_hold(rule, plan.about, command.target, command.type, command.args)
        return reason, tuple(rule.refs)

    async def _flow_hold(
        self,
        space: str,
        plan: Plan,
        command: StepCommand,
        *,
        copied_args: tuple[str, ...] = (),
    ) -> tuple[
        str | None,
        tuple[Delta, ...],
        tuple[BasisRef, ...],
        StepCommand | None,
        tuple[BasisRef, ...],
    ]:
        """Rule 13 for a firing effect step, read fresh: the reason it is held (``None`` when it
        may go), its pending records, its ``flow_hold`` refs, the reduced command a ``limited``
        clearance issues (ADR-0033 decision 9; ``None`` otherwise) and its ``flow_reduced`` refs.
        The flow is the plan's entries as they are now, plus what the decision that installed it
        carried (``Plan.flow_sources``). A ``ui.*`` step to the inbox is never held
        (``to_owner``).

        ``copied_args`` are the arguments the plan recorded as copying surface content when it
        was installed: the source entry may have left the surface since, so they are never
        re-derived and always dropped under ``limited`` — a kept title or time carries a value
        like any other (#446)."""
        if flow_check.to_owner(command.target, command.type, space):
            return None, (), (), None, ()
        manifests = await load_manifests(self._commit.state)
        entries = await self._commit.entries(space)
        policy = await flow_state.load(self._commit.state, space)
        external, _ = split(
            entries.values(),
            Thresholds(await self._commit.registry.thresholds(), self._commit.threshold),
            {},
        )
        labeller = Labeller(manifests, policy.owner_labels())
        flow = flow_of(
            labeller,
            entries,
            bound=plan.about,
            surface=[entry.entry_id for entry in external],
            also=plan.flow_sources,
        )
        found = flow_check.holds(command.target, flow, policy)
        if not found:
            return None, (), (), None, ()
        reduced = flow_check.reduce(
            found,
            command.target,
            command.type,
            command.args,
            manifests,
            drop=self._copied_drop(entries, external, labeller, policy, command, copied_args),
        )
        holds = flow_check.hold_refs(found)
        if reduced is not None:
            # An already-reduced command reduces to itself (nothing removed), so the re-check
            # inside the commit passes once the step has been rewritten here.
            return (
                None,
                (),
                holds,
                (
                    command.model_copy(update={"args": reduced.args})
                    if reduced.args != command.args
                    else None
                ),
                flow_check.reduced_refs(found, reduced.removed),
            )
        pending = flow_check.pending(found, command.type)
        at = self._commit.clock()
        return (
            flow_check.reason(found),
            flow_state.pending_deltas(pending, policy, at=at),
            holds,
            None,
            (),
        )

    def _copied_drop(
        self,
        entries: Mapping[str, Entry],
        external: Sequence[Entry],
        labeller: Labeller,
        policy: flow_state.FlowState,
        command: StepCommand,
        recorded: tuple[str, ...],
    ) -> tuple[str, ...]:
        """The arguments a firing step must not send although its schema would keep them: the ones
        the plan recorded as copied when it was installed, plus the ones that copy a visible
        entry's content now, judged by the owner's current clearances (#446)."""
        index = ContentIndex.build(external)
        known = work_parts(entries.values(), command.target)
        drop = list(recorded)
        for name in index.copied_args(command.args, known=known):
            if name in drop:
                continue
            copied = index.copied_from({name: command.args[name]}, known=known)
            pairs = labeller.pairs(entry_sources(entries, copied))
            if flow_check.holds(command.target, pairs, policy):
                drop.append(name)
        return tuple(drop)

    async def _health_step(self, space: str, plan: Plan, command: StepCommand) -> str | None:
        """Rule 21 for a firing effect step (#1113): the model wrote its text when it installed
        the plan, so the Core checks it as it checks a decision's.

        What is health copy is read as ``assemble._health_note`` reads it: the entries the plan
        binds (``about``) and the install-time flow the decision that wrote it carried
        (``flow_sources``, the same sources ``_flow_hold`` gives rule 13 — a plan installed on an
        unbound health wake is health copy too, and so is one whose text copies a health entry,
        which rule 13 counts as binding). Only a source that *declares* ``health`` makes it health
        copy.
        """
        if command.type not in health_copy.TEXT_FIELDS:
            return None
        entries = await self._commit.entries(space)
        labeller = await load_labeller(self._commit.state, space)
        if not (
            health_copy.entries_declare_health(labeller, entries, plan.about)
            or health_copy.declares_health(labeller, plan.flow_sources)
        ):
            return None
        text = " ".join(health_copy.outgoing_text(command.type, command.args))
        problem = health_copy.problem(text)
        return None if problem is None else f"{health_copy.WITHHELD} {problem}"

    async def plan_end(self, trigger: TimerTrigger) -> Handled:
        """The plan's ``ends`` passed: ended, pending timers discarded."""
        space = trigger.space
        plan_id = str(trigger.payload.get("plan_id", ""))
        timer = await self._fired(trigger)
        if timer.stale:
            return await self._stale(
                trigger, (BasisRef("timer", trigger.timer_id), BasisRef("plan", plan_id))
            )
        key, value = timer.key, timer.value
        now = self._commit.clock()
        deltas = self._done(key, value, "completed")
        plan = (await load_plans(self._commit.state, space)).get(plan_id)
        if plan is not None and plan.active:
            ended = plan.model_copy(update={"status": "ended", "updated_at": now})
            deltas.append(ended.delta())
            deltas.extend(
                discard(await pending_timers(self._commit.state, space), plan_id=plan_id, now=now)
            )
        return await self._commit_deltas(
            space,
            deltas,
            rationale=f"plan {plan_id} ended",
            trigger=f"timer:{trigger.timer_id}",
            basis=(BasisRef("timer", trigger.timer_id), BasisRef("plan", plan_id)),
        )

    # ------------------------------------------------------------------ worker idle
    async def worker_idle(self, trigger: TimerTrigger) -> Handled:
        """The idle timeout: archive a Worker with no input for it (ADR-0041 point 8, #917).

        A running or pending Worker is never archived; its timer is re-armed for one idle
        interval later, and an idle one not yet due re-arms at its due moment. The fired record
        is rewritten in the same commit either way, so the scheduler never re-arms the fire."""
        space = trigger.space
        timer = await self._fired(trigger)
        basis = (BasisRef("timer", trigger.timer_id),)
        if timer.stale:
            return await self._stale(trigger, basis)
        key, value = timer.key, timer.value
        worker_key = str(trigger.payload.get("key", ""))
        settings = self._commit.committer.worker_settings
        decision_id = self._ids()
        state = self._commit.state

        async def build(version: int) -> ActivationDecision:
            # Read inside the build, as every other Worker writer does: a retry after a
            # concurrent review or retirement sees what that commit left (#973 F10).
            now = self._commit.clock()
            record = await state.get(space, worker_record_key(worker_key))
            try:
                worker = parse_worker(record.value) if record is not None else None
            except ValidationError:
                # A record that does not parse is no live Worker this timer can archive (#973 F5).
                worker = None
            if worker is None:
                return decision(
                    decision_id,
                    rationale=f"stale idle timer: Worker {worker_key} is no longer live",
                    basis=basis,
                    deltas=self._done(key, value, "discarded"),
                    expected_version=version,
                )
            idle_for = worker.last_input_at + settings.idle_after
            on = (*basis, BasisRef("worker", worker_key))
            if worker.status is WorkerStatus.IDLE and idle_for <= now:
                entries = await self._commit.entries(space)
                deltas = await archive(
                    state, space, worker, at=now, entries=entries, timer_fired=True
                )
                deltas.extend(self._done(key, value, "completed"))
                stats = await counted(state, space, archived=Counter({now.date().isoformat(): 1}))
                if stats is not None:
                    deltas.append(stats)
                return decision(
                    decision_id,
                    rationale=(
                        f"Worker {worker_key} saw no input for {settings.idle_after}; archived"
                    ),
                    basis=on,
                    deltas=deltas,
                    expected_version=version,
                )
            due = idle_for if worker.status is WorkerStatus.IDLE else now + settings.idle_after
            return decision(
                decision_id,
                rationale=f"Worker {worker_key} is {worker.status.value}; its idle timer re-armed",
                basis=on,
                deltas=[idle_timer_delta(worker_key, due)],
                expected_version=version,
            )

        return await self._commit.apply(space, build, trigger=f"timer:{trigger.timer_id}")

    # ------------------------------------------------------------------ until
    async def until(self, trigger: TimerTrigger) -> Handled:
        """The exit check (spec §9): keep, act or let go; a failed check re-checks later."""
        space = trigger.space
        entry_id = str(trigger.payload.get("entry_id", ""))
        timer = await self._fired(trigger)
        trigger_ref = f"timer:{trigger.timer_id}"
        basis = (BasisRef("timer", trigger.timer_id), BasisRef("memory", entry_id))
        if timer.stale:
            return await self._stale(trigger, basis)
        key, value = timer.key, timer.value
        entry = (await self._commit.entries(space)).get(entry_id)
        due = datetime.fromisoformat(str(value.get("due_at"))) if value else None
        if (
            entry is None
            or not entry.active
            or (entry.until is not None and due is not None and entry.until > due)
        ):
            return await self._commit_deltas(
                space,
                self._done(key, value, "discarded"),
                rationale=f"stale until check for {entry_id}",
                trigger=trigger_ref,
                basis=basis,
            )
        verdict = await self._commander.exit_check(space, entry_id)
        decision_id = self._ids()
        now = self._commit.clock()
        if verdict.verdict == "let_go":
            proposal = await self._ingestor.let_go(
                space, entry_id, verdict.reason, decision_id=decision_id
            )
            note = f"let go: {verdict.reason}"
        else:
            until = verdict.until or (now + RECHECK)
            if verdict.verdict == "act":
                until = max(until, now + RECHECK)
            proposal = await self._ingestor.keep(
                space, entry_id, until, verdict.reason, decision_id=decision_id
            )
            note = f"{verdict.verdict}: {verdict.reason}"
        if proposal.skipped is not None:
            return await self._commit_deltas(
                space,
                self._done(key, value, "completed"),
                rationale=f"could not run the exit check for {entry_id} because {proposal.skipped}",
                trigger=trigger_ref,
                basis=(*basis, *verdict.basis),
            )
        deltas = list(proposal.deltas)
        if verdict.verdict == "act":
            deltas.append(_wake_delta(decision_id, ("until",), (entry_id,), now))
        if not any(delta.key == key for delta in deltas) and key is not None:
            deltas.extend(self._done(key, value, "completed"))
        handled = await self._commit_deltas(
            space,
            deltas,
            rationale=f"{note}; {proposal.rationale}",
            trigger=trigger_ref,
            basis=(*basis, *verdict.basis, *proposal.basis),
            decision_id=decision_id,
        )
        if verdict.skipped is not None:
            await self._commit.committer.failure_event(
                space, trigger=trigger_ref, reason=verdict.skipped, decision_id=decision_id
            )
        return handled


def _wake_delta(
    decision_id: str, kinds: tuple[str, ...], refs: tuple[str, ...], at: datetime
) -> Delta:
    note = WakeNote(kinds=kinds, refs=refs, at=at)
    return Delta(key=f"surface/wake/{decision_id}", value=note.model_dump(mode="json"))


def wake_delta(
    decision_id: str, kinds: tuple[str, ...], refs: tuple[str, ...], at: datetime
) -> Delta:
    """A wake record the facade writes itself (an outcome, a batch end, an ``until`` to act on)."""
    return _wake_delta(decision_id, kinds, refs, at)
