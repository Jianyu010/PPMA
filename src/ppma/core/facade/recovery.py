"""What a restart must still handle (ADR-0031): no model call, a bounded scan.

``202 accepted`` means the event is in the ledger, but its lane may not have committed a decision
when the server stopped. A resend is a duplicate, so nothing else would ever handle it. On start
the Runtime asks for every recorded app event after the space's recovery cursor that has no
decision naming it as its trigger and is not an import member (batch intake reads those from the
ledger); it routes them again. The cursor (``handled_through`` on the space's marker in the system
space) then moves to just before the first event still owed, so the next start scans only what
came after.

A dispatch in flight when PPMA stopped has no task any more. Its record keeps the envelope, so it
is re-queued as a new run attempt in its sandbox and the Runtime runs it again (ADR-0029 point 1,
#171); a mission proposes and never commits, so a second run has no effect the Core has not
reviewed. A record that predates the kept envelope, one whose envelope caps cost or tokens (the
cut-off attempt's spend is not on record), or one a restart already cut off ``MAX_ATTEMPTS``
times, is marked failed instead.

An event a fast branch answered early (#405) is the one case where a decision naming an event does
not mean the event is handled. Its durable progress record says so, and ``owed_continuations``
hands the Runtime the continuation that finishes it; ``unhandled`` leaves it out, so the gate is
never asked twice for one event.
"""

import logging
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from pydantic import ValidationError

from ppma.core import records
from ppma.core.commit import CONVERSE_TURN, Committer
from ppma.core.core import ResumedDispatch
from ppma.core.decisions import Delta, DispatchRequest
from ppma.core.facade.filtering import owed_rereads
from ppma.core.facade.imports import IMPORTS_PREFIX
from ppma.core.ingestor.progress import INGEST_PREFIX, parse
from ppma.core.ingestor.progress import resumable as progress_resumable
from ppma.core.liveness import STREAM_STATUS
from ppma.core.mission_control import keys as mission_keys
from ppma.core.mission_control.consistency import may_still_run
from ppma.core.mission_control.models import MissionAttempt, MissionTask, parse_mission_record
from ppma.core.triggers import ContinuationTrigger
from ppma.core.workers.keys import LIVE_PREFIX, parse_worker, worker_of
from ppma.core.workers.model import WorkerStatus
from ppma.storage.ports.read import EventLedgerReader, LedgerEntry, StateReader
from ppma_contracts.dispatches import DispatchStatus

logger = logging.getLogger(__name__)

PAGE = 500
CURSOR = "handled_through"

IN_FLIGHT = frozenset(
    {DispatchStatus.QUEUED.value, DispatchStatus.RUNNING.value, DispatchStatus.REVIEWING.value}
)
FINAL = frozenset(
    {DispatchStatus.COMPLETED.value, DispatchStatus.FAILED.value, DispatchStatus.CANCELLED.value}
)
"""A dispatch record's final statuses: no run and no review is left for it."""
MAX_ATTEMPTS = 3
"""Run attempts a dispatch gets across restarts before it is marked failed."""
REQUEUED = "interrupted by a restart; resumed"


