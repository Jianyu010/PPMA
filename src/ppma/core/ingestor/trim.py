"""The trimming pass (spec §10, plan §7 M10): bring an oversize surface down with the verbs.

``ingest.trim`` asks over the surfaces, the verbs and the size; the answered verb applications
are applied as the Core actor (it may retire any situation and move its ``until``, never change
what the user or an app stated: plan §12 deviation 2). The proposal's basis records the size
before and after (``BasisRef("size", ...)``).

The rules run first (#1279): ``shrink`` lets go of what has run its course without a model, so the
asks see a smaller surface, and a surface that now loads at or under the trigger gets no model ask
— whether the rules brought it there or it was already there (F5). Only then is the surface, if
still over the trigger, shown whole (within
``TRIM_SLICE_TOKENS``) or cut into slices (``trim_slices``, #953: the surface has no size limit,
one ask does), each slice getting its own ask, at most ``TRIM_CONCURRENCY`` at a time; every
answer is applied to the one working copy. A slice whose ask fails is noted and the others still
apply. Whatever the asks did, the Core then lets go of what their answers freed too (``shrink``,
#835). The pass is skipped only when every ask failed and nothing changed. The whole pass has
``TRIM_PASS_SECONDS``, since it holds the space's ingest lock (#1148 F1): each ask gets what is
left, and a slice not asked in time fails.

A trim aims for half its trigger (``size.aim_of``, #1279), a target every ask is told. Only a trim
whose every ask answered records the size it left, which moves the next trigger (#953); a pass
that could not reach its aim records a retry time like a failure, so it does not run every
commit. A trim with a failed ask records the last complete trim's result unchanged and a retry
time instead (``size.failed_record``, #1148), so failures never ratchet the trigger up.
"""

import asyncio
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime

from ppma.core.asking import Cost
from ppma.core.decisions import BasisRef, Delta
from ppma.core.flow.labels import Labeller, entry_sources, sorted_sources
from ppma.core.ingestor import prompts, trim_slices
from ppma.core.ingestor.answers import JurisdictionAnswer
from ppma.core.ingestor.applying import Pending, core_actor
from ppma.core.ingestor.jurisdiction import run_trim
from ppma.core.ingestor.proposal import SurfaceProposal, skipped
from ppma.core.ingestor.runner import Registered, Runner
from ppma.core.ingestor.shrink import shrink
from ppma.core.ingestor.surfaces import Surfaces
from ppma.core.ingestor.trim_slices import TRIM_CONCURRENCY, TRIM_SLICE_TOKENS, slice_ids
from ppma.core.surface.entry import EventSource
from ppma.core.surface.render import on_surface
from ppma.core.surface.size import SIZE_KEY, aim_of, failed_record, resume_slice
from ppma.hyper_agent.ports.errors import InferenceError


@dataclass(frozen=True)
class _Asked:
    """One trim ask's outcome: what it saw, its answer (empty when it failed) and its cost."""

    ids: tuple[str, ...]
    answer: JurisdictionAnswer
    cost: Cost
    failed: str | None
    part: int = 0
    """The slice's part number (0 for a whole-surface ask)."""
    unasked: int | None = None
    """The slice's part number when the pass ran out of time before asking it (#1158 F2)."""


def trim_trigger(decision_id: str) -> str:
    """``trim:<decision_id>``: the trigger ref when the facade names none."""
    return f"trim:{decision_id}"


