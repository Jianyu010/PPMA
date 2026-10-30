"""Deadline planning in the facade (#1946): one notice, one bounded read, one proposal.

A ``gmail.assignment_notice`` that names a settled deadline asks for one bounded availability
read of the selected calendar. The read's answer is planned into one study block and issued as
an ordinary ``gcal.add_block`` (or ``gcal.move_block`` for a block PPMA already created), which
goes through the calendar's own confirmation before anything is written. No model is asked, and
nothing here touches an event PPMA did not create.

The plan of one assignment lives at ``planner/deadline/<assignment>``: it says whether PPMA is
waiting on a date, waiting on availability, or has a proposal out, so a replayed notice and a
restart both converge on the same plan instead of a second block. One proposal is outstanding at
a time; a notice that arrives while one is open is kept on the plan as its pending report and
planned once that proposal is answered.
"""

import json
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import quote

from ppma.core.commander.tools import load_manifests
from ppma.core.commit import command_id
from ppma.core.core import Handled
from ppma.core.decisions import BasisRef, CommandDraft, Delta
from ppma.core.facade.commits import Commit, decision
from ppma.core.ingestor.ingestor import Ingestor, event_summary
from ppma.core.planner import deadline as planner
from ppma_contracts.envelope import Message
from ppma_contracts.standard import RESOURCES_READ, CommandOutcomePayload, OutcomeStatus

CALENDAR = "gcal"
"""The app whose calendar a deadline is planned into; a plan without it creates nothing."""

CREATE = "gcal.add_block"
MOVE = "gcal.move_block"

READ_DEADLINE = timedelta(minutes=2)
"""How long the availability read may take before it is expired like any other command."""

RETRY = timedelta(hours=1)
"""How long a plan whose read or write never settled waits before the same notice may retry.

A read that failed or was unreadable says nothing about the calendar, so the next report of the
same deadline is worth one more read. A write that failed or expired says nothing about the
owner's answer either, so it is worth one more proposal. A read that answered and found no free
window says something, and is not repeated on the strength of the same notice.
"""

_EXPIRY_PREFIX = "scheduler/timers/expiry:"

_STALE = ("reason", "retry_after", "detail", "conflicts_avoided", "proposal", "pending")
"""Fields of an earlier step that a new step never carries along: they described that step."""


def state_key(assignment: str) -> str:
    """The state key of one assignment's plan."""
    return f"{planner.STATE_PREFIX}{assignment}"


Answered = Callable[[str, Message, str], Awaitable[list[Delta]]]
"""The façade's own answered-command bookkeeping: the label, the work record, the receipt."""


@dataclass(frozen=True, slots=True)
class _Step:
    """What one planning step of a settled deadline reaches: its plan, its read and its reason."""

    value: dict[str, Any]
    summary: str
    commands: tuple[CommandDraft, ...] = ()
    confidences: tuple[float, ...] = ()
    timers: tuple[Delta, ...] = ()


