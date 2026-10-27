"""The exit check: one short ask when an entry's ``until`` passed (spec §9, prompts doc §6).

Context: ``NOW``, the entry with its links and open work (``ENTRY``), and ``SURFACE_EXTERNAL``:
the whole external surface when it is small, else the entry's neighbourhood without the entry
itself and without the work about it, which ``ENTRY`` already shows (``exit_slice``, #1169,
#1187).
The answer is a closed choice (#154): ``keep_*`` (which horizon to look again at), ``act`` (a full
decision follows) or ``let_go``, with ``unsure`` as the abstention (#155). A closed choice is what
makes this a System-1 ask, so the pool keeps a slot for it while a System-2 flood runs, and the
ask carries a deadline of its own: a check that could not be answered by then — the pool refused
to queue it, or the engine did not answer — is answered by the same deterministic rule, ``keep``
for another 24 hours with ``skipped`` set, so the facade records the miss and the entry is
re-checked later (plan §9.1). S1 never waits.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Literal

from ppma.core.asking import Asks, Cost, now_block
from ppma.core.commander import call, exit_slice, prompts
from ppma.core.commander.work import answer_sources
from ppma.core.decisions import BasisRef
from ppma.core.flow.labels import entry_sources
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.surface.layout import SURFACE_EXTERNAL, SurfaceLayouts
from ppma.hyper_agent.ports.ask import OptionsShape
from ppma.storage.ports.read import StateReader

RECHECK = timedelta(hours=24)
"""How long a ``keep`` with no usable horizon, an abstention, or a missed check keeps the entry."""

KEEP_FOR: dict[str, timedelta] = {
    "keep_hour": timedelta(hours=1),
    "keep_day": RECHECK,
    "keep_week": timedelta(days=7),
}
"""What each ``keep_*`` option means as a horizon; the option names carry the meaning."""

EXIT_SECONDS = 5.0
"""How long the check's System-1 ask has before the rule answers (#154).

A closed choice on one entry is a small ask, and the pool hands it a slot ahead of queued
System-2 work, so five seconds is generous for a busy engine and short enough that a stuck one
costs the entry a day rather than a lane's trigger retry. The rule's answer is safe by
construction — the entry is kept and looked at again — which is why a miss needs no retry."""


@dataclass(frozen=True, slots=True)
class ExitVerdict:
    """The exit check's answer: the verdict, the new ``until`` for ``keep``, the reason."""

    verdict: Literal["keep", "act", "let_go"]
    until: datetime | None
    reason: str
    basis: tuple[BasisRef, ...] = ()
    cost: Cost = field(default_factory=Cost)
    skipped: str | None = None


def _rule(entry_id: str, why: str, now: datetime) -> tuple[datetime, str]:
    """The deterministic answer's ``until`` and reason: keep the entry for ``RECHECK``."""
    reason = f"exit check of {entry_id} {why}; kept {RECHECK.total_seconds() / 3600:.0f} h"
    return now + RECHECK, reason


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
        chosen, raw = await asks.labelled(labels).options(
            prompts.EXIT_TASK,
            prompts.EXIT_FRAMING,
            prompts.EXIT_QUESTION,
            OptionsShape(prompts.EXIT_OPTIONS, abstain=prompts.EXIT_ABSTAIN),
            context=blocks,
            budget=prompts.EXIT_BUDGET,
            deadline=now + timedelta(seconds=EXIT_SECONDS),
            # The entry this question is about: the outcome that settles it joins its shadow by
            # the entry's own id, which is the work id a command outcome names (#160, #1770 F11).
            correlation=entry_id,
        )
    except Exception as exc:
        # A check that could not be answered — the pool refused it past its deadline (nothing was
        # sent), the engine failed, or the answer did not fit — is answered by the same rule, so a
        # System-1 miss never waits for a retry (ADR-0028 §7, #154).
        kept, reason = _rule(entry_id, f"failed: {exc}", now)
        return ExitVerdict("keep", kept, reason, (*basis, *Cost().refs()), Cost(), skipped=reason)
    cost = Cost().plus(raw)
    basis.extend(cost.refs())
    if chosen is None:
        # The engine declined (#155). That is an honest answer, not a failure: keep the entry by
        # the rule, and let the basis show the call the abstention cost.
        kept, reason = _rule(entry_id, f"said {prompts.EXIT_ABSTAIN}", now)
        return ExitVerdict("keep", kept, reason, tuple(basis), cost)
    verdict, until, reason = _verdict(chosen, now)
    return ExitVerdict(verdict, until, reason, tuple(basis), cost)


def _verdict(
    chosen: str, now: datetime
) -> tuple[Literal["keep", "act", "let_go"], datetime | None, str]:
    """The Core's reading of the chosen option: the verdict, its ``until``, the rule-written reason.

    The reason names the option: a closed answer has no free text, so the option and the horizon
    it stands for are what a reader sees for why the entry's time moved.
    """
    if chosen == "act":
        return "act", None, "needs action: act"
    if chosen == "let_go":
        return "let_go", None, "no longer matters: let_go"
    # ``keep_hour``/``keep_day``/``keep_week``; a name outside ``KEEP_FOR`` still keeps the entry
    # for the usual recheck rather than retire it on a value the Core cannot read.
    return "keep", now + KEEP_FOR.get(chosen, RECHECK), f"still matters: {chosen}"
