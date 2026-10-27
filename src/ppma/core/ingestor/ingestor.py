"""``Ingestor``: the class the facade holds (plan §7).

``ingest`` runs one event through gate → extract → jurisdiction and returns a
:class:`SurfaceProposal`; ``prepare`` and ``judge`` split that path for a burst of app events
(#859): gate and extract run before the ingest lock, then one jurisdiction ask judges every
prepared event of the burst together. ``ingest_chunk`` (``batch``) and ``trim`` (``trim``) are
the batch and trimming paths; ``let_go`` and ``keep`` are the exit check's two memory outcomes,
made as the Core actor; ``reapply`` repeats a proposal's verb applications on fresh entries
after a stale commit, with no model call. A stage that fails for good (``AnswerShapeError`` or
any other ``PermanentInferenceError``) yields a ``skipped`` proposal (spec §14 rule 11); a
``TransientInferenceError`` propagates for the lane to retry.
"""

from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring
from ppma.core.asking import Asks, Cost, Reduction, Withheld
from ppma.core.decisions import BasisRef, Refusal
from ppma.core.filters import patterns_of
from ppma.core.flow.import_labels import source_for
from ppma.core.flow.labels import SENSITIVE, Labeller
from ppma.core.ingestor import batch, gate_slice, jurisdiction_slice, prompts, trim
from ppma.core.ingestor.applying import (
    PPMA_APP,
    USER_REQUEST,
    Pending,
    UnplacedEvent,
    actor_for,
    core_actor,
)
from ppma.core.ingestor.corrections import correction_of
from ppma.core.ingestor.extract import run_extract
from ppma.core.ingestor.gate import Gated, run_gate
from ppma.core.ingestor.intake import run_intake
from ppma.core.ingestor.jurisdiction import run_burst_jurisdiction, run_jurisdiction
from ppma.core.ingestor.progress import FAST_WAKE, GateCheckpoint
from ppma.core.ingestor.proposal import SurfaceProposal, skipped, until_timer_id
from ppma.core.ingestor.runner import Registered, Runner
from ppma.core.ingestor.surfaces import Surfaces
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.categories import Category
from ppma.core.surface.entry import Entries, EventSource, JsonValue
from ppma.core.surface.layout import SurfaceLayouts
from ppma.core.surface.render import DEFAULT_THRESHOLD
from ppma.core.surface.size import DEFAULT_TRIM_THRESHOLD
from ppma.core.surface.verb_types import ExtractRecord, VerbApplication
from ppma.hyper_agent.ports.ask import Agent
from ppma.hyper_agent.ports.errors import PermanentInferenceError
from ppma.storage.ports.read import StateReader
from ppma_contracts.envelope import Message

__all__ = ["DEFAULT_THRESHOLD", "Ingestor", "Prepared"]


def event_summary(message: Message) -> str:
    """The one-line summary of an event that skipped the gate."""
    return f"{message.type} from {message.source.app}"


def checkpoint(gated: Gated, message: Message, labels: Iterable[str]) -> GateCheckpoint:
    """The durable checkpoint of one gate verdict: category names, not the registry's objects,
    and the event's filter patterns, so the commit counts the verdict against them (ADR-0042).

    ``labels`` is what the gate's ask was stamped with: a continuation carries the reason as
    model text, so it must be stamped with what wrote it (#447 review F4).
    """
    return GateCheckpoint(
        verdict="noise" if gated.noise else "digest",
        categories=tuple(category.name for category in gated.categories),
        unknown=gated.unknown,
        reason=gated.reason,
        patterns=patterns_of(message),
        labels=tuple(sorted(labels)),
    )


def _resumed_labels(gate: GateCheckpoint) -> frozenset[str]:
    """What a resumed checkpoint's ``reason`` rests on: the labels of the ask that wrote it, or
    every sensitive label when the checkpoint does not say (a record from before #447)."""
    return SENSITIVE if gate.labels is None else frozenset(gate.labels)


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


