"""The call: everything one ``command.decide`` ask reads, gathered from state (plan §8).

``gather`` reads the space's entries, open work, plans, the manifests, the plug-ins (usage,
guide, thresholds, versions) and assembles the task's context blocks. At the Core ask
boundary, stable ``TOOLS`` and ``GUIDE`` move first, then the external surface, the
wake and open work, and ``NOW`` last (#783). The same
loaders serve the exit check. Reads only, through ``StateReader``.
"""

import logging
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from pydantic import ValidationError

from ppma.core import changeability
from ppma.core.asking import Withheld, now_block
from ppma.core.commander import decide_slice, failures, filter_ops, mission_ops, prompts
from ppma.core.commander.asked import PastAsk, past_asks, recent
from ppma.core.commander.failures import PastOutcome
from ppma.core.commander.holding import TAKE_OPEN_PREFIX
from ppma.core.commander.plan_ops import load_plans
from ppma.core.commander.plans import Plan
from ppma.core.commander.tools import load_manifests, render_tools
from ppma.core.commander.wakes import WokeBy
from ppma.core.commander.work import (
    WORK_PREFIX,
    WorkRecord,
    answer_sources,
    open_work_items,
    parse_all,
)
from ppma.core.flow import state as flow_state
from ppma.core.flow.labels import (
    Labeller,
    entry_labels,
    entry_sources,
    kept_labels,
    permitted,
    withheld_of,
)
from ppma.core.ingestor.changeability import apply_newest
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.proactivity import DEFAULT as BALANCED
from ppma.core.proactivity import Level
from ppma.core.proactivity import load as load_proactivity
from ppma.core.records import STREAMS_PREFIX, SYSTEM_SPACE
from ppma.core.retrieval.types import ReadCoverage
from ppma.core.surface.entry import Entry, EventSource
from ppma.core.surface.layout import SurfaceLayouts
from ppma.core.surface.render import OpenWorkItem, estimate_tokens, split
from ppma.hyper_agent.ports.ask import ContextBlock
from ppma.storage.ports.read import StateReader, StateRecord
from ppma_contracts.manifest import AppManifest
from ppma_contracts.standard import COMMAND_OUTCOME

logger = logging.getLogger(__name__)

ENTRIES_PREFIX = "surface/entries/"
"""Prefix of every entry record in a space."""


def entry_key(entry_id: str) -> str:
    """``surface/entries/<entry_id>``."""
    return f"{ENTRIES_PREFIX}{entry_id}"


def parse_entries(records: Iterable[StateRecord]) -> dict[str, Entry]:
    """The entries among ``records`` (active and retired), by id; a bad record is skipped."""
    found: dict[str, Entry] = {}
    for record in records:
        try:
            entry = Entry.model_validate(record.value)
        except ValidationError as exc:
            logger.warning("Entry record %r does not parse; skipped: %s", record.key, exc)
            continue
        found[entry.entry_id] = entry
    return found


async def load_entries(state: StateReader, space: str) -> dict[str, Entry]:
    """Every entry of ``space``, by id."""
    return parse_entries(await state.list(space, prefix=ENTRIES_PREFIX))


