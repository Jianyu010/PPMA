"""The v0 handlers for recorded events: intake, outcomes, mission reports, converse (plan §9.1).

Each handler runs under the space's ``ingest_lock``, asks the Ingestor for a proposal and commits
it once (rule 1). An outcome also answers its open-work record and sets its label, and reaches
the model only when it can change a belief (``stays_on_work``, #297); a mission report
closes its dispatch and its work record; a plain event is followed by the size check (rule 6).
The facade's own deltas and the answered work's id on the wake record (#377) are added again
after every re-apply, so a commit retried on newer state never drops them, and an answer whose
intake fails for good still commits them beside the failure (#385).
"""

import logging
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any

from ppma.core.asking import Asks, Cost, now_block, text_block
from ppma.core.commander.tools import awaits_answer, holding_tool, load_manifests
from ppma.core.commander.wakes import APP_REF_PREFIX
from ppma.core.commander.work import WorkRecord
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, BasisRef, Delta
from ppma.core.dispatch_diagnostics import failure_fields
from ppma.core.facade.commits import Commit, decision, label_delta
from ppma.core.facade.reads import IntakeReads, complete, held_key, repointed
from ppma.core.facade.streams import stream_delta, stream_status
from ppma.core.flow.labels import SENSITIVE
from ppma.core.ingestor.ingestor import Ingestor, event_summary
from ppma.core.ingestor.proposal import SurfaceProposal, WakeNote, event_app_refs
from ppma.core.ingestor.surfaces import wake_key
from ppma.core.records import INBOX_APP, flow_sources
from ppma.core.surface.entry import UNKNOWN_SOURCE, JsonValue
from ppma.core.surface.render import render_surface, split
from ppma.core.triggers import TimerTrigger
from ppma.hyper_agent.ports.ask import Agent
from ppma.hyper_agent.ports.errors import InferenceError, TransientInferenceError
from ppma.hyper_agent.ports.harness import DispatchResult
from ppma.hyper_agent.ports.tasks import Task
from ppma.storage.ports.read import EventLedgerReader
from ppma_contracts.converse import ConverseRequest
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.envelope import Message
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import (
    APP_HOLDER,
    COMMAND_OUTCOME,
    UI_ASK,
    UI_DELIVER_BRIEF,
    UI_NOTIFY,
    USER_REQUEST,
    CommandOutcomePayload,
    OutcomePath,
    OutcomeStatus,
)

logger = logging.getLogger(__name__)

PPMA_MISSION_REPORTED = "ppma.mission_reported"
"""PPMA-internal ledger event carrying a mission's report into the Ingestor (plan §12 dev. 3)."""

PPMA_SURFACE_OVERSIZE = "ppma.surface_oversize"
"""PPMA-internal ledger event recorded before a trimming pass (spec §10)."""

USER_NAMESPACE = "user."
EXPIRY_PREFIX = "scheduler/timers/expiry:"

CONVERSE_FRAMING = (
    "The user is talking to PPMA. Answer in a few sentences from what the surface and the open "
    "work show. Do not promise actions: PPMA acts through its own decisions, not through this "
    "reply. Say what you do not know."
)

REQUEST_BOX_FRAMING = (
    "The user typed this into PPMA's own app. It also went to PPMA as a request, which PPMA takes "
    "in and may act on separately. If it asks something, answer in a few sentences from what the "
    "surface shows. If it asks PPMA to do something, say in one or two sentences what you know "
    "that bears on it; never say it is done or promise it. Say what you do not know."
)
"""The converse framing for the PPMA app's request box (ADR-0040): the answer comes first, the
request's intake and the Commander run beside it."""


def skip_gate(message: Message) -> bool:
    """Spec §14 rule 1: user events, outcomes and PPMA's own reports are never noise."""
    return (
        message.type.startswith(USER_NAMESPACE)
        or message.type == COMMAND_OUTCOME
        or message.source.app == "ppma"
    )


def with_requesting_app(proposal: SurfaceProposal, message: Message) -> SurfaceProposal:
    """Name the requesting app on a ``user.request``'s wake record (the rule 2 target)."""
    if message.type != USER_REQUEST:
        return proposal
    return with_wake_ref(proposal, f"{APP_REF_PREFIX}{message.source.app}")