@dataclass(frozen=True, slots=True)
class Prepared:
    """One app event through gate and extract, ready for jurisdiction (#859).

    Built before the ingest lock; :meth:`Ingestor.judge` asks jurisdiction over one or several
    of these under it.
    """

    message: Message
    summary: str
    """Why the gate digested the event (the burst's ``EVENTS`` block shows it)."""
    records: tuple[ExtractRecord, ...]
    notes: tuple[str, ...]
    """What the stages noted so far: the gate's unknown categories, extract's drops."""
    cost: Cost
    sources: tuple[EventSource, ...]
    """The event's own sources, as flow policy labels them (ADR-0033)."""
    own: frozenset[str]
    """The sensitivity labels of the event alone (its extract is stamped with these)."""
    gate: GateCheckpoint | None = None
    """The gate's verdict on the event, committed on its progress record (ADR-0042)."""
    withheld: tuple[Withheld, ...] = ()
    """What the gate's ask left out to fit the engine's clearance (#447)."""
    summary_labels: frozenset[str] = frozenset()
    """What the gate's ``reason`` rests on: the material of the ask that wrote it. The
    jurisdiction ask carries the reason as model text, so a retry may only go out when the
    engine is cleared for this too (#447 review F2)."""


def _refusal_of(exc: PermanentInferenceError) -> Refusal | None:
    """A permanent failure's structured refusal, when it is an engine-clearance one (#560)."""
    return Refusal.from_error(exc)


def _left_out(basis: tuple[BasisRef, ...], withheld: Iterable[Withheld]) -> tuple[BasisRef, ...]:
    """``basis`` plus one ``withheld`` ref per ask that decided with less (#447), each once.

    A stage that reduced adds its ref where it asked; the stages after it see the same list, so
    a ref already in the basis is not repeated.
    """
    refs = list(basis)
    for found in withheld:
        ref = found.basis()
        if ref not in refs:
            refs.append(ref)
    return tuple(refs)


