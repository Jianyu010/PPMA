"""The Core's review of a mission on its Worker, as its own commit (ADR-0041 points 2 and 8).

Runs right after the mission's report is ingested, under the same ingest lock. The review reads
the Worker at its own version, so an input committed while the report was read is never lost;
it appends the report and verdict, applies what is owed, and may start one next mission for the
pending inputs, which the Runtime then runs like any other dispatch.

:func:`settle_interrupted` is the same review for a Worker whose mission's report commit landed
but whose review commit a restart cut off (ADR-0041 point 10): it settles the Worker once from
the dispatch record, and hands the next mission it starts to the Runtime as a resumed dispatch.
"""

from collections.abc import Callable

from ppma.core import records
from ppma.core.commander.work import WorkRecord
from ppma.core.core import Handled, ResumedDispatch
from ppma.core.decisions import ActivationDecision, BasisRef, Delta
from ppma.core.facade.commits import Commit, decision
from ppma.core.flow.load import load_labeller
from ppma.core.ingestor.proposal import SurfaceProposal
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.workers.keys import parse_worker, worker_record_key
from ppma.core.workers.review import judge
from ppma.core.workers.settle import settle
from ppma.hyper_agent.ports.harness import DispatchOutcome, DispatchResult
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma_contracts.dispatches import DispatchStatus

_RECOVERED_OUTCOMES = {
    DispatchStatus.COMPLETED.value: DispatchOutcome.COMPLETED,
    DispatchStatus.FAILED.value: DispatchOutcome.FAILED,
    DispatchStatus.CANCELLED.value: DispatchOutcome.FAILED,
}
"""What a final dispatch record's status says the mission's outcome was (#917)."""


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
            decision_id=decision_id,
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


async def settle_interrupted(
    commit: Commit,
    ids: Callable[[], str],
    space: str,
    key: str,
    dispatch_id: str,
) -> ResumedDispatch | None:
    """Settle a Worker whose mission's review a restart cut off (ADR-0041 point 10, #917).

    The dispatch record is final — its report's commit landed, the review commit after it never
    ran — so the Worker is settled once from that record: the record's summary is the report,
    the verdict rejected for a failed or cancelled mission. What is owed applies, and the next
    mission for any pending inputs is handed back with the other resumed dispatches (attempt 1:
    the record's run attempt is written when the Runtime starts it)."""
    state = commit.state
    record = await state.get(space, records.dispatch_key(dispatch_id))
    if record is None:
        return None
    status = str(record.value.get("status", ""))
    outcome = _RECOVERED_OUTCOMES.get(status)
    if outcome is None:
        return None
    summary = str(record.value.get("summary") or "") or f"the mission ended {status}"
    now = commit.clock()
    result = DispatchResult(
        dispatch_id=dispatch_id,
        outcome=outcome,
        report=summary,
        evidence=(),
        artifacts=(),
        log="",
        proposed_delta=None,
        usage=Usage(),
        provenance=ModelProvenance(adapter="recovery", model=None, at=now),
        report_for_worker=summary,
    )
    review = judge(result, skipped=None, changed=())
    decision_id = ids()
    next_id = ids()
    factor = commit.committer.worker_settings.compact_factor
    started: list[str] = []

    async def build(version: int) -> ActivationDecision:
        settled = await settle(
            state,
            space,
            key,
            dispatch_id,
            result,
            review,
            decision_id=decision_id,
            version=version,
            entries=await commit.entries(space),
            thresholds=await PluginRegistry(state).thresholds(),
            labeller=await load_labeller(state, space),
            next_dispatch_id=next_id,
            at=commit.clock(),
            compact_factor=factor,
        )
        basis = [BasisRef("dispatch", dispatch_id), BasisRef("worker", key)]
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
        rationale = f"Reviewed the mission on {key} after a restart: {review.verdict.value}"
        if settled.applied:
            rationale = f"{rationale}; {'; '.join(settled.applied)}"
        if run is not None:
            basis.extend(BasisRef("decision", pending) for pending in settled.decisions)
            deltas.append(
                commit.work_delta(
                    WorkRecord(
                        kind="dispatch",
                        id=next_id,
                        about=run.sources,
                        goal=run.goal,
                        title=run.title,
                        issued_at=commit.clock(),
                        decision_id=decision_id,
                        expires_at=run.deadline,
                    )
                )
            )
            # A stale retry rebuilds; the next mission it names is the one handed over.
            started[:] = [next_id]
        return decision(
            decision_id,
            rationale=rationale,
            basis=basis,
            deltas=deltas,
            dispatch=run,
            expected_version=version,
        )

    handled = await commit.apply(
        space,
        build,
        trigger=f"dispatch:{dispatch_id}",
        dispatch_id=next_id,
        requested_by="ppma",
        causation_id=dispatch_id,
    )
    if not started or handled.decision.dispatch is None:
        return None
    return ResumedDispatch(
        space=space,
        dispatch_id=next_id,
        decision_id=decision_id,
        request=handled.decision.dispatch,
        attempt=1,
    )
