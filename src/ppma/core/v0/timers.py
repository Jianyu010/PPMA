"""The v0 timer handlers: command expiry, plan steps and ends, ``until`` checks (plan §9.1).

Every handler rewrites the fired timer record (``completed`` or ``discarded``, rule 3) in the one
commit it makes, so the scheduler never re-arms it. A stale plan step issues nothing; an effect
step issues its pre-approved command with no model call; a review step and an ``until`` that
needs action leave a wake record for the Commander.
"""

import logging
from collections.abc import Callable
from datetime import datetime, timedelta

from ppma.core.commander.commander import Commander
from ppma.core.commander.plan_ops import load_plans, pending_timers
from ppma.core.commander.plan_timers import discard
from ppma.core.commander.plans import fire
from ppma.core.commander.work import WorkRecord
from ppma.core.commit import PPMA_TRIGGER_FAILED, Applied, command_id
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, BasisRef, Delta
from ppma.core.ingestor.ingestor import Ingestor
from ppma.core.ingestor.proposal import WakeNote
from ppma.core.triggers import TimerTrigger
from ppma.core.v0.commits import Commit, decision, label_delta
from ppma.core.v0.wake import Wake, WakeInput, noop

logger = logging.getLogger(__name__)

RECHECK = timedelta(hours=24)
"""How much later an entry is re-examined when its exit check failed (plan §9.1)."""


class Timers:
    """The timer-side handlers of the v0 facade."""

    def __init__(
        self,
        commit: Commit,
        ingestor: Ingestor,
        commander: Commander,
        wake: Wake,
        *,
        ids: Callable[[], str],
    ) -> None:
        self._commit = commit
        self._ingestor = ingestor
        self._commander = commander
        self._wake = wake
        self._ids = ids

    # ------------------------------------------------------------------ helpers
    async def _fired(self, trigger: TimerTrigger) -> tuple[str | None, dict[str, object] | None]:
        """The fired record's key and value, when the trigger names a committed timer."""
        key = trigger.payload.get("timer_key")
        if not isinstance(key, str):
            return None, None
        record = await self._commit.state.get(trigger.space, key)
        if record is None:
            return key, None
        version = trigger.payload.get("timer_version")
        if isinstance(version, int) and record.version != version:
            return key, None
        return key, dict(record.value)

    def _done(self, key: str | None, value: dict[str, object] | None, status: str) -> list[Delta]:
        if key is None or value is None:
            return []
        return [
            Delta(
                key=key,
                value=self._commit.timer_done(value, status=status, at=self._commit.clock()),
            )
        ]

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
        wake record, a skeleton node, a ``ppma.trigger_failed`` event), else a fresh one."""
        decision_id = decision_id or self._ids()
        if not deltas:
            return Handled(
                decision=noop(decision_id, rationale, basis=basis),
                applied=await self._applied_nothing(space),
            )

        async def build(version: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale=rationale,
                basis=basis,
                deltas=deltas,
                expected_version=version,
            )

        return await self._commit.apply(space, build, trigger=trigger)

    async def _applied_nothing(self, space: str) -> Applied:
        return Applied(version=await self._commit.state.version(space), commands=(), events=())

    # ------------------------------------------------------------------ command expiry
    async def command_expiry(self, trigger: TimerTrigger) -> Handled:
        """App silence: label ``no_outcome``, settle the work record, wake on the outcome."""
        space = trigger.space
        key, value = await self._fired(trigger)
        command_id_ = str(trigger.payload["command_id"])
        basis = (BasisRef("timer", trigger.timer_id),)
        if await self._commit.state.get(space, f"calibration/labels/{command_id_}") is not None:
            deltas = self._done(key, value, "discarded")
            return await self._commit_deltas(
                space,
                deltas,
                rationale="Outcome already recorded",
                trigger=f"timer:{trigger.timer_id}",
                basis=basis,
            )
        deltas = [
            label_delta(command_id_, status="no_outcome", path="none", outcome_id=""),
            *self._done(key, value, "completed"),
        ]
        work = (await self._commit.work(space)).get(command_id_)
        if work is not None:
            deltas.append(
                self._commit.work_delta(
                    work.model_copy(
                        update={"status": "settled", "answered_at": self._commit.clock()}
                    )
                )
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

    # ------------------------------------------------------------------ plans
    async def plan_step(self, trigger: TimerTrigger) -> Handled:
        """A due step: stale → discarded; effect → its command; review → a Commander wake."""
        space = trigger.space
        payload = trigger.payload
        plan_id = str(payload.get("plan_id", ""))
        step_id = str(payload.get("step_id", ""))
        at = datetime.fromisoformat(str(payload.get("at", trigger.fired_at.isoformat())))
        version = payload.get("plan_version")
        key, value = await self._fired(trigger)
        trigger_ref = f"timer:{trigger.timer_id}"
        basis = (BasisRef("timer", trigger.timer_id), BasisRef("plan", plan_id))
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
        draft = self._commander.effect_step(plan, step, at)
        issued = self._commit.issue((draft,))
        decision_id = self._ids()
        now = self._commit.clock()
        deltas = list(fired.deltas)
        if issued.commands:
            issued_id = command_id(decision_id, 0)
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
                    )
                )
            )
        rationale = f"plan {plan_id} step {step_id}: pre-approved effect"
        if issued.withheld:
            rationale = f"{rationale} — not issued: {'; '.join(issued.withheld)}"

        async def build(version_: int) -> ActivationDecision:
            return decision(
                decision_id,
                rationale=rationale,
                basis=(*basis, *(BasisRef("memory", entry) for entry in plan.about)),
                deltas=deltas,
                commands=issued.commands,
                expected_version=version_,
            )

        return await self._commit.apply(
            space, build, trigger=trigger_ref, confidences=issued.confidences
        )

    async def plan_end(self, trigger: TimerTrigger) -> Handled:
        """The plan's ``ends`` passed: ended, pending timers discarded."""
        space = trigger.space
        plan_id = str(trigger.payload.get("plan_id", ""))
        key, value = await self._fired(trigger)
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

    # ------------------------------------------------------------------ until
    async def until(self, trigger: TimerTrigger) -> Handled:
        """The exit check (spec §9): keep, act or let go; a failed check re-checks later."""
        space = trigger.space
        entry_id = str(trigger.payload.get("entry_id", ""))
        key, value = await self._fired(trigger)
        trigger_ref = f"timer:{trigger.timer_id}"
        basis = (BasisRef("timer", trigger.timer_id), BasisRef("memory", entry_id))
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
            await self._commit.committer.emit(
                space,
                PPMA_TRIGGER_FAILED,
                {"trigger": trigger_ref, "reason": verdict.skipped, "decision_id": decision_id},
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
