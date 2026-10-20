"""The Core's review of a mission on its Worker, as its own commit (ADR-0041 points 2 and 8).

Runs right after the mission's report is ingested, under the same ingest lock. The review reads
the Worker at its own version, so an input committed while the report was read is never lost;
it appends the report and verdict, applies what is owed, and may start one next mission for the
pending inputs, which the Runtime then runs like any other dispatch.
"""

from collections.abc import Callable

from ppma.core import records
from ppma.core.commander.work import WorkRecord
from ppma.core.core import Handled
from ppma.core.decisions import ActivationDecision, BasisRef, Delta
from ppma.core.facade.commits import Commit, decision
from ppma.core.flow.load import load_labeller
from ppma.core.ingestor.proposal import SurfaceProposal
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.workers.keys import parse_worker, worker_record_key
from ppma.core.workers.review import judge
from ppma.core.workers.settle import settle
from ppma.hyper_agent.ports.harness import DispatchResult


async def review_worker(
    commit: Commit,
    ids: Callable[[], str],
    space: str,
    dispatch_id: str,
    result: DispatchResult,
    proposal: SurfaceProposal,
) -> Handled | None:
    """Review ``dispatch_id``'s mission on its Worker; ``None`` when it ran on none."""
    state = commit.state
    dispatch = await state.get(space, records.dispatch_key(dispatch_id))
    request = records.dispatch_request(dispatch.value) if dispatch is not None else None
    if request is None or request.work is None:
        return None
    key = request.work
    stored = await state.get(space, worker_record_key(key))
    if stored is None or parse_worker(stored.value).running != dispatch_id:
        return None
    review = judge(result, skipped=proposal.skipped, changed=proposal.changed)
    decision_id = ids()
    next_id = ids()
    factor = commit.committer.worker_settings.compact_factor

    async def build(version: int) -> ActivationDecision:
        now = commit.clock()
        settled = await settle(
            state,
            space,
            key,
            dispatch_id,
            result,
            review,
            version=version,
            entries=await commit.entries(space),
            thresholds=await PluginRegistry(state).thresholds(),
            labeller=await load_labeller(state, space),
            next_dispatch_id=next_id,
            at=now,
            compact_factor=factor,
        )
        basis = [BasisRef("dispatch", dispatch_id)]
        if settled is None:
            # Another commit settled it first: there is nothing left to review.
            return decision(
                decision_id,
                rationale=f"The Worker on {key} no longer runs {dispatch_id}",
                basis=basis,
                expected_version=version,
            )
        deltas: list[Delta] = list(settled.deltas)
        run = settled.request
        rationale = f"Reviewed the mission on {key}: {review.verdict.value} — {review.why}"
        if settled.applied:
            rationale = f"{rationale}; {'; '.join(settled.applied)}"
        if run is not None:
            basis.extend(BasisRef("decision", pending) for pending in settled.decisions)
            rationale = f"{rationale}; the next mission serves {len(settled.decisions)} input(s)"
            deltas.append(
                commit.work_delta(
                    WorkRecord(
                        kind="dispatch",
                        id=next_id,
                        about=run.sources,
                        goal=run.goal,
                        title=run.title,
                        issued_at=now,
                        decision_id=decision_id,
                        expires_at=run.deadline,
                    )
                )
            )
        return decision(
            decision_id,
            rationale=rationale,
            basis=basis,
            deltas=deltas,
            dispatch=run,
            expected_version=version,
        )

    return await commit.apply(
        space,
        build,
        trigger=f"dispatch:{dispatch_id}",
        dispatch_id=next_id,
        requested_by="ppma",
        causation_id=dispatch_id,
    )