@dataclass(frozen=True, slots=True)
class SpaceView:
    """What the Commander reads of one space before it asks."""

    space: str
    entries: dict[str, Entry]
    external: tuple[Entry, ...]
    open_work: dict[str, list[OpenWorkItem]]
    work: dict[str, WorkRecord]
    plans: dict[str, Plan]
    manifests: dict[str, AppManifest]
    usage: dict[str, str]
    guide: str
    plugin_refs: tuple[str, ...]
    flow: flow_state.FlowState = field(default_factory=flow_state.FlowState)
    """The space's clearances, the owner's labels and the pending flows (ADR-0033)."""
    streams: dict[str, str] | None = None
    """Per app, the latest stream state PPMA saw in this space (``ok``/``disconnected``; #609);
    ``None`` when the stream records were not read, so TOOLS marks no app."""
    asked: tuple[PastAsk, ...] = ()
    """Every finished ``ui.ask`` of the space, newest first (#690); ``recent`` picks the window."""
    outcomes: tuple[PastOutcome, ...] = ()
    """Every finished command and dispatch of the space that ended as issued or badly, newest
    first (#1046); ``failures.recent`` picks the window."""
    take_open: dict[str, bool] = field(default_factory=dict)
    """Per app, the owner's pinned ``take_open`` (ADR-0039 point 7); unpinned apps default."""
    proactivity: Level = BALANCED
    """The owner's proactivity dial (#820): the decide framing's level line and the ask cap."""

    event_sources: tuple[EventSource, ...] = ()
    waking_requests: tuple[str, ...] = ()
    """The ids of the ``user.request`` events among those that woke the Commander (#1695): the
    original request is shown on its wake (#1606), so its id resolves as a premise and as an
    ``about`` even when intake kept a fact from it and no entry or work record holds it."""
    missions: mission_ops.MissionView = field(default_factory=mission_ops.MissionView)
    filters: filter_ops.FilterView = field(default_factory=filter_ops.FilterView)
    """The space's intake filters and noise patterns (ADR-0042)."""

    @property
    def labeller(self) -> Labeller:
        """Resolves event sources to labels from the manifests and the owner's labels."""
        return Labeller(self.manifests, self.flow.owner_labels())

    def active_plans(self) -> dict[str, Plan]:
        """The plans whose steps may still run."""
        return {plan_id: plan for plan_id, plan in self.plans.items() if plan.active}


def plan_items(plans: Iterable[Plan]) -> dict[str, list[OpenWorkItem]]:
    """Per entry id, the active plans hanging on it as open work items."""
    by_entry: dict[str, list[OpenWorkItem]] = {}
    for plan in plans:
        if not plan.active:
            continue
        item = OpenWorkItem(
            kind="plan",
            id=plan.plan_id,
            title=f"plan v{plan.version}: {len(plan.steps)} step(s)",
            status=plan.status,
            since=plan.installed_at,
        )
        for entry_id in plan.about:
            by_entry.setdefault(entry_id, []).append(item)
    return by_entry


async def view(
    state: StateReader, registry: PluginRegistry, space: str, *, missions_enabled: bool = False
) -> SpaceView:
    """Read the space and the plug-ins: entries split by the thresholds, work, plans, tools.

    Entries read as the newest changeability report recorded for their item, however far
    intake lags behind (#1123); intake commits that when it reaches the report.
    """
    entries = await load_entries(state, space)
    apply_newest(entries, await newest_reports(state, space))
    every = parse_all(await state.list(space, prefix=WORK_PREFIX))
    work = {work_id: record for work_id, record in every.items() if record.open}
    plans = await load_plans(state, space)
    thresholds = await registry.thresholds()
    open_work = open_work_items(work, plan_items(plans.values()))
    external, _ = split(entries.values(), thresholds, open_work)
    return SpaceView(
        space=space,
        entries=entries,
        external=tuple(external),
        open_work=open_work,
        work=work,
        plans=plans,
        manifests=await load_manifests(state),
        usage=await registry.usage(),
        guide=await registry.guide(),
        plugin_refs=await registry.versions(),
        flow=await flow_state.load(state, space),
        streams={
            row.key.removeprefix(STREAMS_PREFIX): str(row.value.get("state"))
            for row in await state.list(space, prefix=STREAMS_PREFIX)
        },
        asked=past_asks(every.values()),
        outcomes=failures.past_outcomes(every.values()),
        take_open=await load_take_open(state, space),
        proactivity=await load_proactivity(state, space),
        filters=await filter_ops.load(state, space),
        missions=await mission_ops.load(state, space, enabled=missions_enabled),
    )


async def newest_reports(state: StateReader, space: str) -> list[changeability.Report]:
    """The newest changeability report per item of ``space`` (``ppma.core.changeability``)."""
    rows = await state.list(SYSTEM_SPACE, prefix=changeability.space_prefix(space))
    return [report for row in rows if (report := changeability.parse(row.value)) is not None]


async def load_take_open(state: StateReader, space: str) -> dict[str, bool]:
    """The owner's pinned ``take_open`` per app of ``space`` (ADR-0039 point 7)."""
    return {
        row.key.removeprefix(TAKE_OPEN_PREFIX): bool(row.value.get("take_open"))
        for row in await state.list(space, prefix=TAKE_OPEN_PREFIX)
    }