class Recovery:
    """Finds a space's accepted, unhandled events and keeps its recovery cursor."""

    def __init__(self, committer: Committer, state: StateReader, ledger: EventLedgerReader) -> None:
        self._committer = committer
        self._state = state
        self._ledger = ledger

    async def unhandled(self, space: str) -> list[LedgerEntry]:
        """Recorded app events after the cursor with no decision and outside every import.

        An event a fast branch left with ingestion owed is *not* owed here: a decision already
        names it (the gate's), so re-routing it as an event would ask the gate a second time and
        wake the Commander twice. It is owed a continuation instead (``owed_continuations``), and
        is skipped from the cursor so the next start scans only what came after it (#405).
        """
        marker = await self._state.get(records.SYSTEM_SPACE, records.space_key(space))
        after = int(marker.value.get(CURSOR, 0)) if marker is not None else 0
        triggers = Counter(
            str(record.value.get("trigger"))
            for record in await self._state.list(space, prefix="decisions/")
        )
        decided = set(triggers)
        owed_continuations = {trigger.event_id for trigger in await self.owed_continuations(space)}
        # ADR-0042: a held event a lift released and nobody read yet is owed despite its hold.
        # Only while the hold is its one decision: a re-read that failed for good is on record
        # with a decision of its own, and is not tried again on every start.
        released = {
            event_id
            for event_id in await owed_rereads(self._state, space)
            if triggers[event_id] <= 1
        }
        members = _members(
            record.value for record in await self._state.list(space, prefix=IMPORTS_PREFIX)
        )
        owed: list[LedgerEntry] = []
        # Released events may lie before the cursor, which moved past them when they were held.
        for event_id in sorted(released):
            entry = await self._ledger.get(space, event_id)
            if entry is not None and entry.seq <= after:
                owed.append(entry)
        owed.sort(key=lambda entry: entry.seq)
        while True:
            page = await self._ledger.read(space, after=after, limit=PAGE)
            if not page:
                return owed
            for entry in page:
                message = entry.message
                if (
                    message.id in owed_continuations
                    or (message.source.app == "ppma" and message.type != STREAM_STATUS)
                    or message.type == CONVERSE_TURN
                    or (message.id in decided and message.id not in released)
                    or message.id in members
                ):
                    continue
                owed.append(entry)
            after = page[-1].seq

    async def owed_continuations(self, space: str) -> list[ContinuationTrigger]:
        """The continuations ``space`` still owes: an event whose ingestion never committed (#405).

        Read from the progress records, not from the recovery cursor: a fast branch's ingestion is
        unfinished until extract and jurisdiction commit, whatever the cursor says. A record no
        continuation could finish is not owed here (``progress.resumable``), so it cannot pin its
        event out of the re-route above.
        """
        found: list[ContinuationTrigger] = []
        for record in await self._state.list(space, prefix=INGEST_PREFIX):
            progress = parse(record.value)
            if progress is not None and progress_resumable(progress):
                found.append(ContinuationTrigger(space=space, event_id=progress.event_id))
        ordered = []
        for trigger in found:
            entry = await self._ledger.get(space, trigger.event_id)
            if entry is not None:
                ordered.append((entry.seq, trigger))
        return [trigger for _, trigger in sorted(ordered, key=lambda item: item[0])]

    async def resume_dispatches(self, space: str) -> list[ResumedDispatch]:
        """Re-queue each dispatch still in flight when PPMA stopped as its next run attempt.

        One bad record is logged and skipped, never stopping the scan. A dispatch whose re-queue
        reached state is handed over even when its ``ppma.dispatch_updated`` append failed, so
        it is never left ``queued`` with no run.
        """
        resumed: list[ResumedDispatch] = []
        for record in await self._state.list(space, prefix="dispatches/"):
            if record.value.get("status") not in IN_FLIGHT:
                continue
            dispatch_id = record.key.removeprefix("dispatches/")
            try:
                found = await self._resume(space, dispatch_id, record.value)
            except Exception:
                logger.exception("recovery: could not resume dispatch %s", record.key)
                found = await self._requeued(space, dispatch_id)
            if found is not None:
                resumed.append(found)
        return resumed

    async def owed_worker_reviews(self, space: str) -> list[tuple[str, str]]:
        """The ``(worker key, dispatch id)`` of live running Workers whose mission's review a
        restart cut off (ADR-0041 point 10, #917).

        The mission's report commit landed — the dispatch record is final (completed, failed or
        cancelled) — but the review commit after it never ran, so the Worker is still
        ``running``. Each is settled once from its record; a Worker whose dispatch is still in
        flight keeps running, its dispatch re-queued by ``resume_dispatches``.

        A final dispatch is not a stop (#1518): when the dispatch names a managed task whose
        records still allow a running process — its task row, its binding, or any attempt the task
        records — the Worker is left ``running`` so mission recovery can report the disagreement
        and inspect the attempt first (#2226 F1)."""
        found: list[tuple[str, str]] = []
        attempts: dict[str, list[MissionAttempt]] | None = None
        for record in await self._state.list(space, prefix=LIVE_PREFIX):
            key = worker_of(record.key)
            if key is None:
                continue
            try:
                worker = parse_worker(record.value)
            except ValidationError:
                continue
            # ``pending`` still runs its mission, with inputs waiting behind it (#973 F4).
            if worker.status is WorkerStatus.IDLE or worker.running is None:
                continue
            dispatch = await self._state.get(space, records.dispatch_key(worker.running))
            if dispatch is not None and dispatch.value.get("status") in FINAL:
                if attempts is None:
                    attempts = await self._attempts_by_task(space)
                task_id = dispatch.value.get("mission_task_id")
                by_task = attempts.get(task_id, ()) if isinstance(task_id, str) else ()
                if await self._mission_may_still_run(space, dispatch.value, by_task):
                    logger.warning(
                        "recovery: dispatch %s is %s but its mission still records a possibly "
                        "live execution; leaving Worker %s's review to mission recovery (#1518)",
                        worker.running,
                        dispatch.value.get("status"),
                        key,
                    )
                    continue
                found.append((key, worker.running))
        return found

    async def _attempts_by_task(self, space: str) -> dict[str, list[MissionAttempt]]:
        """Every committed attempt, grouped by task: read once per review scan (#2226 F1).

        Grouped by task, not by dispatch, so a live attempt that names another dispatch — an
        unbound one the check reports as a holding disagreement — still keeps its Worker's review.
        """
        by_task: dict[str, list[MissionAttempt]] = {}
        for record in await self._state.list(space, prefix=mission_keys.ATTEMPTS_PREFIX):
            try:
                parsed = parse_mission_record(record.key, record.value)
            except ValueError:
                continue
            if isinstance(parsed, MissionAttempt):
                by_task.setdefault(parsed.task_id, []).append(parsed)
        return by_task

    async def _mission_may_still_run(
        self, space: str, dispatch: Mapping[str, Any], attempts: Sequence[MissionAttempt]
    ) -> bool:
        """Whether the mission a dispatch belongs to still records a possibly live execution.

        A dispatch's final status is scheduling and review evidence, never a physical stop: a
        managed dispatch (one carrying ``mission_task_id``) is settled only when nothing the
        mission recorded still allows a running process — the task row, its binding (including a
        bound attempt whose record is gone), or any attempt the task records
        (``consistency.may_still_run``). A task record that is missing or unreadable is not read as
        absence — it keeps the Worker's review for mission recovery to report and inspect (#1518,
        #2226 F1). A revoked task is exempt only once nothing says a process runs: revocation ends
        authorization, not execution (§11, #2226 F4).
        """
        task_id = dispatch.get("mission_task_id")
        if not isinstance(task_id, str) or not task_id:
            return False
        record = await self._state.get(space, mission_keys.task_key(task_id))
        if record is None:
            return True
        try:
            parsed = parse_mission_record(record.key, record.value)
        except ValueError:
            return True
        if not isinstance(parsed, MissionTask):
            return False
        return may_still_run(parsed, attempts)

    async def _resume(
        self, space: str, dispatch_id: str, value: Mapping[str, Any]
    ) -> ResumedDispatch | None:
        if value.get("mission_task_id"):
            # The mission's committed claim/attempt is reconciled by Host, never relaunched
            # through the legacy dispatch path after its process-local handle disappeared.
            return None
        request, attempt, why = _resumable(value)
        if request is None or why is not None:
            await self._fail(space, dispatch_id, why or "its record keeps no envelope to rerun")
            return None
        # The attempt is counted when its run starts (``dispatch_status``), so a start that
        # fails before the run does not use one up.
        await self._committer.update_dispatch(
            space,
            dispatch_id,
            status=DispatchStatus.QUEUED,
            summary=f"{REQUEUED} as attempt {attempt}",
        )
        return _resumed(space, dispatch_id, value, request, attempt)

    async def _requeued(self, space: str, dispatch_id: str) -> ResumedDispatch | None:
        """The hand-over for a re-queue that committed before its failure, or ``None``.

        The same rules as ``_resume`` apply: a record they would fail is never handed over.
        """
        try:
            record = await self._state.get(space, records.dispatch_key(dispatch_id))
            if record is None or record.value.get("status") != DispatchStatus.QUEUED.value:
                return None
            if not str(record.value.get("summary") or "").startswith(REQUEUED):
                return None
            request, attempt, why = _resumable(record.value)
            if request is None or why is not None:
                return None
            return _resumed(space, dispatch_id, record.value, request, attempt)
        except Exception:
            logger.exception("recovery: could not re-read dispatch %s", dispatch_id)
            return None

    async def _fail(self, space: str, dispatch_id: str, why: str) -> None:
        await self._committer.update_dispatch(
            space,
            dispatch_id,
            status=DispatchStatus.FAILED,
            summary=f"interrupted by a restart and not resumed: {why}",
        )

    async def mark(self, space: str, owed: Sequence[LedgerEntry]) -> None:
        """Move the cursor to just before the first event still owed (or to the head).

        An owed event at or before the cursor (one a lift released, ADR-0042) never moves it
        back: ``owed_rereads`` owes it again on every start until it is read.
        """
        marker = await self._state.get(records.SYSTEM_SPACE, records.space_key(space))
        if marker is None:
            return
        cursor = int(marker.value.get(CURSOR, 0))
        scanned = [entry for entry in owed if entry.seq > cursor]
        through = scanned[0].seq - 1 if scanned else await self._ledger.head(space)
        if cursor == through:
            return
        await self._committer.commit_system(
            (Delta(key=marker.key, value={**marker.value, CURSOR: through}),),
            trigger=f"recovery:{space}",
        )


