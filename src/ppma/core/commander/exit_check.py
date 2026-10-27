"""The exit check: one short ask when an entry's ``until`` passed (spec §9, prompts doc §6).

Context: ``NOW``, the entry with its links and open work (``ENTRY``), and ``SURFACE_EXTERNAL``:
the whole external surface when it is small, else the entry's neighbourhood without the entry
itself and without the work about it, which ``ENTRY`` already shows (``exit_slice``, #1169,
#1187).
The verdict is ``keep`` (with a new ``until``), ``act`` (a full decision follows) or ``let_go``.
A permanent failure of the ask is contained here like a failed wake: the verdict is ``keep``
for another 24 hours with ``skipped`` set, so the facade records the failure and the entry is
re-checked later (plan §9.1).
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from ppma.core.asking import Asks, Cost, now_block
from ppma.core.commander import call, exit_slice, prompts
from ppma.core.commander.answers import ExitAnswer
from ppma.core.commander.work import answer_sources
from ppma.core.decisions import BasisRef
from ppma.core.flow.labels import entry_sources
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.layout import SURFACE_EXTERNAL, SurfaceLayouts
from ppma.hyper_agent.ports.errors import TransientInferenceError
from ppma.storage.ports.read import StateReader

RECHECK = timedelta(hours=24)
"""How long a ``keep`` without a usable ``until``, or a failed check, keeps the entry."""


@dataclass(frozen=True, slots=True)
class ExitVerdict:
    """The exit check's answer: the verdict, the new ``until`` for ``keep``, the reason."""

    verdict: Literal["keep", "act", "let_go"]
    until: datetime | None
    reason: str
    basis: tuple[BasisRef, ...] = ()
    cost: Cost = field(default_factory=Cost)
    skipped: str | None = None


async def check(
    asks: Asks,
    state: StateReader,
    registry: PluginRegistry,
    space: str,
    entry_id: str,
    *,
    now: datetime,
    layouts: SurfaceLayouts | None = None,
) -> ExitVerdict:
    """Ask whether ``entry_id`` still matters; ``ValueError`` when the space has no such entry."""
    space_view = await call.view(state, registry, space)
    entry = space_view.entries.get(entry_id)
    if entry is None:
        raise ValueError(f"no entry {entry_id!r} in space {space!r}")
    whole = exit_slice.fits(space_view.external, space_view.open_work)
    # ``fits`` already rendered the whole surface, the check's biggest cost: when it does not
    # fit, the neighbourhood is picked without asking again (#1228).
    shown_entries = (
        list(space_view.external)
        if whole
        else exit_slice.slice_neighbours(entry, space_view.external, space_view.open_work)
    )
    if whole and layouts is not None:
        surface = prompts.stable_surface_block(
            space, shown_entries, space_view.open_work, layouts, now, task=prompts.EXIT_TASK
        )
    else:
        # A slice is not rendered through the stable layout: its base is keyed per task, and each
        # exit check's slice is a different entry's neighbourhood, so every ask would rebase it
        # and the provider's cache would gain nothing. The slice is small, and exit checks are
        # spread out in time, so their prefix cache is cold anyway (#1169).
        # A slice renders without the entry's own work: ``ENTRY`` shows it (#1187 F1). A whole
        # surface keeps today's bytes, stable layout and all (#677).
        work = space_view.open_work if whole else exit_slice.slice_work(entry, space_view.open_work)
        surface = prompts.surface_block(shown_entries, work)
    blocks = (
        now_block(now),
        prompts.entry_block(entry, space_view.open_work.get(entry_id, ())),
        surface,
    )
    basis: list[BasisRef] = [BasisRef("memory", entry_id)]
    basis.extend(BasisRef("plugin", ref) for ref in space_view.plugin_refs)
    try:
        shown = {entry_id, *(e.entry_id for e in shown_entries)}
        if whole and layouts is not None:
            # The stable layout's departed entries keep their old lines in the base (#1387).
            shown |= layouts.held(space, SURFACE_EXTERNAL, prompts.EXIT_TASK)
        # The entry itself is named first, so its labels still count for rule 13 though the
        # slice leaves it to ``ENTRY`` (#1187); the work about it is left to ``ENTRY`` too, and
        # its answers still count there: an answering app's own information. Only work hanging
        # on a shown entry is rendered (slice or ENTRY), so only its answers count (#1169).
        sources = (
            *entry_sources(space_view.entries, shown),
            *answer_sources(r for r in space_view.work.values() if shown.intersection(r.about)),
        )
        labels = space_view.labeller.sensitivity(sources)
        answer, raw = await asks.labelled(labels).json(
            prompts.EXIT_TASK,
            prompts.EXIT_FRAMING,
            prompts.EXIT_QUESTION,
            ExitAnswer,
            context=blocks,
            budget=prompts.EXIT_BUDGET,
            # The entry this question is about: the outcome that settles it joins its shadow by
            # the entry's own id, which is the work id a command outcome names (#160, #1770 F11).
            correlation=entry_id,
        )
    except TransientInferenceError:
        raise
    except Exception as exc:
        reason = f"exit check of {entry_id} failed: {exc}"
        return ExitVerdict(
            "keep", now + RECHECK, reason, (*basis, *Cost().refs()), Cost(), skipped=reason
        )
    cost = Cost().plus(raw)
    basis.extend(cost.refs())
    reason = answer.reason or answer.verdict
    until: datetime | None = None
    if answer.verdict == "keep":
        until = answer.until
        if until is None or until <= now:
            until = now + RECHECK
            hours = RECHECK.total_seconds() / 3600
            reason = f"{reason} (no usable until given; kept {hours:.0f} h)"
    return ExitVerdict(answer.verdict, until, reason, tuple(basis), cost)