async def trim(
    runner: Runner,
    space: str,
    *,
    measured: int,
    threshold: int,
    decision_id: str,
    caused_by: str | None = None,
) -> SurfaceProposal:
    """The trimming pass; ``caused_by`` is the ``ppma.surface_oversize`` event id when known."""
    registered = await runner.snapshot()
    surfaces = await runner.surfaces(space, registered)
    now = runner.clock()
    trigger = caused_by or trim_trigger(decision_id)
    labeller = await runner.labeller(space)
    answers = await runner.work_answers(space)
    previous = await runner.state.get(space, SIZE_KEY)
    last = previous.value if previous is not None else None

    def size_basis(after: Surfaces) -> tuple[BasisRef, ...]:
        return (BasisRef("size", f"before={measured} after={after.size()} threshold={threshold}"),)

    # #1279: deterministic rules first. It retires what has run its course without a model, so
    # the asks see a smaller surface; when it alone brings the surface under the trigger, the
    # pass asks nothing at all. Measured again after the rules, so an ask is told the size of the
    # surface it is shown, not the size measured before the rules let anything go.
    rules = shrink(surfaces, core_actor(trigger, at=now), now=now)
    current = surfaces.size()
    # #1279 F5: keyed on the size, not on the rules. A surface that loads at or under the trigger
    # (a stale `measured`, a pass replayed after the surface shrank) needs no model ask even when
    # the rules found nothing to let go.
    if current <= threshold:
        brought = (
            f"the rules brought the surface under the {threshold} trigger"
            if rules
            else f"the surface loads at {current}, under the {threshold} trigger"
        )
        head = (
            f"trim: {measured} tokens over the {threshold} threshold"
            if measured > threshold
            else f"trim: {measured} tokens, not over the {threshold} threshold"
        )
        return await runner.finish(
            surfaces,
            registered,
            space=space,
            decision_id=decision_id,
            caused_by=trigger,
            cost=Cost(),
            notes=[head, *rules, f"trim: {brought}; no model ask"],
            extra_basis=size_basis,
            trim_threshold=threshold,
            # #1279 F4: the rules did shrink it, for free. Keep the aim (so the trigger cannot
            # ratchet up) but no retry time: the cheap rules must not throttle themselves.
            trim_waits=False,
        )

    aim = aim_of(threshold)
    asker = _Asker(runner, space, labeller, answers, surfaces, registered, now, current, aim)
    asked, resume = await asker.all(resume_slice(last))
    cost = Cost()
    for item in asked:
        cost = cost.add(item.cost)
    failures = [item.failed for item in asked if item.failed is not None]
    # Each ask's changes carry the sources of what that ask saw (ADR-0033).
    pending = [
        Pending(
            core_actor(trigger, at=now, sources=sorted_sources(surfaces.entries, item.ids)), a, ()
        )
        for item in asked
        for a in item.answer.apply
    ]
    deviations = [line for item in asked for line in item.answer.deviations]
    # #1158 F2: a pass that ran out of time starts its retry at the first slice it never asked.
    failed = failed_record(last, now, resume=resume) if failures else None

    proposal = await runner.finish(
        surfaces,
        registered,
        space=space,
        decision_id=decision_id,
        caused_by=trigger,
        pending=pending,
        cost=cost,
        notes=[
            f"trim: {measured} tokens over the {threshold} threshold",
            *rules,
            *failures,
            *(f"deviation: {line}" for line in deviations),
        ],
        extra_basis=size_basis,
        trim_threshold=threshold,
        trim_failed=failed,
    )
    # A pass with no ask (the rules were enough) is never "every ask failed".
    if asked and len(failures) == len(asked) and not proposal.changed:
        # A skipped proposal commits none of its deltas: the facade records this one beside the
        # failure, so the trigger stays and the retry starts where this pass stopped (#1158 F2).
        return replace(
            skipped(
                "; ".join(failures),
                basis=(BasisRef("size", f"before={measured} threshold={threshold}"),),
                cost=cost,
            ),
            deltas=(Delta(SIZE_KEY, failed_record(last, now, resume=resume)),),
        )
    return proposal


