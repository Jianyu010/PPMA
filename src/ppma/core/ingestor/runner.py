"""What every Ingestor run shares: the registry snapshot, the surfaces, the finish step.

``Runner`` holds the injected pieces (state reader, ``Asks``, registry, clock, ids, threshold)
and the one step every path ends with: apply the pending verb applications on the working copy,
run rule 14 (#691: the user's newer word supersedes, one entry per thing said), the rule 2
fallback and rule 12's marking (#262), build the proposal. Each app's handle (ADR-0046) joins
the entry its report landed on right after the verbs. The holder step (ADR-0039,
``holding``) runs right after the verbs, on the run's events. ``ingestor``,
``batch`` and ``trim`` each put their stages in front of it (a trim's leftover is the Core's own
trim, ``shrink``); ``Ingestor.reapply`` runs it again
on fresh entries from a proposal's replay, with no model call.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from pydantic import ValidationError

from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring
from ppma.core import changeability
from ppma.core import filters as intake
from ppma.core.asking import Asks, Cost
from ppma.core.commander.work import answer_sources, load_work
from ppma.core.decisions import BasisRef
from ppma.core.flow.labels import Labeller, active_sources
from ppma.core.flow.load import load_labeller
from ppma.core.ingestor.applying import (
    Pending,
    UnplacedEvent,
    actor_for,
    apply_all,
    core_actor,
    mark_unplaced,
    user_request_fallback,
)
from ppma.core.ingestor.changeability import mark_unchangeable
from ppma.core.ingestor.corrections import apply_correction
from ppma.core.ingestor.handles import attach_handles, item_of
from ppma.core.ingestor.holding import apply_holding
from ppma.core.ingestor.liveness import apply_stream_liveness
from ppma.core.ingestor.prevailing import yield_to_app
from ppma.core.ingestor.proposal import Replay, SurfaceProposal, build
from ppma.core.ingestor.shrink import shrink
from ppma.core.ingestor.surfaces import Surfaces, Thresholds, load, load_open_work
from ppma.core.ingestor.user_words import merge_restatements, supersede_contradicted, user_actors
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.records import SYSTEM_SPACE, manifest_key
from ppma.core.surface.categories import Category
from ppma.core.surface.entry import Entries, EventSource
from ppma.core.surface.layout import SurfaceLayouts
from ppma.core.surface.primitives import Actor
from ppma.core.surface.verb_types import Verb
from ppma.hyper_agent.ports.ask import Agent
from ppma.storage.ports.read import StateReader
from ppma_contracts.envelope import Message
from ppma_contracts.manifest import AppManifest

NO_COST = Cost()
"""The cost of a run that asked nothing (``let_go``, ``keep``)."""


@dataclass(frozen=True)
class Registered:
    """The registry as one run read it: categories, verbs, thresholds, version refs."""

    categories: dict[str, Category]
    verbs: dict[str, Verb]
    thresholds: dict[str, float]
    versions: tuple[str, ...]


class Runner:
    """The shared machinery of one Ingestor: reads, asks, applies, builds."""

    def __init__(
        self,
        state: StateReader,
        agent: Agent,
        registry: PluginRegistry,
        *,
        clock: Callable[[], datetime],
        ids: Callable[[], str],
        threshold: float,
        size_base: int,
        layouts: SurfaceLayouts | None = None,
        profiling: ProfilingWiring = NO_PROFILING,
    ) -> None:
        self.state = state
        self.profiling = profiling
        self.asks = Asks(agent, clock=clock, profiling=profiling)
        self.registry = registry
        self.clock = clock
        self.ids = ids
        self.threshold = threshold
        self.size_base = size_base
        self.layouts = layouts

    async def snapshot(self) -> Registered:
        """The registry as it stands now (plug-ins are read fresh on every run)."""
        return Registered(
            categories=await self.registry.categories(),
            verbs=await self.registry.verbs(),
            thresholds=await self.registry.thresholds(),
            versions=await self.registry.versions(),
        )

    async def labeller(self, space: str) -> Labeller:
        """How ``space`` labels event sources now (ADR-0033): the asks are stamped with it."""
        return await load_labeller(self.state, space)

    async def may_respond(self, message: Message) -> bool:
        """Rule 12 (ADR-0032 Amendment 3, #1278): whether ``message`` may respond to something
        PPMA did. Only its app's manifest declaring the type ``responds_to_ppma: false`` says
        no; an unregistered app, an undeclared type or a manifest that does not parse may."""
        record = await self.state.get(SYSTEM_SPACE, manifest_key(message.source.app))
        if record is None or not isinstance(record.value, Mapping):
            return True  # a record that is not an object never aborts the replay (#1282 F3)
        try:
            manifest = AppManifest.model_validate(dict(record.value))
        except (ValidationError, ValueError, TypeError):
            return True
        declared = next((decl for decl in manifest.emits if decl.type == message.type), None)
        return declared is None or declared.responds_to_ppma

    async def work_answers(self, space: str) -> tuple[EventSource, ...]:
        """The sources of the answers the space's open work renders (an answering app's own
        information): read once, they count in every ask that shows the surfaces."""
        return answer_sources((await load_work(self.state, space)).values())

    async def surface_labels(
        self,
        space: str,
        labeller: Labeller,
        surfaces: Surfaces,
        answers: Sequence[EventSource] | None = None,
    ) -> frozenset[str]:
        """What both surfaces carry when an ask shows them whole: every active entry and what it
        links to, and the answers their open work renders (an answering app's own information).

        ``answers`` is ``work_answers(space)`` when the caller already read it."""
        answers = await self.work_answers(space) if answers is None else answers
        return labeller.sensitivity((*active_sources(surfaces.entries), *answers))

    async def filter_rows(self, space: str) -> tuple[list[dict[str, Any]], tuple[EventSource, ...]]:
        """The gate's ``FILTERS`` rows (ADR-0042) and the event sources they name."""
        found = await intake.load_filters(self.state, space)
        if not found:
            return [], ()
        rows = intake.gate_block_rows(
            found.values(), await intake.load_held(self.state, space), self.clock()
        )
        sources = tuple(dict.fromkeys(intake.source_of(str(row["holds"])) for row in rows))
        return rows, sources

    async def surfaces(self, space: str, registered: Registered) -> Surfaces:
        """The space's entries and open work as a working copy."""
        with self.profiling.profiler.span("ingest.surface_load", component=Component.INGESTOR):
            return await load(
                self.state,
                space,
                thresholds=registered.thresholds,
                default=self.threshold,
                size_base=self.size_base,
                layouts=self.layouts,
            )

    async def fresh_surfaces(self, space: str, registered: Registered, fresh: Entries) -> Surfaces:
        """A working copy over entries the facade re-read (``reapply``)."""
        open_work = await load_open_work(self.state, space)
        thresholds = Thresholds(registered.thresholds, self.threshold)
        return Surfaces(dict(fresh), open_work, thresholds, self.size_base)

    async def finish(
        self,
        surfaces: Surfaces,
        registered: Registered,
        *,
        space: str,
        decision_id: str,
        caused_by: str,
        events: Sequence[Message] = (),
        summaries: Sequence[str] = (),
        pending: Sequence[Pending] = (),
        fallback: tuple[Message, Actor] | None = None,
        wake_kinds: Sequence[str] = (),
        basis: Sequence[BasisRef] = (),
        cost: Cost = NO_COST,
        notes: Sequence[str] = (),
        extra_basis: Callable[[Surfaces], tuple[BasisRef, ...]] | None = None,
        may_wake: bool = True,
        unplaced: UnplacedEvent | Sequence[UnplacedEvent] | None = None,
        trim_threshold: int | None = None,
        trim_failed: Mapping[str, Any] | None = None,
        trim_waits: bool = True,
    ) -> SurfaceProposal:
        """Apply the pending applications and the fallback, then build the proposal.

        ``unplaced`` is one event or several (a burst names one per member, #859); ``None``
        and an empty sequence mean none.
        """
        replay = Replay(
            space=space,
            decision_id=decision_id,
            caused_by=caused_by,
            events=tuple(events),
            event_summaries=tuple(summaries),
            pending=tuple(pending),
            fallback=fallback,
            wake_kinds=tuple(wake_kinds),
            basis=tuple(basis),
            cost=cost,
            notes=tuple(notes),
            extra_basis=extra_basis,
            may_wake=may_wake,
            unplaced=_unplaced_of(unplaced),
            asked=surfaces.asked,
            trim_threshold=trim_threshold,
            trim_failed=trim_failed,
            trim_waits=trim_waits,
        )
        return await self.replay(replay, surfaces, registered)

    async def _newest_reports(
        self, space: str, events: Sequence[Message]
    ) -> dict[tuple[str, str], changeability.Report]:
        """The newest recorded changeability report of each item the events report (#1123)."""
        found: dict[tuple[str, str], changeability.Report] = {}
        for message in events:
            report = changeability.report_of(message)
            if report is None:
                continue
            scope = (report.app, changeability.item_key(report.item_id))
            if scope in found:
                continue
            record = await self.state.get(
                SYSTEM_SPACE, changeability.record_key(space, report.app, report.item_id)
            )
            recorded = changeability.parse(record.value) if record is not None else None
            if recorded is not None:
                found[scope] = recorded
        return found

    async def replay(
        self, replay: Replay, surfaces: Surfaces, registered: Registered
    ) -> SurfaceProposal:
        """Run a replay's applications on ``surfaces`` and build its proposal."""
        now = self.clock()
        before = frozenset(surfaces.entries)
        named = {message.id: item_of(message) for message in replay.events}
        applications = apply_all(
            surfaces.entries,
            replay.pending,
            verbs=registered.verbs,
            categories=registered.categories,
            ids=self.ids,
            items={
                event_id: (item.app, item.item_id)
                for event_id, item in named.items()
                if item is not None
            },
        )
        lines = [*replay.notes, *applications.lines()]
        # ADR-0046: each app's handle joins the entry its report landed on, from typed facts.
        lines.extend(
            attach_handles(surfaces.entries, replay.events, before, applications.applied, now=now)
        )
        # #1092: an item the app can read but not change says so on the entry it shaped.
        lines.extend(
            mark_unchangeable(
                surfaces.entries,
                replay.events,
                before,
                newest=await self._newest_reports(replay.space, replay.events),
            )
        )
        # ADR-0039: who holds a piece of work, from the events' typed facts alone.
        lines.extend(
            apply_holding(
                surfaces.entries,
                replay.events,
                lambda message: actor_for(message, at=now),
                lambda message: core_actor(message.id, at=now),
                ids=self.ids,
                now=now,
            )
        )
        # #603: a reconnect retires what a confirmed disconnect surfaced, keyed on the stream
        # state PPMA itself observed, never on the model's judgment.
        stream_lines, stream_deltas = await apply_stream_liveness(
            self.state, replay.space, replay.events, surfaces, now=now
        )
        lines.extend(stream_lines)
        for actor in user_actors([item.actor for item in replay.pending]):
            # Rule 14 (#691): the user's newer word replaces what it contradicts, once.
            lines.extend(supersede_contradicted(surfaces.entries, surfaces.before, actor))
            lines.extend(merge_restatements(surfaces.entries, surfaces.before, actor))
        actors = {item.actor.event_id: item.actor for item in replay.pending}
        changed = surfaces.changed_ids()  # rule 19's candidates: what this run stated
        for message in replay.events:
            # Rule 18 (#1032): a correction naming its statement does what it says, model or not.
            actor = actors.get(message.id) or actor_for(message, at=now)
            lines.extend(
                apply_correction(surfaces.entries, surfaces.before, message, actor, ids=self.ids)
            )
            # Rule 19 (#1143): an app's changed report takes back what the user said against it.
            lines.extend(yield_to_app(surfaces.entries, surfaces.before, actor, changed))
        if replay.fallback is not None:
            message, actor = replay.fallback
            entry = user_request_fallback(surfaces.entries, message, actor, ids=self.ids, now=now)
            if entry is not None:
                lines.append(f"rule 2: episode {entry.entry_id} holds the user's request")
        for event in replay.unplaced:
            # Rule 12 (#262): each event's own entries carry its mark, in its event's burst too.
            if not await self.may_respond(event.message):
                # ADR-0032 Amendment 3 (#1278): the app says this type never answers PPMA.
                lines.append(f"rule 12: {event.message.type} never responds to PPMA; not marked")
                continue
            marked = mark_unplaced(surfaces.entries, surfaces.before, event, ids=self.ids, now=now)
            if marked:
                held = ", ".join(entry.entry_id for entry in marked)
                lines.append(f"rule 12: {held} responds to something PPMA has no record of")
        if replay.trim_threshold is not None:
            # #835, #953: what has run its course, the Core lets go of without a model.
            actor = core_actor(replay.caused_by, at=now)
            lines.extend(shrink(surfaces, actor, now=now))
        return await build(
            self.state,
            surfaces,
            replay,
            now=now,
            rationale="; ".join(lines) if lines else "nothing changed",
            used=registered.versions,
            relied_on=applications.relied_on,
            extra_deltas=stream_deltas,
            applied=applications.applied,
        )


def _unplaced_of(
    unplaced: UnplacedEvent | Sequence[UnplacedEvent] | None,
) -> tuple[UnplacedEvent, ...]:
    """``finish``'s ``unplaced`` argument as the tuple ``Replay`` keeps (#859)."""
    if unplaced is None:
        return ()
    if isinstance(unplaced, UnplacedEvent):
        return (unplaced,)
    return tuple(unplaced)
