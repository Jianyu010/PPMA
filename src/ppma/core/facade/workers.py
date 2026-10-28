"""The Core's review of a mission on its Worker, as its own commit (ADR-0041 points 2 and 8).

Runs right after the mission's report is ingested, under the same ingest lock. The review reads
the Worker at its own version, so an input committed while the report was read is never lost;
it appends the report and verdict, applies what is owed, and may start one next mission for the
pending inputs, which the Runtime then runs like any other dispatch.

:func:`settle_interrupted` is the same review for a Worker whose mission's report commit landed
but whose review commit a restart cut off (ADR-0041 point 10): it settles the Worker once from
the dispatch record, and hands the next mission it starts to the Runtime as a resumed dispatch.
"""

from collections.abc import Callable, Sequence

from pydantic import ValidationError

from ppma.core import effects, records
from ppma.core.commander.wakes import EFFECT_CONTRADICTED, wake_key
from ppma.core.commander.work import WorkRecord
from ppma.core.core import Handled, ResumedDispatch
from ppma.core.decisions import ActivationDecision, BasisRef, Delta
from ppma.core.facade.commits import Commit, decision
from ppma.core.flow.load import load_labeller
from ppma.core.ingestor.proposal import SurfaceProposal, WakeNote
from ppma.core.plugins.registry import PluginRegistry
from ppma.core.workers.keys import parse_worker, worker_record_key
from ppma.core.workers.review import EffectReport, Review, judge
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
    try:
        current = parse_worker(stored.value) if stored is not None else None
    except ValidationError:
        current = None  # a record that does not parse runs nothing to review (#973 F6)
    if current is None or current.running != dispatch_id:
        return None
    reports = await _reports(commit, space, dispatch_id)
    review = judge(result, skipped=proposal.skipped, changed=proposal.changed, reports=reports)
    return await _commit_review(
        commit, ids, space, key, dispatch_id, result, review, reports=reports
    )


async def _reports(commit: Commit, space: str, dispatch_id: str) -> tuple[EffectReport, ...]:
    """What the app has said of the effects ``dispatch_id``'s mission proposed (#1810).

    The review runs before the Commander issues the commands the report asked for, so an effect
    usually has no answer yet and this is empty; an effect a plan step fired earlier is what it
    can already read. The answers that arrive later continue the review
    (:func:`ppma.core.workers.review.reported`).
    """
    now = commit.clock()
    found: list[EffectReport] = []
    for record in await commit.state.list(space, prefix=effects.EFFECTS_PREFIX):
        effect = effects.parse(record)
        if dispatch_id in effect.proposed_by:
            found.append(EffectReport(effect, effects.verdict_at(effect, now)))
    return tuple(found)


def contradiction_refs(dispatch_id: str, held: Sequence[EffectReport]) -> tuple[str, ...]:
    """What an ``effect_contradicted`` wake names: the reviewing dispatch, every mission whose
    report proposed a held effect, then those effects' commands.

    An effect's record names every dispatch that proposed it (#1810), so a wake that follows one
    mission's review must name the others too: otherwise a settled co-proposer of the same
    contradiction is left out of the only wake written for it (#1849 F9)."""
    proposers = dict.fromkeys(
        dispatch for report in held for dispatch in (dispatch_id, *report.effect.proposed_by)
    )
    return (*proposers, *(report.effect.command_id for report in held))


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
    record = await commit.state.get(space, records.dispatch_key(dispatch_id))
    if record is None:
        return None
    status = str(record.value.get("status", ""))
    outcome = _RECOVERED_OUTCOMES.get(status)
    if outcome is None:
        return None
    summary = str(record.value.get("summary") or "") or f"the mission ended {status}"
    result = DispatchResult(
        dispatch_id=dispatch_id,
        outcome=outcome,
        report=summary,
        evidence=(),
        artifacts=(),
        log="",
        proposed_delta=None,
        usage=Usage(),
        provenance=ModelProvenance(adapter="recovery", model=None, at=commit.clock()),
        report_for_worker=summary,
    )
    # The answers to this dispatch's effects are on record even though the review commit was cut
    # off: a recovered review reads them exactly as the report-time one does (#1849 F6), which is
    # also the only path left for an answer that arrived while the Worker still ran the dispatch.
    reports = await _reports(commit, space, dispatch_id)
    review = judge(result, skipped=None, changed=(), reports=reports)
    handled = await _commit_review(
        commit,
        ids,
        space,
        key,
        dispatch_id,
        result,
        review,
        reports=reports,
        after_restart=True,
    )
    if handled.decision.dispatch is None or handled.dispatch_id is None:
        return None
    return ResumedDispatch(
        space=space,
        dispatch_id=handled.dispatch_id,
        decision_id=handled.decision.decision_id,
        request=handled.decision.dispatch,
        attempt=1,
    )


async def _commit_review(
    commit: Commit,
    ids: Callable[[], str],
    space: str,
    key: str,
    dispatch_id: str,
    result: DispatchResult,
    review: Review,
    *,
    reports: Sequence[EffectReport] = (),
    after_restart: bool = False,
) -> Handled:
    """The review's one commit: ``settle`` read at the commit's version, plus the next mission's
    work record when it starts one."""
    state = commit.state
    decision_id = ids()
    next_id = ids()
    wake_id = ids()
    factor = commit.committer.worker_settings.compact_factor
    floor = commit.committer.worker_settings.compact_floor
    when = " after a restart" if after_restart else ""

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
            compact_floor=floor,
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
        held = [report for report in reports if report.said == effects.CONTRADICTED]
        if held:
            # The app's record contradicts an effect: the Commander decides the outcome (#1810).
            note = WakeNote(
                kinds=(EFFECT_CONTRADICTED,),
                refs=contradiction_refs(dispatch_id, held),
                at=now,
            )
            said = " ".join(effects.contradiction_text(report.effect) for report in held)
            deltas.append(
                Delta(key=wake_key(wake_id), value={**note.model_dump(mode="json"), "text": said})
            )
        run = settled.request
        rationale = f"Reviewed the mission on {key}{when}: {review.verdict.value} — {review.why}"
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