@dataclass(frozen=True)
class _Asker:
    """What every ask of one trim shares: the run, the space's labels, the whole working copy."""

    runner: Runner
    space: str
    labeller: Labeller
    answers: tuple[EventSource, ...]
    """The open work's answer sources, read once for every ask of the trim."""
    surfaces: Surfaces
    registered: Registered
    now: datetime
    measured: int
    """The surface's size once the rule pass let go of what it could (#1279): what every ask is
    told it carries, never the size measured before those rules ran."""
    aim: int
    """The size the pass aims for (half its trigger, #1279), told to every ask."""
    deadline: float = field(
        default_factory=lambda: time.monotonic() + trim_slices.TRIM_PASS_SECONDS
    )
    """When the whole pass must end (``TRIM_PASS_SECONDS``, #1148 F1): it holds the ingest lock."""

    async def all(self, resume: int | None = None) -> tuple[list[_Asked], int | None]:
        """One ask over the whole surface when it fits ``TRIM_SLICE_TOKENS``, else one per
        slice, at most ``TRIM_CONCURRENCY`` at a time, in slice order.

        ``resume`` is the part a pass that ran out of time never asked (#1158 F2): the slices
        are asked from it on, wrapping round, so a retry reaches the tail the last pass missed.
        The answers come back in slice order, with the first part this pass never asked."""
        surfaces = self.surfaces
        slices = (
            slice_ids(surfaces.entries, surfaces.open_work, budget=TRIM_SLICE_TOKENS)
            if surfaces.size() > TRIM_SLICE_TOKENS
            else []
        )
        if len(slices) <= 1:
            ids = tuple(
                entry.entry_id
                for entry in surfaces.entries.values()
                if on_surface(entry, surfaces.open_work.get(entry.entry_id, ()))
            )
            return [await self.ask(ids, None)], None
        bound = asyncio.Semaphore(TRIM_CONCURRENCY)

        async def one(part: int, ids: Sequence[str]) -> _Asked:
            async with bound:
                return await self.ask(tuple(ids), (part, len(slices)))

        numbered = list(enumerate(slices, 1))
        start = (resume - 1) % len(numbered) if resume is not None and resume >= 1 else 0
        ordered = numbered[start:] + numbered[:start]
        # A task group: an unexpected error in one ask cancels the others, none left running.
        # The semaphore wakes its waiters in order, so the slices are asked in ``ordered``.
        async with asyncio.TaskGroup() as group:
            running = [(n, group.create_task(one(n, ids))) for n, ids in ordered]
        results = [task.result() for _, task in running]
        # The first slice, in asking order, the pass never asked: where its retry starts.
        resume_at = next((item.unasked for item in results if item.unasked is not None), None)
        return sorted(results, key=lambda item: item.part), resume_at

    async def ask(self, ids: tuple[str, ...], part: tuple[int, int] | None) -> _Asked:
        """One ``ingest.trim`` ask over ``ids`` (the whole surface when ``part`` is None),
        stamped with the labels of what it shows (ADR-0033); a failure is noted, never raised."""
        sliced = part is not None
        where = f" slice {part[0]}/{part[1]}" if part is not None else ""
        number = part[0] if part is not None else 0
        left = self.deadline - time.monotonic()
        if left <= 0:
            # #1148 F1: the pass holds the ingest lock; a slice past its time waits for a retry.
            failed = f"{prompts.TRIM}{where}: not asked, the pass's time budget ran out"
            return _Asked(ids, JurisdictionAnswer(), Cost(), failed, number, number or None)
        # What the ask shows (its entries and what they link to) and the open work's answers.
        # An unsliced ask renders through the stable layout, whose base may still hold departed
        # entries' old lines (#1387). Rendered first, so ``held`` is exactly what it carries: an
        # idle render rebases and drops those lines, and their labels with them (#1393).
        view = self.surfaces.only(ids) if sliced else self.surfaces
        blocks = view.blocks(now=self.now, task=prompts.TRIM)
        held = () if sliced else self.surfaces.held(prompts.TRIM)
        labels = self.labeller.sensitivity(
            (*entry_sources(self.surfaces.entries, (*ids, *held)), *self.answers)
        )
        try:
            answer, cost = await run_trim(
                self.runner.asks.labelled(labels),
                now=self.now,
                measured=self.measured,
                blocks=blocks,
                verbs=self.registered.verbs,
                part=part,
                max_seconds=left,
                aim=self.aim,
            )
        except InferenceError as exc:
            # The Core still trims without the model; the failure goes on record either way.
            failed = f"{prompts.TRIM}{where}: {exc}"
            return _Asked(ids, JurisdictionAnswer(), Cost(), failed, number)
        return _Asked(ids, answer, cost, None, number)