class DeadlinePlans:
    """The notices, availability reads and proposals of #1946 (holds no state of its own)."""

    def __init__(
        self, commit: Commit, ingestor: Ingestor, answered: Answered | None = None
    ) -> None:
        self._commit = commit
        self._ingestor = ingestor
        self._answered = answered

    # ------------------------------------------------------------------ the notice
    async def start(self, space: str, message: Message, *, decision_id: str) -> Handled | None:
        """Plan one ``gmail.assignment_notice``; ``None`` when the event is not one."""
        if message.type != planner.NOTICE:
            return None
        payload = dict(message.payload)
        planned = planner.plan_of(payload)
        if planned is None:
            return None
        now = self._commit.clock()
        previous = await self._commit.state.get(space, state_key(planned.key))
        current = dict(previous.value) if previous is not None and previous.value else None
        if current is not None and await self._open_proposal(space, current):
            return await self._defer(space, message, decision_id, planned, current, now)
        if isinstance(planned, planner.Waiting):
            detail = f"waiting on the date ({planned.reason})"
            if (
                current is not None
                and current.get("state") == "waiting"
                and current.get("reason") == planned.reason
            ):
                return await self._noop(space, message, decision_id, f"{planned.task}: {detail}")
            value = self._value(
                planned,
                current,
                state="waiting",
                reason=planned.reason,
                detail=detail,
                notice_id=message.id,
            )
            return await self._record(
                space, message, decision_id, value, summary=f"{planned.task}: {detail}"
            )
        due = planned.due.isoformat()
        if current is not None and current.get("due") == due and current.get("state") != "waiting":
            if current.get("state") == "reading":
                # The availability read this deadline waits on is already out: a restatement
                # is not a second read (#1946, one read per plan step).
                return await self._noop(
                    space,
                    message,
                    decision_id,
                    f"{planned.task}: availability is already being read",
                )
            if not _retryable(current, now):
                # The same deadline reported again (a replay, or a restatement): one plan,
                # one block.
                return await self._noop(
                    space, message, decision_id, f"{planned.task}: planned already"
                )
        step = await self._settled(planned, current, message, decision_id, now)
        return await self._record_step(
            space,
            message,
            decision_id,
            planned.key,
            step,
            rationale=f"read one bounded availability window for {planned.task}",
        )

    async def _defer(
        self,
        space: str,
        message: Message,
        decision_id: str,
        planned: planner.Waiting | planner.Deadline,
        current: dict[str, Any],
        now: datetime,
    ) -> Handled:
        """Keep a notice that arrives while the plan's proposal awaits an answer (#1946 F1, F7).

        One proposal at a time: a second one could be confirmed too, and the plan would point at
        one block while the other sat in the calendar unowned. For the same reason this notice is
        not thrown away — what it reports is kept as the plan's pending report, and planned as
        soon as the open proposal is answered, rather than waiting for yet another mail.
        """
        held = current.get("pending")
        if (
            _unresolved(held)
            and isinstance(planned, planner.Deadline)
            and planned.previous_due is None
            and planned.due.isoformat() == current.get("due")
        ):
            # The newest mail settles the date again (#1946 F14). The open proposal already
            # plans exactly this deadline, so the stalled report is dropped rather than kept:
            # applying it once the answer lands would leave the plan waiting on a date it has.
            return await self._record(
                space,
                message,
                decision_id,
                _drop(current, ("pending",)),
                summary=f"{planned.task}: the date is settled again for the open proposal",
            )
        pending = _report_of(planned, message.id)
        # A report that only restates a deadline the plan already holds — the one it planned, or
        # the change it deferred — says nothing new, and must not displace a deferred change
        # (#1946 F10). A moved-back deadline names its own previous due, so it is a real report.
        known = (current.get("due"), _pending_due(held))
        restated = (
            current.get("state") != "waiting"
            and isinstance(planned, planner.Deadline)
            and planned.previous_due is None
            and planned.due.isoformat() in known
        )
        if _same_report(pending, held) or restated:
            # Nothing the open proposal does not already plan.
            return await self._noop(
                space,
                message,
                decision_id,
                f"{planned.task}: waiting on the answer to the open proposal",
            )
        value = {**current, "pending": pending, "updated_at": now.isoformat()}
        return await self._record(
            space,
            message,
            decision_id,
            value,
            summary=f"{planned.task}: the report waits for the open proposal",
        )

    async def _settled(
        self,
        planned: planner.Deadline,
        current: dict[str, Any] | None,
        message: Message,
        decision_id: str,
        now: datetime,
        *,
        notice_id: str | None = None,
    ) -> _Step:
        """One step for a settled deadline: a bounded availability read, or the reason for none.

        Nothing is committed here: the caller decides whether the step answers the notice itself
        or follows the block a proposal just made (#1946 F7). ``notice_id`` is the notice this
        deadline came from — its own, or the one deferred past an open proposal (#1946 F12).
        """
        notice = notice_id or message.id
        manifests = await load_manifests(self._commit.state)
        if CALENDAR not in manifests:
            return _Step(
                value=self._value(
                    planned,
                    current,
                    state="no_proposal",
                    detail="no calendar is connected",
                    retry_after=(now + RETRY).isoformat(),
                    notice_id=notice,
                ),
                summary=f"{planned.task}: deadline noted, no calendar to propose into",
            )
        span = planner.window(planned, now)
        if span is None:
            return _Step(
                value=self._value(
                    planned,
                    current,
                    state="no_proposal",
                    detail="the deadline is too close or already past to plan a block",
                    notice_id=notice,
                ),
                summary=f"{planned.task}: deadline too close",
            )
        start, end = span
        uri = (
            f"{CALENDAR}://freebusy/{quote(start.isoformat(), safe='')}"
            f"/{quote(end.isoformat(), safe='')}"
        )
        issued = self._commit.issue(
            [
                CommandDraft(
                    target=CALENDAR,
                    type=RESOURCES_READ,
                    args={"uri": uri},
                    confidence=1.0,
                    calibrated=True,
                    rationale=f"read availability before the deadline of {planned.task}",
                    expires_at=now + READ_DEADLINE,
                )
            ]
        )
        if not issued.commands:
            # The read itself is past its deadline: plan nothing and say so, rather than let the
            # notice fall through to a path that would ask a model about a settled deadline.
            return _Step(
                value=self._value(
                    planned,
                    current,
                    state="no_proposal",
                    detail=f"the availability read was withheld ({'; '.join(issued.withheld)})",
                    notice_id=notice,
                ),
                summary=f"{planned.task}: nothing to read",
            )
        read = issued.commands[0]
        read_id = command_id(decision_id, 0)
        value = self._value(
            planned,
            current,
            state="reading",
            read_id=read_id,
            uri=uri,
            window={"start": start.isoformat(), "end": end.isoformat()},
            detail="reading availability before the deadline",
            notice_id=notice,
        )
        timers = (
            (self._commit.expiry_timer(read_id, read.expires_at),)
            if read.expires_at is not None
            else ()
        )
        return _Step(
            value=value,
            summary=f"{planned.task}: availability is being read",
            commands=issued.commands,
            confidences=issued.confidences,
            timers=timers,
        )

    # ------------------------------------------------------------------ the answer
    async def answer(self, space: str, message: Message, *, decision_id: str) -> Handled | None:
        """Plan the answer to a plan's own command; ``None`` for any other outcome."""
        command = message.causation_id or ""
        found = await self._by(space, "read_id", command)
        if found is None:
            return await self._after_proposal(space, message, decision_id, command)
        value = found
        payload = CommandOutcomePayload.model_validate(message.payload)
        now = self._commit.clock()
        value = _closed(value, "read_id")
        extra = await self._bookkeeping(space, message, command)
        if payload.status != OutcomeStatus.EXECUTED:
            reason = f"availability could not be read ({payload.status.value})"
            return await self._settle(
                space,
                message,
                decision_id,
                value,
                command,
                state="no_proposal",
                reason=reason,
                retry_at=now + RETRY,
                extra=extra,
            )
        fact = _fact(payload)
        deadline = _deadline(value)
        if deadline is None:
            # A later report said the date is unresolved while this read was out (#1946 F3):
            # the answer is kept on record, and there is no deadline to plan against.
            return await self._settle(
                space,
                message,
                decision_id,
                value,
                command,
                state="no_proposal",
                reason="the deadline is no longer settled",
                extra=extra,
            )
        if fact is None:
            return await self._settle(
                space,
                message,
                decision_id,
                value,
                command,
                state="no_proposal",
                reason="availability was not readable",
                retry_at=now + RETRY,
                extra=extra,
            )
        block = dict(value.get("block") or {})
        if block.get("unconfirmed"):
            # The calendar wrote a block for this assignment but reported no event id, so this
            # plan cannot move it and must not write a second one beside it (#1946 F13).
            return await self._settle(
                space,
                message,
                decision_id,
                value,
                command,
                state="no_proposal",
                reason="the block the calendar wrote was never identified, so it cannot be moved",
                extra=extra,
            )
        free = fact.get("free")
        slot = planner.choose(free, not_before=now + planner.LEAD, deadline=deadline.due)
        if slot is None:
            return await self._settle(
                space,
                message,
                decision_id,
                value,
                command,
                state="no_proposal",
                reason="no free window before the deadline",
                extra=extra,
            )
        busy = fact.get("busy")
        conflicts = len(busy) if isinstance(busy, list) else 0
        detail = planner.rationale(deadline, slot, conflicts)
        moving = bool(block.get("upstream_id"))
        if moving:
            # A move keeps the event's title as the calendar has it (#1001, #1946 F6), so the
            # stored block names what the event names rather than a title no write will apply.
            title = str(block.get("title") or planner.title(deadline))
            draft = CommandDraft(
                target=CALENDAR,
                type=MOVE,
                args={
                    "upstream_id": str(block["upstream_id"]),
                    "start": slot.start.isoformat(),
                    "end": slot.end.isoformat(),
                },
                confidence=planner.PROPOSAL_CONFIDENCE,
                calibrated=True,
                rationale=detail,
            )
        else:
            title = planner.title(deadline)
            draft = CommandDraft(
                target=CALENDAR,
                type=CREATE,
                args={"title": title, "start": slot.start.isoformat(), "end": slot.end.isoformat()},
                confidence=planner.PROPOSAL_CONFIDENCE,
                calibrated=True,
                rationale=detail,
            )
        issued = self._commit.issue([draft])
        if not issued.commands:
            return await self._settle(
                space,
                message,
                decision_id,
                value,
                command,
                state="no_proposal",
                reason="the proposal was already past its deadline",
                extra=extra,
            )
        proposal = issued.commands[0]
        proposal_id = command_id(decision_id, 0)
        planned = {
            **{k: v for k, v in value.items() if k not in _STALE},
            "state": "proposed",
            "proposal_id": proposal_id,
            # The block the calendar already holds is untouched until a write lands; the slot
            # this step proposes is stored beside it (#1946 F9).
            **({"block": block} if block else {}),
            "proposal": {
                "start": slot.start.isoformat(),
                "end": slot.end.isoformat(),
                "title": title,
            },
            "detail": detail,
            "conflicts_avoided": conflicts,
            "updated_at": now.isoformat(),
        }
        deltas: list[Delta] = [
            Delta(key=state_key(deadline.key), value=planned),
            *extra,
            *await self._discard_expiry(space, command, now),
        ]
        if proposal.expires_at is not None:
            deltas.append(self._commit.expiry_timer(proposal_id, proposal.expires_at))
        return await self._commit_decision(
            space,
            message,
            decision_id,
            deltas=deltas,
            commands=issued.commands,
            confidences=issued.confidences,
            rationale=f"propose one study block for {deadline.task}",
            basis=BasisRef("event", str(value.get("notice_id") or message.id)),
        )

    async def _after_proposal(
        self, space: str, message: Message, decision_id: str, proposal_id: str
    ) -> Handled | None:
        """The plan whose proposal ``proposal_id`` is: keep the block it wrote, or settle it.

        The written event's id is kept on the plan, so a later deadline change moves that block
        instead of creating a second one; the id is the connector's own, never guessed here.
        """
        found = await self._by(space, "proposal_id", proposal_id)
        if found is None:
            return None
        value = found
        payload = CommandOutcomePayload.model_validate(message.payload)
        now = self._commit.clock()
        value = _closed(value, "proposal_id")
        pending = value.get("pending")
        extra = await self._bookkeeping(space, message, proposal_id)
        upstream = _upstream(payload)
        if payload.status in (OutcomeStatus.EXECUTED, OutcomeStatus.MODIFIED):
            proposed = dict(value.get("proposal") or {})
            block = {
                **dict(value.get("block") or {}),
                **{name: text for name, text in proposed.items() if isinstance(text, str)},
            }
            for field in ("start", "end", "title"):
                changed = (payload.modified_args or {}).get(field)
                if isinstance(changed, str):
                    block[field] = changed
            detail = "the block is in the calendar"
            if upstream is not None:
                block["upstream_id"] = upstream
            elif block.get("upstream_id") is None:
                # The write landed but the calendar reported no event id (#1946 F13): the block
                # is kept as unconfirmed, which is what keeps a second one from being proposed.
                block["unconfirmed"] = True
                detail = "the block is in the calendar; the calendar reported no event id"
            written = {name: held for name, held in value.items() if name != "proposal"}
            written.update(
                {
                    "state": "written",
                    "block": block,
                    "detail": detail,
                    "updated_at": now.isoformat(),
                }
            )
            return await self._after_answer(
                space,
                message,
                decision_id,
                written,
                pending=pending,
                summary=f"{value.get('task') or 'assignment'}: the block is in the calendar",
                extra=[*extra, *await self._discard_expiry(space, proposal_id, now)],
            )
        # A decline is the owner's answer and stands; a failure or an expired confirmation says
        # nothing about it, so the same deadline may be proposed again after the cooldown.
        retry_at = (
            now + RETRY if payload.status in (OutcomeStatus.FAILED, OutcomeStatus.EXPIRED) else None
        )
        settled = _settled_value(
            value,
            state="no_proposal",
            reason=f"the proposal was {payload.status.value}",
            at=now,
            retry_at=retry_at,
        )
        return await self._after_answer(
            space,
            message,
            decision_id,
            settled,
            pending=pending,
            summary=f"{value.get('task') or 'assignment'}: {settled['detail']}",
            extra=[*extra, *await self._discard_expiry(space, proposal_id, now)],
        )

    async def _after_answer(
        self,
        space: str,
        message: Message,
        decision_id: str,
        value: dict[str, Any],
        *,
        pending: Any,
        summary: str,
        extra: list[Delta],
    ) -> Handled:
        """Record a proposal's answer and plan the report that arrived while it was open.

        #1946 F7: a notice that reached the plan while its proposal awaited an answer is not
        consumed without effect — the block it made (or the answer it got) is recorded, and that
        notice's own deadline is planned in the same commit.
        """
        now = self._commit.clock()
        answered = _drop(value, ("pending",))
        if not isinstance(pending, dict):
            return await self._record(
                space, message, decision_id, answered, summary=summary, deltas=extra
            )
        task = str(answered.get("task") or "assignment")
        notice = pending.get("notice")
        notice_id = notice if isinstance(notice, str) and notice else message.id
        if pending.get("due") is None:
            reason = str(pending.get("reason") or "no_settled_date")
            waiting = self._value(
                planner.Waiting(
                    key=str(answered.get("assignment") or ""), task=task, reason=reason
                ),
                answered,
                state="waiting",
                reason=reason,
                detail=f"waiting on the date ({reason})",
                notice_id=notice_id,
            )
            return await self._record(
                space,
                message,
                decision_id,
                waiting,
                summary=f"{task}: waiting on the date ({reason})",
                deltas=extra,
            )
        planned = _deadline(
            {**answered, "due": pending.get("due"), "previous_due": pending.get("previous_due")}
        )
        if planned is None:
            return await self._record(
                space, message, decision_id, answered, summary=summary, deltas=extra
            )
        step = await self._settled(
            planned, answered, message, decision_id, now, notice_id=notice_id
        )
        return await self._record_step(
            space,
            message,
            decision_id,
            planned.key,
            step,
            rationale=f"read one bounded availability window for {planned.task}",
            extra=extra,
        )

    # ------------------------------------------------------------------ state
    async def _by(self, space: str, field: str, command: str) -> dict[str, Any] | None:
        """The plan an unanswered command ``command`` belongs to, by id alone (#1946 F3).

        Matching on the id rather than on the plan's state is what lets a late answer land: a
        newer notice may have moved the plan on, and its block or read still has to be recorded.
        A handled outcome drops the id from the plan (:func:`_closed`), so its redelivery answers
        nothing a second time.
        """
        if not command:
            return None
        for record in await self._commit.state.list(space, prefix=planner.STATE_PREFIX):
            if record.value is None:
                continue
            value = dict(record.value)
            if value.get(field) == command:
                return value
        return None

    async def _open_proposal(self, space: str, current: dict[str, Any] | None) -> bool:
        """Whether the plan's proposal is still awaiting an answer (#1946 F1).

        While it is, a second notice must not plan anything: two proposals could both be
        confirmed, and one block would be orphaned with no plan pointing at it.
        """
        if current is None:
            return False
        proposal_id = current.get("proposal_id")
        if not isinstance(proposal_id, str) or not proposal_id:
            return False
        timer = await self._commit.state.get(space, f"{_EXPIRY_PREFIX}{proposal_id}")
        return timer is not None and timer.value.get("status") == "pending"

    def _value(
        self,
        planned: planner.Waiting | planner.Deadline,
        current: dict[str, Any] | None,
        **fields: Any,
    ) -> dict[str, Any]:
        """The plan's stored value: what the notice said, plus the state this step reached."""
        now = self._commit.clock().isoformat()
        value = _drop({"assignment": planned.key, "task": planned.task, **(current or {})}, _STALE)
        value.update(fields)
        value["updated_at"] = now
        if isinstance(planned, planner.Deadline):
            value.update(
                {
                    "course": planned.course,
                    "work": planned.work,
                    "due": planned.due.isoformat(),
                    "previous_due": (
                        planned.previous_due.isoformat() if planned.previous_due else None
                    ),
                }
            )
        else:
            # This notice settles no date; the plan holds no other one to fall back on (#1946 F5).
            value["due"] = None
        return value

    async def _settle(
        self,
        space: str,
        message: Message,
        decision_id: str,
        value: dict[str, Any],
        command: str,
        *,
        state: str,
        reason: str,
        retry_at: datetime | None = None,
        extra: list[Delta] | None = None,
    ) -> Handled:
        """Record a read's outcome, the command's bookkeeping and its expiry timer's end."""
        now = self._commit.clock()
        settled = _settled_value(value, state=state, reason=reason, at=now, retry_at=retry_at)
        return await self._record(
            space,
            message,
            decision_id,
            settled,
            summary=f"{value.get('task') or 'assignment'}: {reason}",
            deltas=[*(extra or ()), *await self._discard_expiry(space, command, now)],
        )

    async def _bookkeeping(self, space: str, message: Message, command: str) -> list[Delta]:
        """The label, work record and receipt every answered command carries (#1946 F2)."""
        if self._answered is None:
            return []
        return list(await self._answered(space, message, command))

    # ------------------------------------------------------------------ commit
    async def _record_step(
        self,
        space: str,
        message: Message,
        decision_id: str,
        key: str,
        step: _Step,
        *,
        rationale: str,
        extra: list[Delta] | None = None,
        basis: BasisRef | None = None,
    ) -> Handled:
        """Commit one planning step: its plan and the read it issues, with what came before it."""
        held = [*(extra or ()), *step.timers]
        if not step.commands:
            return await self._record(
                space, message, decision_id, step.value, summary=step.summary, deltas=held
            )
        return await self._commit_decision(
            space,
            message,
            decision_id,
            deltas=[Delta(key=state_key(key), value=step.value), *held],
            commands=step.commands,
            confidences=step.confidences,
            rationale=rationale,
            basis=basis,
        )

    async def _record(
        self,
        space: str,
        message: Message,
        decision_id: str,
        value: dict[str, Any],
        *,
        summary: str,
        deltas: list[Delta] | None = None,
    ) -> Handled:
        """Commit a model-free plan state with the event on record (no command, no entry)."""
        proposal = await self._ingestor.record(
            space, message, decision_id=decision_id, summary=summary
        )
        state = Delta(key=state_key(str(value.get("assignment") or "")), value=value)

        async def build(version: int) -> Any:
            return decision(
                decision_id,
                rationale=summary,
                basis=(*proposal.basis,),
                deltas=(*proposal.deltas, state, *(deltas or ())),
                expected_version=version,
            )

        return await self._commit.apply(
            space,
            build,
            trigger=message.id,
            causation_id=message.id,
            correlation_id=message.correlation_id,
        )

    async def _commit_decision(
        self,
        space: str,
        message: Message,
        decision_id: str,
        *,
        deltas: list[Delta],
        commands: tuple[CommandDraft, ...],
        confidences: tuple[float, ...],
        rationale: str,
        basis: BasisRef | None = None,
    ) -> Handled:
        """Commit one plan state with the command it issues (an ordinary confirmation path)."""
        proposal = await self._ingestor.record(
            space,
            message,
            decision_id=decision_id,
            summary=f"{event_summary(message)}: {rationale}",
        )
        refs = (*proposal.basis, *((basis,) if basis is not None else ()))

        async def build(version: int) -> Any:
            return decision(
                decision_id,
                rationale=rationale,
                basis=refs,
                deltas=(*proposal.deltas, *deltas),
                commands=commands,
                expected_version=version,
            )

        return await self._commit.apply(
            space,
            build,
            trigger=message.id,
            confidences=confidences,
            causation_id=message.id,
            correlation_id=message.correlation_id,
        )

    async def _noop(self, space: str, message: Message, decision_id: str, why: str) -> Handled:
        async def build(version: int) -> Any:
            return decision(
                decision_id,
                rationale=why,
                basis=(BasisRef("event", message.id),),
                expected_version=version,
            )

        return await self._commit.apply(space, build, trigger=message.id)

    async def _discard_expiry(self, space: str, command: str, at: datetime) -> list[Delta]:
        timer = await self._commit.state.get(space, f"{_EXPIRY_PREFIX}{command}")
        if timer is None or timer.value.get("status") != "pending":
            return []
        return [
            Delta(
                key=timer.key,
                value=self._commit.timer_done(dict(timer.value), status="discarded", at=at),
            )
        ]