def with_wake_ref(proposal: SurfaceProposal, ref: str) -> SurfaceProposal:
    """``ref`` added to the proposal's wake record, if it has one."""
    deltas = []
    for delta in proposal.deltas:
        if delta.key.startswith("surface/wake/") and delta.value is not None:
            refs = list(delta.value.get("refs", []))
            if ref not in refs:
                refs.append(ref)
            delta = Delta(key=delta.key, value={**delta.value, "refs": refs})
        deltas.append(delta)
    return replace(proposal, deltas=tuple(deltas))


@dataclass(frozen=True, slots=True)
class Answering:
    """What the facade adds to an answer's intake (an outcome or a mission report): the answered
    work's id on the wake record, so ``WOKE_BY`` shows its record (#377), and its own deltas
    (label, work record, timer). Neither needs the model, so a skipped intake keeps them (#385).
    """

    work_id: str
    wake_kind: str
    extra: tuple[Delta, ...]
    message: Message | None = None
    """The answer itself: its app is named on a skipped intake's wake (``came_in``, #434)."""

    def finish(self, proposal: SurfaceProposal) -> SurfaceProposal:
        """The proposal with the work id on its wake record and the facade's deltas."""
        proposal = with_wake_ref(proposal, self.work_id)
        return replace(proposal, deltas=(*proposal.deltas, *self.extra))

    def skipped(self, decision_id: str, *, at: datetime) -> tuple[Delta, ...]:
        """The facade's deltas and a wake on the answered work, for a skipped intake."""
        apps = event_app_refs((self.message,)) if self.message is not None else ()
        note = WakeNote(kinds=(self.wake_kind,), refs=(self.work_id, *apps), at=at)
        return (*self.extra, Delta(key=wake_key(decision_id), value=note.model_dump(mode="json")))


NO_BELIEF_STATUSES = (OutcomeStatus.EXPIRED, OutcomeStatus.FAILED)
"""Outcome statuses that say how delivery went, never something about the user (#297)."""

SHOWN_TYPES = (UI_NOTIFY, UI_DELIVER_BRIEF)
"""Commands whose plain automatic ``executed`` outcome means only "shown to the user" (#688)."""


def stays_on_work(
    payload: CommandOutcomePayload,
    work: WorkRecord | None,
    manifests: Mapping[str, AppManifest],
) -> str | None:
    """Why an outcome stays on its command's work record without intake, or ``None`` to ingest.

    The answer to one of PPMA's own queries (a tool declared ``effect: none``, or
    ``resources.read``) is input to the decision that asked, already on the work record; an
    ``expired`` or ``failed`` outcome tells how delivery went; a notice or brief the app showed on
    its own (``executed``, ``auto``, no result or detail) says only that it was shown (#688: the
    feed lists it once its label is committed, so an extract first only delays it). None of them
    changes a belief about the user or their world. A ``ui.ask`` answer is the user's own words
    and is always ingested.
    """
    if payload.status in NO_BELIEF_STATUSES:
        return f"outcome {payload.status.value}: kept on its work record"
    if work is None or work.kind != "command" or work.target is None or work.type is None:
        return None
    if (
        work.type in SHOWN_TYPES
        and payload.status is OutcomeStatus.EXECUTED
        and payload.path is OutcomePath.AUTO
        and payload.result is None
        and payload.detail is None
    ):
        return f"{work.type} shown: kept on its work record"
    if holding_tool(work.target, work.type, manifests) is not None:
        # ADR-0039: a claim's or release's outcome says who holds the work (the holder step).
        return f"outcome of {work.type}: kept on its work record and the holder record"
    if work.type != UI_ASK and awaits_answer(work.target, work.type, manifests):
        return f"answer to PPMA's query {work.type}: kept on its work record"
    return None