@dataclass(frozen=True, slots=True)
class SurfacePart:
    """The decide ask's surface as a part the Core can show with less (#447).

    ``blocks`` is what the ask carries now (the objects :func:`decide_blocks` spliced in, so a
    retry can swap exactly that run), ``labels`` what the surface adds to the ask's stamp, and
    ``less`` re-renders it from the entries whose provenance the engine's trust permits.
    """

    blocks: tuple[ContextBlock, ...]
    labels: frozenset[str]
    render: Callable[[frozenset[str]], tuple[tuple[ContextBlock, ...], frozenset[str], Withheld]]
    sliced: bool = False
    """The blocks are one part of a larger surface (#1244): the ask is told so, and a retry picks
    the part again from the permitted entries rather than rendering the whole surface. False for
    a surface decide reads whole — through the stable layout when the Core has one (#677), plain
    otherwise (#1114)."""
    shown: frozenset[str] = frozenset()
    """The entries the blocks carry, by id: the ask's stamp covers those, not every external entry
    the surface holds but the blocks do not (#1244, review F1)."""
    coverage: ReadCoverage | None = None
    """What this part put in front of the model, when it can say so (#1767, handoff §6.1).

    A whole or sliced surface renders the entries it carries in full and does not build a
    coverage; a menu reading does, because a menu line is a pointer and must never be read as
    having read the entry. ``None`` therefore means "nothing to declare", and a caller that
    validates a proposal against the read set treats it as no evidence rather than as full
    coverage."""

    def less(
        self, allowed: frozenset[str]
    ) -> tuple[tuple[ContextBlock, ...], frozenset[str], Withheld]:
        """The blocks from the permitted entries, their labels and what it left out."""
        return self.render(allowed)


class SurfaceRead(Protocol):
    """What a decide ask reads as its surface: the whole surface, a part of it, or a menu (#1767).

    ``SurfacePart`` renders the external surface or one slice of it (#1244); ``reading.Reading``
    renders a bounded menu plus the entries it expanded. Both carry the four things a decide ask
    needs — the blocks to splice, the labels to stamp, whether the model must be told it sees a
    part, and the entries the blocks cover — so the ask, its stamp and its one retry with less are
    written once (``asking.Reducible``). Declared read-only, as ``Reducible`` is, so a frozen
    dataclass is a valid implementation.
    """

    @property
    def blocks(self) -> tuple[ContextBlock, ...]:
        """The blocks the ask carries now, where the decide context places them."""
        ...

    @property
    def labels(self) -> frozenset[str]:
        """The labels ``blocks`` add to the ask's stamp."""
        ...

    @property
    def sliced(self) -> bool:
        """Whether the blocks are one part of a larger surface (#1114, #1244)."""
        ...

    @property
    def shown(self) -> frozenset[str]:
        """The entries ``blocks`` carry, by id: what the ask's stamp covers."""
        ...

    @property
    def coverage(self) -> ReadCoverage | None:
        """What this read put in front of the model, or ``None`` when it cannot say (#1767)."""
        ...

    def less(
        self, allowed: frozenset[str]
    ) -> tuple[tuple[ContextBlock, ...], frozenset[str], Withheld]:
        """The blocks from the permitted entries, and what it left out."""
        ...


def _surface_blocks(
    space_view: SpaceView, *, now: datetime, layouts: SurfaceLayouts | None
) -> tuple[tuple[ContextBlock, ...], bool]:
    """The decide ask's surface block, and whether it is the stable layout's (#677) or plain.

    The plain rendering leaves each entry's open work as a pointer: ``OPEN_WORK`` carries every
    answer once (#2296). The stable layout keeps the answer-bearing line it was built on: its
    rebase rule and the labels its departed lines keep are built on it. So its size is measured
    here, on the text it would send, and a stable block past ``DECIDE_SLICE_TOKENS`` falls back to
    the pointer rendering: ``surface_part`` measured the pointer surface, which is smaller, so
    gating on that alone would let one answer fanned out over hundreds of entries through (#2296
    review F1). The flag is false on that fallback, because the ask then holds none of the base's
    departed lines and must not be stamped for them.
    """
    if layouts is not None:
        stable = prompts.stable_surface_block(
            space_view.space,
            space_view.external,
            space_view.open_work,
            layouts,
            now,
            task=prompts.DECIDE_TASK,
        )
        if estimate_tokens(stable.content) <= decide_slice.DECIDE_SLICE_TOKENS:
            return (stable,), True
    return (prompts.surface_block(space_view.external, space_view.open_work, answers=False),), False