class Ingestor:
    """One event at a time per space: propose what it does to memory (spec §6).

    A burst of app events is the one exception (#859): ``prepare`` runs each event's gate and
    extract before the ingest lock, and ``judge`` asks one jurisdiction over all of them.
    """

    def __init__(
        self,
        state: StateReader,
        agent: Agent,
        registry: PluginRegistry,
        *,
        clock: Callable[[], datetime],
        ids: Callable[[], str],
        threshold: float = DEFAULT_THRESHOLD,
        size_base: int = DEFAULT_TRIM_THRESHOLD,
        layouts: SurfaceLayouts | None = None,
        profiling: ProfilingWiring = NO_PROFILING,
    ) -> None:
        self._profiling = profiling
        self._runner = Runner(
            state,
            agent,
            registry,
            clock=clock,
            ids=ids,
            threshold=threshold,
            size_base=size_base,
            layouts=layouts,
            profiling=profiling,
        )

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
        basis: tuple[BasisRef, ...] = (BasisRef("event", message.id),)
        cost = Cost()
        notes: list[str] = []
        # The verdict this run asked the gate for, carried on the proposal (ADR-0042).
        seen_gate: GateCheckpoint | None = None
        # What each ask carries (ADR-0033): the event, and the surfaces where they are shown. An
        # outcome's ``COMMAND`` was written over the whole surface, so its extract carries it too.
        labeller = await runner.labeller(space)
        sources = (
            tuple(sources)
            if sources is not None
            else (await source_for(runner.state, space, message),)
        )
        own = labeller.sensitivity(sources)
        answers = await runner.work_answers(space)
        answer_labels = labeller.sensitivity(answers)
        rows, filtered = await runner.filter_rows(space)
        seen = own | await runner.surface_labels(space, labeller, surfaces, answers)
        with_surfaces = runner.asks.labelled(seen)
        # What a retried ask left out to fit the engine's clearance (#447), named in the basis.
        withheld: list[Withheld] = []
        gate_sent: list[frozenset[str]] = []
        # What a model-written summary rests on: the event's own words, else the whole gate ask.
        # A resumed checkpoint names the ask that wrote its reason, or counts as every sensitive
        # label when it does not (#447 review F4); a gate retry narrows it to what that retry
        # carried (#447 review F2).
        summary_labels = (
            _resumed_labels(gate)
            if gate is not None
            else own
            if skip_gate
            else seen | labeller.sensitivity(filtered)
        )
        # The gate alone reads the filter rows, so only its ask carries their apps' labels.
        gate_asks = runner.asks.labelled(seen | labeller.sensitivity(filtered))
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
                with self._profiling.profiler.span("ingest.gate", component=Component.INGESTOR):
                    gated, spent = await run_gate(
                        gate_asks,
                        now=now,
                        message=message,
                        attachments=attachments,
                        reduction=Reduction(
                            part=gate_slice.part(surfaces, labeller, message),
                            fixed=own | labeller.sensitivity(filtered) | answer_labels,
                            record=withheld.append,
                            sent=gate_sent.append,
                        ),
                        categories=registered.categories,
                        filters=rows,
                        # The event this question is about: the command outcome that event
                        # later settles joins this question's shadow by that name, never by the
                        # question's own content (#160).
                        correlation=message.id,
                    )
                cost = cost.add(spent)
                basis = _left_out(basis, withheld)
                summary_labels = gate_sent[-1] if gate_sent else summary_labels
                if gated.unknown:
                    notes.append("gate named unknown categories: " + ", ".join(gated.unknown))
                checkpoint_ = checkpoint(gated, message, summary_labels)
                if gated.noise:
                    reason = f"noise: {gated.reason}"
                    noise = await runner.finish(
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
                    return replace(noise, gate=checkpoint_)
                seen_gate = checkpoint_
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
                with self._profiling.profiler.span("ingest.intake", component=Component.INGESTOR):
                    extracted, answer, spent = await run_intake(
                        with_surfaces,
                        now=now,
                        message=message,
                        attachments=attachments,
                        surfaces=surfaces,
                        verbs=registered.verbs,
                        categories=registered.categories,
                        reduction=Reduction(
                            part=jurisdiction_slice.part(
                                surfaces, labeller, (message,), now=now, task=prompts.INTAKE
                            ),
                            fixed=own | answer_labels,
                            record=withheld.append,
                        ),
                    )
                cost = cost.add(spent)
                basis = _left_out(basis, withheld)
                notes.extend(extracted.notes)
            else:
                stage = prompts.EXTRACT
                with self._profiling.profiler.span("ingest.extract", component=Component.INGESTOR):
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
                with self._profiling.profiler.span(
                    "ingest.jurisdiction", component=Component.INGESTOR
                ):
                    answer, spent = await run_jurisdiction(
                        # The gate's reason is model text: the ask carries it as such (#447 F3).
                        with_surfaces.labelled(seen | summary_labels),
                        now=now,
                        message=message,
                        summary=summary,
                        records=extracted.records,
                        surfaces=surfaces,
                        verbs=registered.verbs,
                        categories=registered.categories,
                        reduction=Reduction(
                            part=jurisdiction_slice.part(
                                surfaces,
                                labeller,
                                (message,),
                                records=extracted.records,
                                now=now,
                                task=prompts.JURISDICTION,
                            ),
                            fixed=(own if command is None else seen)
                            | answer_labels
                            | summary_labels,
                            record=withheld.append,
                        ),
                    )
                cost = cost.add(spent)
                basis = _left_out(basis, withheld)
        except PermanentInferenceError as exc:
            if message.type != USER_REQUEST and correction_of(message) is None:
                failed = skipped(
                    f"{stage}: {exc}", basis=basis, cost=cost, refusal=_refusal_of(exc)
                )
                # A digest verdict still counts against the event's patterns (ADR-0042).
                return replace(failed, gate=seen_gate) if seen_gate is not None else failed
            # Rules 2 and 18 (spec §14): a user request surfaces, and a correction naming its
            # statement applies, even when the model stage failed for good; the deterministic
            # rule runs alone and the failure stays on record.
            failure = f"{stage}: {exc}"
            what = "request surfaces" if message.type == USER_REQUEST else "correction applies"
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
                notes=[f"failed {failure}; the {what} by the core rule", *notes],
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
        proposal = await runner.finish(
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
        return replace(proposal, gate=seen_gate) if seen_gate is not None else proposal

    async def prepare(
        self, space: str, message: Message, *, decision_id: str
    ) -> Prepared | SurfaceProposal:
        """An app event's gate and extract, run before the ingest lock (#859).

        The gate sees the surfaces as they are now (spec §6 already lets gate run ahead);
        extract never sees them. Returns a final :class:`SurfaceProposal` exactly where
        ``ingest`` returns one — the gate calling the event noise, or a stage failing for
        good — else the :class:`Prepared` that :meth:`judge` asks jurisdiction over. A
        transient failure propagates for the lane to retry. Only the facade's burst-eligible
        events come here: a plain app event on the ``else`` branch, no outcome, no user event,
        no checkpoint to resume, the fast setting off.
        """
        with self._profiling.profiler.span("ingest.prepare", component=Component.INGESTOR):
            return await self._prepare(space, message, decision_id=decision_id)

    async def _prepare(
        self, space: str, message: Message, *, decision_id: str
    ) -> Prepared | SurfaceProposal:
        """The gate and extract of one event, inside its ``ingest.prepare`` span."""
        runner = self._runner
        registered = await runner.snapshot()
        surfaces = await runner.surfaces(space, registered)
        now = runner.clock()
        attachments = prompts.message_attachments(message)
        basis: tuple[BasisRef, ...] = (BasisRef("event", message.id),)
        cost = Cost()
        notes: list[str] = []
        gate: GateCheckpoint | None = None
        labeller = await runner.labeller(space)
        sources = (await source_for(runner.state, space, message),)
        own = labeller.sensitivity(sources)
        answers = await runner.work_answers(space)
        answer_labels = labeller.sensitivity(answers)
        seen = own | await runner.surface_labels(space, labeller, surfaces, answers)
        withheld: list[Withheld] = []
        gate_sent: list[frozenset[str]] = []
        # What the gate's reason rests on: the whole ask, unless a retry narrowed it (#447 F2).
        summary_labels: frozenset[str] = frozenset()
        stage = prompts.GATE
        try:
            if message.source.app == PPMA_APP:
                # Rule 1 keeps a PPMA-sourced event from the gate, as ``skip_gate`` does today.
                offered = list(registered.categories.values())
                summary = event_summary(message)
                summary_labels = own
            else:
                rows, filtered = await runner.filter_rows(space)
                with self._profiling.profiler.span("ingest.gate", component=Component.INGESTOR):
                    gated, spent = await run_gate(
                        runner.asks.labelled(seen | labeller.sensitivity(filtered)),
                        now=now,
                        message=message,
                        attachments=attachments,
                        reduction=Reduction(
                            part=gate_slice.part(surfaces, labeller, message),
                            fixed=own | labeller.sensitivity(filtered) | answer_labels,
                            record=withheld.append,
                            sent=gate_sent.append,
                        ),
                        categories=registered.categories,
                        filters=rows,
                        # The event this question is about: the command outcome that event
                        # later settles joins this question's shadow by that name, never by the
                        # question's own content (#160).
                        correlation=message.id,
                    )
                cost = cost.add(spent)
                basis = _left_out(basis, withheld)
                summary_labels = (
                    gate_sent[-1] if gate_sent else seen | labeller.sensitivity(filtered)
                )
                if gated.unknown:
                    notes.append("gate named unknown categories: " + ", ".join(gated.unknown))
                gate = checkpoint(gated, message, summary_labels)
                if gated.noise:
                    reason = f"noise: {gated.reason}"
                    noise = await runner.finish(
                        surfaces,
                        registered,
                        space=space,
                        decision_id=decision_id,
                        caused_by=message.id,
                        events=(message,),
                        summaries=(reason,),
                        basis=basis,
                        cost=cost,
                        notes=[reason, *notes],
                    )
                    return replace(noise, gate=gate)
                offered = list(gated.categories)
                summary = gated.reason
            stage = prompts.EXTRACT
            with self._profiling.profiler.span("ingest.extract", component=Component.INGESTOR):
                extracted, spent = await run_extract(
                    runner.asks.labelled(own),
                    now=now,
                    message=message,
                    attachments=attachments,
                    offered=offered,
                    categories=registered.categories,
                )
            cost = cost.add(spent)
            notes.extend(extracted.notes)
        except PermanentInferenceError as exc:
            failed = skipped(f"{stage}: {exc}", basis=basis, cost=cost, refusal=_refusal_of(exc))
            return replace(failed, gate=gate) if gate is not None else failed
        return Prepared(
            message=message,
            summary=summary,
            records=extracted.records,
            notes=tuple(notes),
            cost=cost,
            sources=sources,
            own=own,
            gate=gate,
            withheld=tuple(withheld),
            summary_labels=summary_labels,
        )

    async def judge(
        self, space: str, prepared: Sequence[Prepared], *, decision_id: str
    ) -> SurfaceProposal:
        """Jurisdiction over one or several prepared events, under the ingest lock (#859).

        One prepared event asks exactly today's ``ingest.jurisdiction`` — same task, framing,
        context and budget — and returns today's proposal, a permanent failure contained the
        same way. Two or more ask once, ``ingest.burst_jurisdiction``: both surfaces, every
        event with its gate summary, all the records indexed across the burst (each naming its
        ``event_id``), one output budget. An application acts as the event of the record it
        binds, else as the first event's; each event's ``unplaced`` items mark its own entries.
        A permanent failure of the burst ask propagates: the facade judges each member alone.
        """
        if not prepared:
            raise ValueError("a burst needs at least one prepared event")
        runner = self._runner
        registered = await runner.snapshot()
        surfaces = await runner.surfaces(space, registered)
        now = runner.clock()
        labeller = await runner.labeller(space)
        answers = await runner.work_answers(space)
        answer_labels = labeller.sensitivity(answers)
        seen = frozenset().union(*(item.own for item in prepared)) | await runner.surface_labels(
            space, labeller, surfaces, answers
        )
        # Every gate summary in the burst is model text the ask carries: stamp it as written
        # (#447 review F3).
        asks = runner.asks.labelled(
            seen | frozenset().union(*(item.summary_labels for item in prepared))
        )
        if len(prepared) == 1:
            judged = await self._judge_alone(
                asks,
                space,
                prepared[0],
                surfaces=surfaces,
                registered=registered,
                now=now,
                decision_id=decision_id,
                labeller=labeller,
                answer_labels=answer_labels,
            )
        else:
            judged = await self._judge_burst(
                asks,
                space,
                tuple(prepared),
                surfaces=surfaces,
                registered=registered,
                now=now,
                decision_id=decision_id,
                labeller=labeller,
                answer_labels=answer_labels,
            )
        # The first event's verdict rides on the proposal; the facade writes every other
        # member's own on its progress record (ADR-0042).
        first = prepared[0].gate
        return replace(judged, gate=first) if first is not None else judged

    async def _judge_alone(
        self,
        asks: Asks,
        space: str,
        item: Prepared,
        *,
        surfaces: Surfaces,
        registered: Registered,
        now: datetime,
        decision_id: str,
        labeller: Labeller,
        answer_labels: frozenset[str],
    ) -> SurfaceProposal:
        """Today's single-event jurisdiction over one prepared event (#859)."""
        message = item.message
        withheld: list[Withheld] = []
        basis = (
            BasisRef("event", message.id),
            *(entry.basis() for entry in item.withheld),
        )
        try:
            with self._profiling.profiler.span("ingest.jurisdiction", component=Component.INGESTOR):
                answer, spent = await run_jurisdiction(
                    asks,
                    now=now,
                    message=message,
                    summary=item.summary,
                    records=item.records,
                    surfaces=surfaces,
                    verbs=registered.verbs,
                    categories=registered.categories,
                    reduction=Reduction(
                        part=jurisdiction_slice.part(
                            surfaces,
                            labeller,
                            (message,),
                            records=item.records,
                            now=now,
                            task=prompts.JURISDICTION,
                        ),
                        fixed=item.own | answer_labels | item.summary_labels,
                        record=withheld.append,
                    ),
                )
            basis = _left_out(basis, withheld)
        except PermanentInferenceError as exc:
            return skipped(
                f"{prompts.JURISDICTION}: {exc}",
                basis=basis,
                cost=item.cost,
                refusal=_refusal_of(exc),
            )
        cost = item.cost.add(spent)
        notes = [
            *item.notes,
            *(f"deviation: {line}" for line in answer.deviations),
            *(f"unplaced: {line}" for line in answer.unplaced),
        ]
        actor = actor_for(message, at=now, sources=item.sources)
        pending = tuple(Pending(actor, application, item.records) for application in answer.apply)
        said = "; ".join(record.text for record in item.records if record.text.strip())
        presupposes = tuple(line.strip() for line in answer.unplaced if line.strip())
        unplaced = (
            UnplacedEvent(message, actor, presupposes, said or item.summary)
            if presupposes
            else None
        )
        return await self._runner.finish(
            surfaces,
            registered,
            space=space,
            decision_id=decision_id,
            caused_by=message.id,
            events=(message,),
            summaries=(item.summary,),
            pending=pending,
            basis=basis,
            cost=cost,
            notes=notes,
            unplaced=unplaced,
        )

    async def _judge_burst(
        self,
        asks: Asks,
        space: str,
        items: tuple[Prepared, ...],
        *,
        surfaces: Surfaces,
        registered: Registered,
        now: datetime,
        decision_id: str,
        labeller: Labeller,
        answer_labels: frozenset[str],
    ) -> SurfaceProposal:
        """One ``ingest.burst_jurisdiction`` ask over every prepared event of the burst (#859)."""
        runner = self._runner
        messages = tuple(item.message for item in items)
        records: list[ExtractRecord] = []
        for item in items:
            records.extend(
                record.model_copy(update={"event_id": item.message.id}) for record in item.records
            )
        withheld: list[Withheld] = []
        with self._profiling.profiler.span(
            "ingest.burst_jurisdiction", component=Component.INGESTOR
        ):
            answer, spent = await run_burst_jurisdiction(
                asks,
                now=now,
                messages=messages,
                summaries=tuple(item.summary for item in items),
                records=records,
                surfaces=surfaces,
                verbs=registered.verbs,
                categories=registered.categories,
                reduction=Reduction(
                    part=jurisdiction_slice.part(
                        surfaces,
                        labeller,
                        messages,
                        records=records,
                        now=now,
                        task=prompts.BURST_JURISDICTION,
                    ),
                    fixed=frozenset().union(*(item.own | item.summary_labels for item in items))
                    | answer_labels,
                    record=withheld.append,
                ),
            )
        cost = spent
        for item in items:
            cost = cost.add(item.cost)
        by_id = {item.message.id: item for item in items}
        first = actor_for(items[0].message, at=now, sources=items[0].sources)
        pending: list[Pending] = []
        for application in answer.apply:
            bound = batch.bound_record(registered.verbs.get(application.verb), application, records)
            actor = first
            if bound is not None and bound.event_id in by_id:
                item = by_id[bound.event_id]
                actor = actor_for(item.message, at=now, sources=item.sources)
            pending.append(Pending(actor, application, tuple(records)))
        notes = [line for item in items for line in item.notes]
        notes.extend(f"deviation: {line}" for line in answer.deviations)
        notes.extend(
            f"dropped unplaced item of an event not in the burst {entry.event_id!r}"
            for entry in answer.unplaced
            if entry.event_id not in by_id
        )
        unplaced: list[UnplacedEvent] = []
        for item in items:
            presupposes = tuple(
                line.what.strip()
                for line in answer.unplaced
                if line.event_id == item.message.id and line.what.strip()
            )
            if not presupposes:
                continue
            actor = actor_for(item.message, at=now, sources=item.sources)
            said = "; ".join(record.text for record in item.records if record.text.strip())
            unplaced.append(UnplacedEvent(item.message, actor, presupposes, said or item.summary))
        return await runner.finish(
            surfaces,
            registered,
            space=space,
            decision_id=decision_id,
            caused_by=messages[0].id,
            events=messages,
            summaries=tuple(item.summary for item in items),
            pending=pending,
            basis=_left_out(
                (
                    *(BasisRef("event", message.id) for message in messages),
                    *(entry.basis() for item in items for entry in item.withheld),
                ),
                withheld,
            ),
            cost=cost,
            notes=notes,
            unplaced=tuple(unplaced),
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
        with self._profiling.profiler.span("ingest.batch", component=Component.INGESTOR):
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
        with self._profiling.profiler.span("ingest.trim", component=Component.INGESTOR):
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
