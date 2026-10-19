"""``Ingestor``: the class the facade holds (plan §7).

``ingest`` runs one event through gate → extract → jurisdiction and returns a
:class:`SurfaceProposal`; ``ingest_chunk`` (``batch``) and ``trim`` (``trim``) are the batch and
trimming paths; ``let_go`` and ``keep`` are the exit check's two memory outcomes, made as the
Core actor; ``reapply`` repeats a proposal's verb applications on fresh entries after a stale
commit, with no model call. A stage that fails for good (``AnswerShapeError`` or any other
``PermanentInferenceError``) yields a ``skipped`` proposal (spec §14 rule 11); a
``TransientInferenceError`` propagates for the lane to retry.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime

from ppma.core.asking import Cost
from ppma.core.decisions import BasisRef
from ppma.core.flow.import_labels import source_for
from ppma.core.ingestor import batch, prompts, trim
from ppma.core.ingestor.applying import (
    USER_REQUEST,
    Pending,
    UnplacedEvent,
    actor_for,
    core_actor,
)
from ppma.core.ingestor.extract import run_extract
from ppma.core.ingestor.gate import Gated, run_gate
from ppma.core.ingestor.intake import run_intake
from ppma.core.ingestor.jurisdiction import run_jurisdiction
from ppma.core.ingestor.progress import FAST_WAKE, GateCheckpoint
from ppma.core.ingestor.proposal import SurfaceProposal, skipped, until_timer_id
from ppma.core.ingestor.runner import Runner
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.categories import Category
from ppma.core.surface.entry import Entries, EventSource, JsonValue
from ppma.core.surface.render import DEFAULT_THRESHOLD
from ppma.core.surface.verb_types import VerbApplication
from ppma.hyper_agent.ports.ask import Agent
from ppma.hyper_agent.ports.errors import NotClearedError, PermanentInferenceError
from ppma.storage.ports.read import StateReader
from ppma_contracts.envelope import Message

__all__ = ["DEFAULT_THRESHOLD", "Ingestor"]


def event_summary(message: Message) -> str:
    """The one-line summary of an event that skipped the gate."""
    return f"{message.type} from {message.source.app}"


def checkpoint(gated: Gated) -> GateCheckpoint:
    """The durable checkpoint of one gate verdict: category names, not the registry's objects."""
    return GateCheckpoint(
        verdict="noise" if gated.noise else "digest",
        categories=tuple(category.name for category in gated.categories),
        unknown=gated.unknown,
        reason=gated.reason,
    )


def _resume_from(
    gate: GateCheckpoint, categories: Mapping[str, Category], notes: list[str]
) -> list[Category]:
    """The categories a continuation offers: the checkpoint's, resolved against the registry now.

    A category the checkpoint named that no plug-in registers any more is dropped and noted, never
    offered to extract as an unknown. A checkpoint whose categories are all gone offers every
    registered category, the same answer the gate gives when nothing usable was picked.
    """
    offered: list[Category] = []
    for name in gate.categories:
        found = categories.get(name)
        if found is None:
            notes.append(f"checkpoint category {name!r} is no longer registered")
        elif found not in offered:
            offered.append(found)
    if not offered:
        notes.append("no checkpoint category is registered any more; every category offered")
        offered = list(categories.values())
    return offered