def _resumable(value: Mapping[str, Any]) -> tuple[DispatchRequest | None, int, str | None]:
    """The kept envelope, the next attempt's number, and why it may not run (``None``: it may).

    A cost or token cap blocks a rerun only once a run started (``attempt`` ≥ 1): that run's
    spend is not on record. A dispatch cut off before its first run spent nothing.
    """
    request = records.dispatch_request(value)
    started = int(value.get("attempt", 0))
    attempt = started + 1
    if request is None:
        return None, attempt, "its record keeps no envelope to rerun"
    capped = request.budget.max_cost_usd is not None or request.budget.max_tokens is not None
    if capped and started >= 1:
        return request, attempt, "its cost or token cap has unknown spend"
    if attempt > MAX_ATTEMPTS:
        return request, attempt, f"a restart cut off all {MAX_ATTEMPTS} attempts"
    return request, attempt, None


def _resumed(
    space: str,
    dispatch_id: str,
    value: Mapping[str, Any],
    request: DispatchRequest,
    attempt: int,
) -> ResumedDispatch:
    return ResumedDispatch(
        space=space,
        dispatch_id=dispatch_id,
        decision_id=str(value.get("decision_id", "")),
        request=request,
        attempt=attempt,
    )


def _members(sessions: Iterable[Mapping[str, Any]]) -> set[str]:
    """Every event id an import session chunked (closed, or closing when a restart came)."""
    found: set[str] = set()
    for session in sessions:
        chunks = session.get("chunks")
        if isinstance(chunks, list):
            for chunk in chunks:
                if isinstance(chunk, list):
                    found.update(str(message_id) for message_id in chunk)
    return found