def _report_of(
    planned: planner.Waiting | planner.Deadline, notice_id: str
) -> dict[str, str | None]:
    """What one notice reports, as the plan's pending field holds it.

    The notice's own id is part of the report, so the step planned from it says which mail it
    came from rather than whichever answer happened to unblock it (#1946 F12).
    """
    if isinstance(planned, planner.Waiting):
        return {"due": None, "previous_due": None, "reason": planned.reason, "notice": notice_id}
    return {
        "due": planned.due.isoformat(),
        "previous_due": planned.previous_due.isoformat() if planned.previous_due else None,
        "reason": None,
        "notice": notice_id,
    }


def _pending_due(pending: Any) -> Any:
    """The deadline a deferred report names, if the plan holds one."""
    return pending.get("due") if isinstance(pending, dict) else None


def _unresolved(pending: Any) -> bool:
    """Whether the plan's deferred report carries no settled date (#1946 F14)."""
    return isinstance(pending, dict) and pending.get("due") is None


def _same_report(report: dict[str, str | None], held: Any) -> bool:
    """Whether the plan already reports what ``report`` does, its notice id aside."""
    return isinstance(held, dict) and all(
        held.get(name) == value for name, value in report.items() if name != "notice"
    )


def _drop(value: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    """``value`` without ``fields``, copied."""
    return {name: held for name, held in value.items() if name not in fields}


def _settled_value(
    value: dict[str, Any],
    *,
    state: str,
    reason: str,
    at: datetime,
    retry_at: datetime | None = None,
) -> dict[str, Any]:
    """A plan as one step settled it: this step's outcome, never the previous step's."""
    settled = {"state": state, "detail": reason, "updated_at": at.isoformat()}
    if retry_at is not None:
        settled["retry_after"] = retry_at.isoformat()
    return {**_drop(value, _STALE), **settled}


def _closed(value: dict[str, Any], field: str) -> dict[str, Any]:
    """The plan with its command closed: the id no longer matches, the answer is on record."""
    return _drop(value, (field,))


def _retryable(value: dict[str, Any], now: datetime) -> bool:
    """Whether a plan settled without a fact may take this report as a reason to try again."""
    retry_after = value.get("retry_after")
    if value.get("state") != "no_proposal" or not isinstance(retry_after, str):
        return False
    try:
        return now >= datetime.fromisoformat(retry_after)
    except ValueError:
        return False


def _upstream(payload: CommandOutcomePayload) -> str | None:
    """The event id the calendar reported for a block it wrote, else ``None``."""
    if payload.status not in (OutcomeStatus.EXECUTED, OutcomeStatus.MODIFIED):
        return None
    result = payload.result if isinstance(payload.result, dict) else {}
    found = result.get("upstream_id")
    return found if isinstance(found, str) and found else None


def _fact(payload: CommandOutcomePayload) -> dict[str, Any] | None:
    """The availability fact a ``resources.read`` answer carries, else ``None``."""
    result = payload.result if isinstance(payload.result, dict) else {}
    text = result.get("text")
    if not isinstance(text, str) or not text:
        return None
    try:
        parsed = json.loads(text)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _deadline(value: dict[str, Any]) -> planner.Deadline | None:
    """The assignment a stored plan was made for, as the planner's own type."""
    due = value.get("due")
    if not isinstance(due, str):
        return None
    try:
        at = datetime.fromisoformat(due)
    except ValueError:
        return None
    previous = value.get("previous_due")
    return planner.Deadline(
        key=str(value.get("assignment") or ""),
        task=str(value.get("task") or "assignment"),
        course=value.get("course") if isinstance(value.get("course"), str) else None,
        work=str(value.get("work") or ""),
        due=at,
        previous_due=datetime.fromisoformat(previous) if isinstance(previous, str) else None,
    )