class Ingestor:
    """One event at a time per space: propose what it does to memory (spec §6)."""

    def __init__(
        self,
        state: StateReader,
        agent: Agent,
        registry: PluginRegistry,
        *,
        clock: Callable[[], datetime],
        ids: Callable[[], str],
        threshold: float = DEFAULT_THRESHOLD,
    ) -> None:
        self._runner = Runner(state, agent, registry, clock=clock, ids=ids, threshold=threshold)

    async def ingest(
        self,
        space: str,
        message: Message,
        *,
        skip_gate: bool,
        decision_id: str,
        wake_kinds: Sequence[str] = (),
        command: Mapping[str, JsonValue] | None = None,
        sources: Sequence[EventSource] | None = None,
        gate: GateCheckpoint | None = None,
        fast: bool = False,
    ) -> SurfaceProposal:
        """Gate (unless ``skip_gate`` or ``gate``), extract, jurisdiction; the proposal for one
        event. A ``user.*`` event that answers no command and resumes from no checkpoint takes
        one ``ingest.intake`` ask instead of extract then jurisdiction (#858).

        ``wake_kinds`` are extra kinds the facade wants on the wake record (``answer`` for a
        ``command.outcome``, ``mission_report`` for a report); any of them forces a wake.
        ``command`` is the command an outcome answers (#297): extract sees it, and an outcome
        that says nothing beyond the command having run skips jurisdiction (a ``ui.ask`` answer,
        the user's own words, never does). ``sources`` replaces the event's own on the entries
        it shapes (a mission report carries its dispatch's, ADR-0033).

        ``gate`` is a checkpoint a continuation resumes from (#405): the stage that already ran
        for this event is not asked again, and the categories it picked are the ones offered.
        ``fast`` lets a digest verdict stop the run at the gate: the proposal then carries the
        checkpoint and ``fast=True``, and the facade owes the rest as a continuation. A run that
        resumes from a checkpoint never stops fast — that would owe itself forever.
        """
        runner = self._runner
        registered = await runner.snapshot()
        surfaces = await runner.surfaces(space, registered)
        now = runner.clock()
        attachments = prompts.message_attachments(message)
        basis = (BasisRef("event", message.id),)
        cost = Cost()
        notes: list[str] = []
        # What each ask carries (ADR-0033): the event, and the surfaces where they are shown. An
        # outcome's ``COMMAND`` was written over the whole surface, so its extract carries it too.
        labeller = await runner.labeller(space)
        sources = (
            tuple(sources)
            if sources is not None
            else (await source_for(runner.state, space, message),)
        )
        own = labeller.sensitivity(sources)
        seen = own | await runner.surface_labels(space, labeller, surfaces)
        with_surfaces = runner.asks.labelled(seen)
        event_only = runner.asks.labelled(own if command is None else seen)
        stage = prompts.GATE
        try:
            if gate is not None:
                offered = _resume_from(gate, registered.categories, notes)
                summary = gate.reason
            elif skip_gate:
                offered = list(registered.categories.values())
                summary = event_summary(message)
            else:
                gated, spent = await run_gate(
                    with_surfaces,
                    now=now,
                    message=message,
                    attachments=attachments,
                    surfaces=surfaces,
                    categories=registered.categories,
                )
                cost = cost.add(spent)
                if gated.unknown:
                    notes.append("gate named unknown categories: " + ", ".join(gated.unknown))
                if gated.noise:
                    reason = f"noise: {gated.reason}"
                    return await runner.finish(
                        surfaces,
                        registered,
                        space=space,
                        decision_id=decision_id,
                        caused_by=message.id,
                        events=(message,),
                        summaries=(reason,),
                        wake_kinds=wake_kinds,
                        basis=basis,
                        cost=cost,
                        notes=[reason, *notes],
                    )
                checkpoint_ = checkpoint(gated)
                if fast and gated.fast:
                    # #405: the gate says the user is waiting on this event. Record the verdict
                    # and wake the Commander now; extract and jurisdiction are owed as a durable
                    # continuation the facade commits beside this decision.
                    note = f"fast: {gated.reason}"
                    proposal = await runner.finish(
                        surfaces,
                        registered,
                        space=space,
                        decision_id=decision_id,
                        caused_by=message.id,
                        events=(message,),
                        summaries=(note,),
                        wake_kinds=(*wake_kinds, FAST_WAKE),
                        basis=basis,
                        cost=cost,
                        notes=[note, *notes],
                    )
                    return replace(proposal, gate=checkpoint_, fast=True)
                offered = list(gated.categories)
                summary = gated.reason
            if prompts.single_intake(message, command) and gate is None:
                # #858: the user's own words, no outcome and no checkpoint to resume: one ask
                # (``ingest.intake``) for the records and what they do to memory, instead of
                # extract then jurisdiction.
                stage = prompts.INTAKE
                extracted, answer, spent = await run_intake(
                    with_surfaces,
                    now=now,
                    message=message,
                    attachments=attachments,
                    surfaces=surfaces,
                    verbs=registered.verbs,
                    categories=registered.categories,
                )
                cost = cost.add(spent)
                notes.extend(extracted.notes)
            else:
                stage = prompts.EXTRACT
                extracted, spent = await run_extract(
                    event_only,
                    now=now,
                    message=message,
                    attachments=attachments,
                    offered=offered,
                    categories=registered.categories,
                    command=command,
                )
                cost = cost.add(spent)
                notes.extend(extracted.notes)
                if (
                    command is not None
                    and not prompts.is_ask_answer(command)
                    and not extracted.records
                ):
                    # The outcome is on its command's work record; nothing in it changes a belief.
                    return await runner.finish(
                        surfaces,
                        registered,
                        space=space,
                        decision_id=decision_id,
                        caused_by=message.id,
                        events=(message,),
                        summaries=(f"{summary}: nothing beyond the command having run",),
                        wake_kinds=wake_kinds,
                        basis=basis,
                        cost=cost,
                        notes=["outcome: no records beyond the command having run", *notes],
                    )
                stage = prompts.JURISDICTION
                answer, spent = await run_jurisdiction(
                    with_surfaces,
                    now=now,
                    message=message,
                    summary=summary,
                    records=extracted.records,
                    surfaces=surfaces,
                    verbs=registered.verbs,
                    categories=registered.categories,
                )
                cost = cost.add(spent)
        except PermanentInferenceError as exc:
            if message.type != USER_REQUEST:
                refusal = (
                    (exc.engine or "unknown", tuple(sorted(exc.missing)))
                    if isinstance(exc, NotClearedError)
                    else None
                )
                return skipped(f"{stage}: {exc}", basis=basis, cost=cost, refusal=refusal)
            # Rule 2 (spec §14): a user request surfaces even when the model stage failed for
            # good; the deterministic fallback runs alone and the failure stays on record.
            failure = f"{stage}: {exc}"
            return await runner.finish(
                surfaces,
                registered,
                space=space,
                decision_id=decision_id,
                caused_by=message.id,
                events=(message,),
                summaries=(event_summary(message),),
                fallback=(message, actor_for(message, at=now, sources=sources)),
                wake_kinds=wake_kinds,
                basis=(*basis, BasisRef("failure", stage, str(exc))),
                cost=cost,
                notes=[f"failed {failure}; the request surfaces by the core rule", *notes],
            )
        actor = actor_for(message, at=now, sources=sources)
        pending = tuple(
            Pending(actor, application, extracted.records) for application in answer.apply
        )
        notes.extend(f"deviation: {line}" for line in answer.deviations)
        notes.extend(f"unplaced: {line}" for line in answer.unplaced)
        fallback = (message, actor) if message.type == USER_REQUEST else None
        said = "; ".join(record.text for record in extracted.records if record.text.strip())
        presupposes = tuple(line.strip() for line in answer.unplaced if line.strip())
        unplaced = (
            UnplacedEvent(message, actor, presupposes, said or summary) if presupposes else None
        )
        return await runner.finish(
            surfaces,
            registered,
            space=space,
            decision_id=decision_id,
            caused_by=message.id,
            events=(message,),
            summaries=(summary,),
            pending=pending,
            fallback=fallback,
            wake_kinds=wake_kinds,
            basis=basis,
            cost=cost,
            notes=notes,
            unplaced=unplaced,
        )

    async def record(
        self,
        space: str,
        message: Message,
        *,
        decision_id: str,
        summary: str,
        wake_kinds: Sequence[str] = (),
    ) -> SurfaceProposal:
        """The event on record (skeleton node, wake) with no model call and no entry change: an
        outcome whose content is all on its command's work record (#297)."""
        runner = self._runner
        registered = await runner.snapshot()
        surfaces = await runner.surfaces(space, registered)
        return await runner.finish(
            surfaces,
            registered,
            space=space,
            decision_id=decision_id,
            caused_by=message.id,
            events=(message,),
            summaries=(summary,),
            wake_kinds=wake_kinds,
            basis=(BasisRef("event", message.id),),
            notes=[summary],
        )

    async def ingest_chunk(
        self, space: str, messages: Sequence[Message], *, import_id: str, decision_id: str
    ) -> SurfaceProposal:
        """Batch intake of one chunk (spec §6.5): no gate, batch extract, batch jurisdiction."""
        return await batch.ingest_chunk(
            self._runner, space, messages, import_id=import_id, decision_id=decision_id
        )

    async def trim(
        self,
        space: str,
        *,
        measured: int,
        threshold: int,
        decision_id: str,
        caused_by: str | None = None,
    ) -> SurfaceProposal:
        """The trimming pass (spec §10): the surface is over ``threshold`` at ``measured``."""
        return await trim.trim(
            self._runner,
            space,
            measured=measured,
            threshold=threshold,
            decision_id=decision_id,
            caused_by=caused_by,
        )

    async def let_go(
        self, space: str, entry_id: str, reason: str, *, decision_id: str
    ) -> SurfaceProposal:
        """The exit check said let go: the Core retires the situation (its timer is discarded)."""
        application = VerbApplication(
            verb="core.let_go", args={"entry": entry_id, "reason": reason}, reason=reason
        )
        return await self._core_change(
            space, entry_id, application, decision_id=decision_id, note=f"let go: {reason}"
        )

    async def keep(
        self, space: str, entry_id: str, until: datetime, reason: str, *, decision_id: str
    ) -> SurfaceProposal:
        """The exit check said keep: the Core moves the situation's ``until`` (timer re-armed)."""
        application = VerbApplication(
            verb="core.keep",
            args={"entry": entry_id, "until": until.isoformat(), "reason": reason},
            reason=reason,
        )
        return await self._core_change(
            space,
            entry_id,
            application,
            decision_id=decision_id,
            note=f"keep until {until.isoformat()}: {reason}",
        )

    async def _core_change(
        self,
        space: str,
        entry_id: str,
        application: VerbApplication,
        *,
        decision_id: str,
        note: str,
    ) -> SurfaceProposal:
        runner = self._runner
        registered = await runner.snapshot()
        surfaces = await runner.surfaces(space, registered)
        trigger = f"timer:{until_timer_id(entry_id)}"
        actor = core_actor(trigger, at=runner.clock())
        return await runner.finish(
            surfaces,
            registered,
            space=space,
            decision_id=decision_id,
            caused_by=trigger,
            pending=(Pending(actor, application, ()),),
            basis=(BasisRef("timer", until_timer_id(entry_id)),),
            notes=[note],
        )

    async def reapply(self, proposal: SurfaceProposal, *, fresh: Entries) -> SurfaceProposal:
        """The same verb applications on a fresh working copy; no model call (plan §9.1 rule 4)."""
        if proposal.replay is None:
            return proposal
        runner = self._runner
        registered = await runner.snapshot()
        surfaces = await runner.fresh_surfaces(proposal.replay.space, registered, fresh)
        return await runner.replay(proposal.replay, surfaces, registered)
