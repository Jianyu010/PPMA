"""The trimming pass (spec §10, plan §7 M10): bring an oversize surface down with the verbs.

One ``ingest.trim`` ask over both surfaces, the verbs, the size and the threshold; the answered
verb applications are applied as the Core actor (it may retire any situation and move its
``until``, never change what the user or an app stated: plan §12 deviation 2). The proposal's
basis records the size before and after (``BasisRef("size", ...)``).
"""

from ppma.core.asking import Cost
from ppma.core.decisions import BasisRef
from ppma.core.flow.labels import active_sources, sorted_sources
from ppma.core.ingestor import prompts
from ppma.core.ingestor.applying import Pending, core_actor
from ppma.core.ingestor.jurisdiction import run_trim
from ppma.core.ingestor.proposal import SurfaceProposal, skipped
from ppma.core.ingestor.runner import Runner
from ppma.core.ingestor.surfaces import Surfaces
from ppma.hyper_agent.ports.errors import PermanentInferenceError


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
    cost = Cost()
    labeller = await runner.labeller(space)
    try:
        answer, spent = await run_trim(
            runner.asks.labelled(labeller.sensitivity(active_sources(surfaces.entries))),
            now=now,
            measured=measured,
            threshold=threshold,
            surfaces=surfaces,
            verbs=registered.verbs,
        )
        cost = cost.add(spent)
    except PermanentInferenceError as exc:
        return skipped(
            f"{prompts.TRIM}: {exc}",
            basis=(BasisRef("size", f"before={measured} threshold={threshold}"),),
            cost=cost,
        )
    # The pass saw both surfaces whole, so whatever it changes may carry any of them (ADR-0033).
    seen = [entry.entry_id for entry in surfaces.entries.values() if entry.active]
    actor = core_actor(trigger, at=now, sources=sorted_sources(surfaces.entries, seen))
    pending = [Pending(actor, application, ()) for application in answer.apply]

    def size_basis(after: Surfaces) -> tuple[BasisRef, ...]:
        return (BasisRef("size", f"before={measured} after={after.size()} threshold={threshold}"),)

    return await runner.finish(
        surfaces,
        registered,
        space=space,
        decision_id=decision_id,
        caused_by=trigger,
        pending=pending,
        cost=cost,
        notes=[
            f"trim: {measured} tokens over the {threshold} threshold",
            *(f"deviation: {line}" for line in answer.deviations),
        ],
        extra_basis=size_basis,
    )