def surface_part(
    space_view: SpaceView,
    woke_by: WokeBy,
    *,
    now: datetime,
    layouts: SurfaceLayouts | None = None,
) -> SurfacePart | None:
    """The decide ask's surface, sliced to what the wake is about when the surface is large
    (#1244), else whole and reducible when it can be (#447), else ``None`` where it cannot.

    A surface within ``decide_slice.DECIDE_SLICE_TOKENS`` is read whole. Without a layout registry
    that whole surface is still a plain rendering of the entries, so a refused ask is retried from
    the permitted ones; with one, the stable, append-only layout (#677) is not a rendering of a
    subset of entries — its base and changes log were built for what a differently cleared ask
    saw — so a refused ask stays refused. Past the budget the stable layout is not used at all: a
    part that differs per wake has no base the next ask could share, and it is the slice, not the
    cache, that keeps decide out of the long-context tier (#1244). Open work stays in a reduced
    surface either way: its answers are the ask's fixed material, and a refusal over them is
    never reduced away.
    """
    plain = prompts.surface_block(space_view.external, space_view.open_work, answers=False)
    # Measured on the block the ask would carry, which is then carried as it is: the budget is
    # about that block, and rendering the whole surface a second time to learn its size is a
    # cost every wake would pay (#1244, review F4).
    measured = estimate_tokens(plain.content)
    if measured > decide_slice.DECIDE_SLICE_TOKENS:
        sliced = decide_slice.part(
            space_view.external,
            space_view.open_work,
            space_view.labeller,
            woke_by,
            event_apps=decide_slice.apps(woke_by, space_view.event_sources),
            now=now,
            size=measured,
        )
        return SurfacePart(
            sliced.blocks,
            sliced.labels,
            sliced.less,
            sliced=sliced.sliced,
            shown=sliced.shown,
        )
    if layouts is not None:
        return None
    shown = tuple(entry.entry_id for entry in space_view.external)
    labels = space_view.labeller.sensitivity(entry_sources(space_view.entries, shown))
    # Worked out on the first ``less`` only: an ask no engine refused pays nothing (review F5).
    found: dict[str, frozenset[str]] = {}

    def every() -> dict[str, frozenset[str]]:
        if not found:
            found.update(entry_labels(space_view.entries, space_view.labeller))
        return found

    def less(
        allowed: frozenset[str],
    ) -> tuple[tuple[ContextBlock, ...], frozenset[str], Withheld]:
        kept = permitted({entry_id: every()[entry_id] for entry_id in shown}, allowed)
        external = [entry for entry in space_view.external if entry.entry_id in kept]
        return (
            (prompts.surface_block(external, space_view.open_work, answers=False),),
            kept_labels(kept),
            withheld_of(shown, every(), kept),
        )

    return SurfacePart((plain,), labels, less, shown=frozenset(shown))