class Events:
    """The event-side handlers of the facade."""

    def __init__(
        self,
        commit: Commit,
        ingestor: Ingestor,
        agent: Agent,
        *,
        ids: Callable[[], str],
        trim_threshold: int,
        ledger: EventLedgerReader,
        reads: IntakeReads | None = None,
    ) -> None:
        self._commit = commit
        self._ingestor = ingestor
        self._ledger = ledger
        self._reads = reads if reads is not None else IntakeReads(commit, ingestor)
        self._asks = Asks(agent, clock=commit.clock)
        self._ids = ids
        self._trim_threshold = trim_threshold
        self._trimming: set[str] = set()

    # ------------------------------------------------------------------ intake
    async def ingest(self, space: str, message: Message) -> Handled:
        """A plain app or user event: gate (unless rule 1), extract, jurisdiction, one commit."""
        status = stream_status(message)
        # The Core's copy of the app's stream state, in the same commit (TOOLS reads it, #609).
        streams = (stream_delta(status),) if status is not None else ()
        if message.type == APP_HOLDER:
            # ADR-0039: who holds a piece of the app's work is a typed fact; no model reads it.
            proposal = await self._ingestor.record(
                space,
                message,
                decision_id=self._ids(),
                summary=f"{APP_HOLDER} from {message.source.app}",
            )
        elif status is not None and status.initial and status.state == "ok":
            # Establishing transport alone says nothing new about the user's world.
            # Keep its skeleton/provenance, using the existing model-free record seam.
            # A confirmed outage and recovery do go through ordinary memory intake.
            proposal = await self._ingestor.record(
                space,
                message,
                decision_id=self._ids(),
                summary=f"First command stream observed for {status.app}.",
            )
        else:
            # ADR-0036: a picture of the event's own app is read first; intake resumes later.
            held = await self._reads.start(space, message, decision_id=self._ids())
            if held is not None:
                return held
            proposal = await self._ingestor.ingest(
                space, message, skip_gate=skip_gate(message), decision_id=self._ids()
            )
        handled = await self._commit_proposal(
            space, message, proposal, decision_id=None, extra=streams
        )
        return await self.after_entries(space, handled, trigger=message.id)

    async def resume(self, trigger: TimerTrigger) -> Handled:
        """ADR-0036: every read of a held event is in; run its intake with what was read."""
        space = trigger.space
        event_id = str(trigger.payload.get("event_id", ""))
        trigger_ref = f"timer:{trigger.timer_id}"
        timer_key = trigger.payload.get("timer_key")
        timer = (
            await self._commit.state.get(space, timer_key) if isinstance(timer_key, str) else None
        )
        done = (
            (
                Delta(
                    key=timer.key,
                    value=self._commit.timer_done(
                        dict(timer.value), status="completed", at=self._commit.clock()
                    ),
                ),
            )
            if timer is not None
            else ()
        )
        hold = await self._commit.state.get(space, held_key(event_id))
        entry = await self._ledger.get(space, event_id)
        if hold is None or hold.value is None or entry is None:
            if hold is not None:
                # The event is not on the ledger: nothing can resume it, so the hold must not
                # stay behind (review F2 on #538).
                logger.error("intake: held event %s is not on the ledger; hold dropped", event_id)
            noop = decision(
                self._ids(),
                rationale=(
                    f"no held intake for {event_id} to resume"
                    if hold is None
                    else f"held event {event_id} is not on the ledger: hold dropped"
                ),
                basis=(BasisRef("timer", trigger.timer_id),),
                deltas=(*done, *((Delta(key=hold.key, value=None),) if hold is not None else ())),
            )
            return await self._commit.apply(
                space, lambda version: _at(noop, version), trigger=trigger_ref
            )
        if not complete(hold.value):
            # Fired before every read is in (a replay, review F8): wait. The read that completes
            # the hold schedules the resume again.
            discarded = (
                (
                    Delta(
                        key=timer.key,
                        value=self._commit.timer_done(
                            dict(timer.value), status="discarded", at=self._commit.clock()
                        ),
                    ),
                )
                if timer is not None
                else ()
            )
            wait = decision(
                self._ids(),
                rationale=f"held event {event_id} still waits for its reads",
                basis=(BasisRef("timer", trigger.timer_id), BasisRef("hold", hold.key)),
                deltas=discarded,
            )
            return await self._commit.apply(
                space, lambda version: _at(wait, version), trigger=trigger_ref
            )
        message = entry.message
        proposal = await self._ingestor.ingest(
            space,
            repointed(message, hold.value),
            skip_gate=skip_gate(message),
            decision_id=self._ids(),
        )
        proposal = replace(
            proposal,
            basis=(
                *proposal.basis,
                BasisRef("hold", hold.key),
                *(
                    BasisRef("file", str(read["file"]))
                    for read in dict(hold.value.get("reads", {})).values()
                    if read.get("file")
                ),
            ),
        )
        handled = await self._commit_proposal(
            space,
            message,
            proposal,
            decision_id=None,
            trigger=trigger_ref,
            extra=(Delta(key=hold.key, value=None), *done),
        )
        return await self.after_entries(space, handled, trigger=message.id)

    async def outcome(self, space: str, message: Message) -> Handled:
        """A ``command.outcome``: label, answer the work record, discard the expiry, and ingest
        it only when it can change a belief (#297): see :func:`stays_on_work`. The answer to an
        intake read is kept for the held event instead (ADR-0036)."""
        read = await self._reads.answer(space, message, decision_id=self._ids())
        if read is not None:
            return read
        command_id = message.causation_id or ""
        payload = CommandOutcomePayload.model_validate(message.payload)
        decision_id = self._ids()
        work = (await self._commit.work(space)).get(command_id)
        command = await self._command(space, work)
        manifests = await load_manifests(self._commit.state)
        reason = stays_on_work(payload, work, manifests)
        if reason is None and work is None and await self._reads.issued_read(space, command_id):
            # A late answer to an intake read whose event already resumed (ADR-0036): its content
            # was the picture, never a belief.
            reason = "late answer to an intake read: kept on record"
        if reason is not None:
            proposal = await self._ingestor.record(
                space,
                message,
                decision_id=decision_id,
                summary=f"{event_summary(message)}: {reason}",
                wake_kinds=("answer",),
            )
        else:
            proposal = await self._ingestor.ingest(
                space,
                message,
                skip_gate=True,
                decision_id=decision_id,
                wake_kinds=("answer",),
                command=command,
            )
        extra: list[Delta] = [
            label_delta(
                command_id,
                status=payload.status.value,
                path=payload.path.value,
                outcome_id=message.id,
            )
        ]
        if work is not None:
            answered = work.model_copy(
                update={
                    "status": "answered",
                    "answer": {"status": payload.status.value, "result": payload.result},
                    "answered_at": self._commit.clock(),
                }
            )
            extra.append(self._commit.work_delta(answered))
        timer = await self._commit.state.get(space, f"{EXPIRY_PREFIX}{command_id}")
        if timer is not None and timer.value.get("status") == "pending":
            extra.append(
                Delta(
                    key=timer.key,
                    value=self._commit.timer_done(
                        dict(timer.value), status="discarded", at=self._commit.clock()
                    ),
                )
            )
        handled = await self._commit_proposal(
            space,
            message,
            proposal,
            decision_id=decision_id,
            answering=Answering(command_id, "answer", tuple(extra), message),
        )
        return await self.after_entries(space, handled, trigger=message.id)

    async def _command(self, space: str, work: WorkRecord | None) -> dict[str, JsonValue] | None:
        """The command an outcome answers, as ``COMMAND`` shows it; ``None`` for no record."""
        if work is None or work.kind != "command":
            return None
        issued = await self._commit.state.get(space, f"commands/{work.id}")
        args = issued.value.get("args", {}) if issued is not None else {}
        return {"id": work.id, "target": work.target, "type": work.type, "args": args}

    async def mission_report(
        self, space: str, dispatch_id: str, result: DispatchResult, *, message: Message
    ) -> Handled:
        """A dispatch's result: close the dispatch and its work record, ingest the report."""
        decision_id = self._ids()
        record = await self._commit.state.get(space, f"dispatches/{dispatch_id}")
        # The report carries what the mission was given, not a PPMA fact (ADR-0033 decision 2).
        sources = flow_sources(record.value) if record is not None else (UNKNOWN_SOURCE,)
        proposal = await self._ingestor.ingest(
            space,
            message,
            skip_gate=True,
            decision_id=decision_id,
            wake_kinds=("mission_report",),
            sources=sources,
        )
        extra: list[Delta] = []
        if record is not None:
            completed = result.outcome.value == "completed"
            # A failed mission keeps its bounded report, evidence and log on the record (#253):
            # the diagnosis stays visible to `/_local/status` and the ledger, never as an effect.
            diagnosis = (
                {} if completed else failure_fields(result, (f"mission {result.outcome.value}",))
            )
            extra.append(
                Delta(
                    key=record.key,
                    value={
                        **record.value,
                        "status": (
                            DispatchStatus.COMPLETED if completed else DispatchStatus.FAILED
                        ).value,
                        "progress": 1.0 if completed else record.value.get("progress"),
                        "summary": (result.report or result.log).split("\n", 1)[0],
                        **diagnosis,
                    },
                )
            )
        work = (await self._commit.work(space)).get(dispatch_id)
        if work is not None:
            extra.append(
                self._commit.work_delta(
                    work.model_copy(
                        update={
                            "status": "answered",
                            "answer": dict(message.payload),
                            "answered_at": self._commit.clock(),
                        }
                    )
                )
            )
        return await self._commit_proposal(
            space,
            message,
            proposal,
            decision_id=decision_id,
            answering=Answering(dispatch_id, "mission_report", tuple(extra), message),
        )

    async def converse(
        self,
        space: str,
        turn_id: str,
        request: ConverseRequest,
        *,
        on_delta: Callable[[str], Awaitable[None]] | None = None,
    ) -> Handled:
        """A converse turn: one text ask over the external surface; the reply, no state change.

        ``on_delta`` (the API's streamed reply) receives the reply text before the commit; the
        reply is also the decision's ``reply``.
        """
        entries = await self._commit.entries(space)
        external, _ = split(entries.values(), await self._commit.registry.thresholds())
        basis = [BasisRef("converse", turn_id)]
        rationale = "Answered in conversation"
        try:
            # The turn is the user's own words, unlabelled: it carries every sensitive label.
            text, answer = await self._asks.labelled(SENSITIVE).text(
                Task.CONVERSE_REPLY,
                REQUEST_BOX_FRAMING if request.app == INBOX_APP else CONVERSE_FRAMING,
                "Reply to the user's turn.",
                context=[
                    now_block(self._commit.clock()),
                    text_block("SURFACE_EXTERNAL", render_surface(external, {})),
                    text_block("TURN", request.text),
                ],
            )
            # What it cost and which agent wrote it, like every decision (#367, #368).
            basis.extend(Cost().plus(answer).refs())
        except TransientInferenceError:
            raise
        except InferenceError as exc:
            # Contained like every other stage (rule 11): an engine not cleared for the turn
            # (ADR-0033) or any permanent failure is an explainable answer, not a crash.
            reason = f"{type(exc).__name__}: {exc}"
            basis.append(BasisRef("failure", Task.CONVERSE_REPLY, reason))
            rationale = f"Could not answer in conversation: {reason}"
            text = f"I could not answer this here. {exc}"

        reply = text or "I have nothing to add yet."
        if on_delta is not None:
            await on_delta(reply)

        async def build(version: int) -> ActivationDecision:
            return decision(
                self._ids(),
                rationale=rationale,
                basis=basis,
                expected_version=version,
                reply=reply,
            )

        return await self._commit.apply(
            space,
            build,
            trigger=turn_id,
            causation_id=turn_id,
            correlation_id=request.correlation_id,
        )

    # ------------------------------------------------------------------ after a commit
    async def after_entries(self, space: str, handled: Handled, *, trigger: str) -> Handled:
        """Rule 6 and 7: announce an external change, then trim once if the surface is too big.

        Nothing here may raise (rule 1): a trim that fails is logged and left to the next commit.
        """
        if handled.decision.kind.value == "noop":
            return handled
        touched = any(delta.key.startswith("surface/entries/") for delta in handled.decision.deltas)
        if not touched:
            return handled
        after = await self._hooks(space, handled.applied.version, trigger, previous=handled)
        return after or handled

    async def owed(self, space: str, *, version: int, trigger: str) -> None:
        """Rule 6 and 7 for a commit at ``version`` whose hooks a restart interrupted (#373).

        The same trigger and version as the interrupted run, so a notice it already sent is not
        sent twice; the size check re-measures the surface as it is now.
        """
        await self._hooks(space, version, trigger, previous=None)

    async def _hooks(
        self, space: str, version: int, trigger: str, *, previous: Handled | None
    ) -> Handled | None:
        try:
            await self._commit.announce(space, version, trigger=trigger)
        except Exception:
            logger.exception("core: could not announce the about_me change for %s", trigger)
        if space in self._trimming:
            return previous
        try:
            measured = await self._commit.size(space)
            if measured <= self._trim_threshold:
                return previous
            self._trimming.add(space)
            try:
                return await self._trim(space, previous, measured)
            finally:
                self._trimming.discard(space)
        except Exception:
            logger.exception("core: the trimming pass failed; the next commit re-checks the size")
            return previous

    async def _trim(self, space: str, previous: Handled | None, measured: int) -> Handled | None:
        decision_id = self._ids()
        oversize = await self._commit.committer.emit(
            space,
            PPMA_SURFACE_OVERSIZE,
            {"tokens": measured, "threshold": self._trim_threshold, "decision_id": decision_id},
        )
        proposal = await self._ingestor.trim(
            space,
            measured=measured,
            threshold=self._trim_threshold,
            decision_id=decision_id,
            caused_by=oversize.message.id,
        )
        # The trim's decision re-lists the wake records the previous commit left, so the Runtime
        # still queues the Commander (rule 5) when the returned decision is the trim's.
        pending = [
            delta
            for delta in (previous.decision.deltas if previous is not None else ())
            if delta.key.startswith("surface/wake/") and delta.value is not None
        ]
        proposal = replace(proposal, deltas=(*proposal.deltas, *pending))
        handled = await self._commit_proposal(
            space, oversize.message, proposal, decision_id=decision_id, trigger=oversize.message.id
        )
        if proposal.skipped is not None:
            # The failure is on record; the previous decision still names the wake records it
            # left, so the Runtime queues the Commander for them (rule 5).
            return previous
        return handled

    # ------------------------------------------------------------------ shared
    async def _commit_proposal(
        self,
        space: str,
        message: Message,
        proposal: SurfaceProposal,
        *,
        decision_id: str | None,
        trigger: str | None = None,
        answering: Answering | None = None,
        extra: tuple[Delta, ...] = (),
    ) -> Handled:
        """Commit a proposal once; a skipped proposal is recorded as a failure (rule 9).

        ``answering`` adds the facade's own deltas to an answer's proposal and to every re-apply;
        a skipped answer still commits them, with a wake, beside the failure (#385).
        """
        trigger_ref = trigger or message.id
        if proposal.skipped is not None:
            failed_id = decision_id or self._ids()
            kept = (
                answering.skipped(failed_id, at=self._commit.clock())
                if answering is not None
                else ()
            ) + extra
            applied = await self._commit.committer.record_failure(
                space,
                decision_id=failed_id,
                trigger=trigger_ref,
                reason=proposal.skipped,
                causation_id=message.id,
                correlation_id=message.correlation_id,
                extra=kept,
            )
            noop = decision(
                failed_id,
                rationale=f"could not decide on {trigger_ref} because {proposal.skipped}",
                basis=proposal.basis,
                deltas=kept,
            )
            return Handled(decision=noop, applied=applied)

        def prepared(proposal: SurfaceProposal) -> SurfaceProposal:
            proposal = with_requesting_app(proposal, message)
            proposal = answering.finish(proposal) if answering is not None else proposal
            return replace(proposal, deltas=(*proposal.deltas, *extra)) if extra else proposal

        chosen = decision_id or _decision_id_of(proposal) or self._ids()
        current = prepared(proposal)

        async def build(version: int) -> ActivationDecision:
            nonlocal current
            if current.replay is not None and version != await self._commit.state.version(space):
                current = prepared(
                    await self._ingestor.reapply(current, fresh=await self._commit.entries(space))
                )
            return decision(
                chosen,
                rationale=current.rationale,
                basis=current.basis,
                deltas=current.deltas,
                expected_version=version,
            )

        return await self._commit.apply(
            space,
            build,
            trigger=trigger_ref,
            causation_id=message.id,
            correlation_id=message.correlation_id,
            # A retry re-applies the cached verbs with no model call, so it gets the attempts of
            # any model-free handler: with three, a wake and a dispatch's status updates landing
            # in the window could record a user's event as failed (rule 1).
        )