def decide_blocks(
    space_view: SpaceView,
    woke_by: WokeBy,
    *,
    now: datetime,
    fast: bool = False,
    layouts: SurfaceLayouts | None = None,
    part: SurfaceRead | None = None,
    surface: tuple[ContextBlock, ...] | None = None,
) -> tuple[ContextBlock, ...]:
    """The ``command.decide`` context in the prompts doc's order.

    ``fast`` renders the early wake's restricted ``TOOLS`` block (#405 §4): the ask offers only
    what the Core would let the early wake issue. ``layouts``, when wired, renders the surface
    through the stable, append-only layout (#677). ``part`` is the surface as
    :func:`surface_part` rendered it, or as ``reading.reading`` rendered a menu reading (#1767),
    so a retried ask can swap exactly those blocks (#447). ``surface`` is the block
    :func:`_surface_blocks` already rendered, for a caller that also needs to know whether it is
    the stable layout's; otherwise it is rendered here.
    """
    if part is not None:
        shown = part.blocks
    else:
        shown = (
            surface
            if surface is not None
            else _surface_blocks(space_view, now=now, layouts=layouts)[0]
        )
    blocks = [
        now_block(now),
        *shown,
        prompts.woke_by_block(
            woke_by,
            entries=space_view.entries,
            work=space_view.work,
            plans=space_view.plans,
        ),
        prompts.open_work_block(space_view.work, space_view.active_plans()),
    ]
    asked = recent(space_view.asked, now)
    if asked:
        blocks.append(prompts.asked_block(asked))
    recent_failures = failures.recent_failures(space_view.outcomes, now)
    if recent_failures:
        blocks.append(prompts.failures_block(recent_failures))
    blocks += [
        prompts.tools_block(
            render_tools(
                space_view.manifests,
                space_view.usage,
                space_view.streams,
                fast=fast,
                space=space_view.space,
            )
        ),
    ]
    if space_view.guide:
        blocks.append(prompts.guide_block(space_view.guide))
    if space_view.filters.shown and not fast:
        # ADR-0042: only a space with filters or noise patterns reads these (and the framing's
        # filter line), so every other ask is unchanged.
        blocks.append(prompts.filters_block(filter_ops.render_filters(space_view.filters)))
        if space_view.filters.candidates():
            blocks.append(prompts.noise_block(filter_ops.render_patterns(space_view.filters)))
    if space_view.missions.enabled and not fast:
        blocks.append(space_view.missions.block())
    return tuple(blocks)


def decide_labels(
    space_view: SpaceView,
    woke_by: WokeBy,
    *,
    now: datetime | None = None,
    fast: bool = False,
    external: bool = True,
    held: Iterable[str] = (),
    carried: Iterable[str] | None = None,
) -> frozenset[str]:
    """What a ``command.decide`` ask carries (ADR-0033): the external surface, the entries the
    wake names, the entries the open work and the recent asks and failures (``now`` given) hang
    on, and the answers on that work (an answered command's app replied with its own
    information). ``held`` names what the stable layout still carries with the surface, departed
    entries included (#1387), so their old lines stay covered.

    ``carried`` is the entries the surface block shows when it carries only a part of the surface
    (#1244): the stamp covers those, not every external entry, so a space holding one entry the
    engine lacks clearance for does not cost every wake a refusal and a retry over a part that
    never held it. ``None`` is the whole external surface.

    ``external=False`` leaves the surface out: that is the ask's fixed material, what a retry
    with less surface still carries (#447, ``Reduction.fixed``)."""
    refs = [entry.entry_id for entry in space_view.external] if external else []
    if carried is not None and external:
        refs = list(carried)
    if external:
        refs.extend(held)
    refs.extend((*woke_by.plain_refs, *woke_by.newly_unplaced))
    refs.extend(entry_id for record in space_view.work.values() for entry_id in record.about)
    shown_failures: tuple[PastOutcome, ...] = ()
    if now is not None:
        refs.extend(entry_id for ask in recent(space_view.asked, now) for entry_id in ask.about)
        shown_failures = failures.recent_failures(space_view.outcomes, now)
        refs.extend(entry_id for failure in shown_failures for entry_id in failure.about)
    shown = [ref for ref in dict.fromkeys(refs) if ref in space_view.entries]
    sources = (
        *entry_sources(space_view.entries, shown),
        *answer_sources(space_view.work.values(), about=woke_by.plain_refs),
        *space_view.event_sources,
        # A listed failure's reason is the answering app's own words about its own tool (a
        # settled record's answer, which answer_sources no longer counts), so the app counts
        # as a source of this ask (#1046).
        *(
            EventSource(app=failure.app, type=COMMAND_OUTCOME)
            for failure in shown_failures
            if failure.app
        ),
        # The filter blocks name senders, lists and labels of those apps' events (ADR-0042).
        # Only when the blocks are shown: an early (fast) ask never shows them.
        *(space_view.filters.sources() if space_view.filters.shown and not fast else ()),
    )
    return space_view.labeller.sensitivity(sources) | (
        space_view.missions.labels if not fast else frozenset()
    )