async def _at(built: ActivationDecision, version: int) -> ActivationDecision:
    """``built`` expecting ``version`` (a decision that reads no state of its own)."""
    return replace(built, expected_version=version)


def _decision_id_of(proposal: SurfaceProposal) -> str | None:
    """The decision id the proposal's wake record or decision node was built with."""
    for delta in proposal.deltas:
        if delta.key.startswith("surface/wake/"):
            return delta.key.removeprefix("surface/wake/")
    return None


def mission_message(
    dispatch_id: str, result: DispatchResult, *, message_id: str, space: str, now: datetime
) -> Message:
    """The ``ppma.mission_reported`` event a dispatch result becomes (plan §12 deviation 3)."""
    from ppma_contracts.envelope import Kind, Source

    payload: dict[str, Any] = {
        "dispatch_id": dispatch_id,
        "outcome": result.outcome.value,
        "report": result.report,
        "evidence": list(result.evidence),
        "proposed": dict(result.proposed_delta or {}),
        "log": result.log,
    }
    return Message(
        id=message_id,
        kind=Kind.EVENT,
        type=PPMA_MISSION_REPORTED,
        space=space,
        source=Source(app="ppma", app_version="v0"),
        occurred_at=now,
        correlation_id=dispatch_id,
        payload=payload,
    )
