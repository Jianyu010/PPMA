"""Dispatch lifecycle: a DISPATCH decision becomes a bounded sandboxed run (ARCHITECTURE.md §2).

After ``core.handle`` returns a DISPATCH decision, the Runtime runs
``DispatchRunner.start_dispatch`` as a
background task. It advances the dispatch to running, runs the harness in a fresh sandbox, marks the
dispatch reviewing, then submits the staged result to the dispatches lane so the Core reviews it.
The worker
enforces the budget and stages a proposal; nothing here commits state (invariant 4).

``resume_dispatch`` runs a dispatch a restart cut off from the envelope its record kept, in the
same sandbox (ADR-0029 point 1, #171). Each run attempt has the envelope's whole wall-clock budget
(the time PPMA was down was not spent by the run), but the deadline stays the instant the Core
set: an attempt resumed after it returns ``timed_out`` for the Core to review (ADR-0029 point 5).

A workspace lives as long as its dispatch (#455): once the Core has reviewed a run's result and
the dispatch record is final (completed, failed, cancelled), the runner removes the workspace; a
run the Core left in flight (a review that failed, a restart) keeps it for the next attempt.
``sweep`` clears, on start, every workspace whose dispatch is final or unknown.
"""

import asyncio
import contextlib
import logging
import re
from collections.abc import Callable, Collection, Mapping
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring
from ppma.core import records
from ppma.core.core import Core, ResumedDispatch
from ppma.core.decisions import ActivationDecision, DispatchRequest
from ppma.core.mission_control.framing import MISSION_ANSWER_SCHEMA, MISSION_FRAMING
from ppma.core.mission_control.locks import ENDED_EXECUTION_VALUES
from ppma.core.triggers import DispatchResultTrigger
from ppma.core.workers.keys import parse_worker, worker_record_key
from ppma.core.workers.replay import history
from ppma.hyper_agent.ports.ask import HistoryMessage
from ppma.hyper_agent.ports.harness import (
    DispatchEnvelope,
    DispatchOutcome,
    DispatchResult,
    Harness,
)
from ppma.missions.checkout import CheckoutHarness, CheckoutPreparer
from ppma.missions.sandbox import Sandbox
from ppma.missions.worker import run_dispatch
from ppma.runtime.lanes import LaneItem, Lanes
from ppma.runtime.timers.activation import Sleeper, default_sleep
from ppma.storage.ports.read import StateReader
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.ids import ULID_PATTERN

logger = logging.getLogger(__name__)

FINAL = frozenset(
    {DispatchStatus.COMPLETED.value, DispatchStatus.FAILED.value, DispatchStatus.CANCELLED.value}
)
"""Dispatch statuses no run follows: the workspace can go (#455)."""

_ULID = re.compile(ULID_PATTERN)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class DispatchRunner:
    """Executes one DISPATCH decision and submits the result back to the dispatches lane."""

    def __init__(
        self,
        core: Core,
        harness: Harness,
        sandbox: Sandbox,
        lanes: Lanes,
        *,
        clock: Callable[[], datetime] = _utcnow,
        sleep: Sleeper = default_sleep,
        state: StateReader | None = None,
        mission_repos: Mapping[str, Path] | None = None,
        mission_code: bool = False,
        mission_prepare: CheckoutPreparer | None = None,
        profiling: ProfilingWiring = NO_PROFILING,
    ) -> None:
        self._core = core
        self._state = state
        self._sandbox = sandbox
        self._dispatches = lanes["dispatches"]
        self._clock = clock
        self._sleep = sleep
        # The approved checkout is staged inside the dispatch, under its own budget, and a
        # checkout that cannot be staged is a FAILED proposal like any other failed run (#1661).
        self._harness = CheckoutHarness(
            harness,
            mission_repos or {},
            clock=clock,
            code=mission_code,
            profiling=profiling,
            prepare=mission_prepare,
        )
        self._profiling = profiling
        self._profiler = profiling.profiler

    async def start_dispatch(
        self, space: str, decision: ActivationDecision, dispatch_id: str
    ) -> None:
        assert decision.dispatch is not None  # enforced by ActivationDecision.__post_init__
        await self._run(
            space,
            dispatch_id,
            decision.decision_id,
            decision.dispatch,
            workspace=self._sandbox.create(dispatch_id),
            attempt=1,
        )

    async def resume_dispatch(self, resumed: ResumedDispatch) -> None:
        """Run a dispatch a restart cut off again, in the sandbox its first attempt made."""
        await self._run(
            resumed.space,
            resumed.dispatch_id,
            resumed.decision_id,
            resumed.request,
            workspace=self._sandbox.reopen(resumed.dispatch_id),
            attempt=resumed.attempt,
        )

    async def _run(
        self,
        space: str,
        dispatch_id: str,
        decision_id: str,
        dispatch: DispatchRequest,
        *,
        workspace: Path,
        attempt: int | None = None,
    ) -> None:
        await self._core.dispatch_status(
            space, dispatch_id, DispatchStatus.RUNNING, attempt=attempt
        )
        envelope = DispatchEnvelope(
            dispatch_id=dispatch_id,
            space=space,
            goal=dispatch.goal,
            completion_criteria=dispatch.completion_criteria,
            context=dispatch.context,
            tool_scope=dispatch.tool_scope,
            budget=dispatch.budget,
            deadline=dispatch.deadline,
            stop_conditions=dispatch.stop_conditions,
            workspace=workspace,
            sensitivity=dispatch.sensitivity,
            difficulty=dispatch.difficulty,
            transcript=await self._transcript(space, dispatch, dispatch_id),
            preferred_engine=dispatch.preferred_engine,
            preferred_trust_generation=dispatch.preferred_trust_generation,
            work=dispatch.work,
            instructions=MISSION_FRAMING,
            answer_schema=MISSION_ANSWER_SCHEMA,
        )
        result = await run_dispatch(
            self._harness,
            envelope,
            clock=self._clock,
            sleep=self._sleep,
            profiling=self._profiling,
        )
        if result.outcome is DispatchOutcome.COMPLETED and result.artifacts:
            try:
                artifacts = await self._store_artifacts(space, workspace, result)
            except Exception as exc:
                # A successful agent report is not a successful handoff if its files cannot
                # be retained. Never turn cancellation into a failed result.
                logger.exception("could not persist artifacts for dispatch %s", dispatch_id)
                result = replace(
                    result,
                    outcome=DispatchOutcome.FAILED,
                    report=f"Mission artifact persistence failed ({type(exc).__name__}).",
                    evidence=(*result.evidence, "PPMA could not retain the mission artifacts"),
                    artifacts=(),
                    proposed_delta=None,
                    report_for_worker=None,
                )
                artifacts = []
            await self._core.dispatch_status(
                space, dispatch_id, DispatchStatus.REVIEWING, artifacts=artifacts
            )
        else:
            await self._core.dispatch_status(space, dispatch_id, DispatchStatus.REVIEWING)
        # The suppression sits outside the span: a review that failed was logged and recorded by
        # the lane, but the span must still close as an error rather than as an ok stage whose
        # only trace of the failure is a log line (F25).
        # One statement, so the span closes before the suppression: the ordering of ``__exit__``
        # calls is what makes the stage an error rather than an ok one (F25).
        with (
            contextlib.suppress(Exception),
            self._profiler.span("dispatch.review", component=Component.DISPATCH),
        ):
            review = self._dispatches.submit(
                LaneItem(
                    trigger=DispatchResultTrigger(
                        space=space,
                        dispatch_id=dispatch_id,
                        decision_id=decision_id,
                        result=result,
                    )
                )
            )
            await review
        if await self._final(space, dispatch_id):
            await asyncio.to_thread(self._sandbox.remove, dispatch_id)

    async def _store_artifacts(
        self, space: str, workspace: Path, result: DispatchResult
    ) -> list[dict[str, Any]]:
        """Retain proposal files through Core before review can reclaim their workspace."""
        artifacts = []
        root = workspace.resolve()
        for artifact in result.artifacts:
            path = (workspace / artifact.path).resolve(strict=True)
            if not path.is_relative_to(root) or path.stat().st_size > 16 * 1024 * 1024:
                raise ValueError("artifact escapes its workspace or exceeds storage bound")
            data = await asyncio.to_thread(path.read_bytes)
            if len(data) > 16 * 1024 * 1024:
                raise ValueError("artifact exceeds storage bound")
            stored = await self._core.store_file(
                space,
                data,
                mime_type=artifact.mime_type or "application/octet-stream",
                origin_uri=artifact.path.as_posix(),
            )
            artifacts.append(
                {
                    "name": artifact.path.as_posix(),
                    "file_id": stored.file_id,
                    "description": artifact.description,
                }
            )
        return artifacts

    async def _transcript(
        self, space: str, dispatch: DispatchRequest, dispatch_id: str
    ) -> tuple[HistoryMessage, ...]:
        """The Worker checkpoint this mission replays (ADR-0041 point 2), or none.

        Only the Worker the Core started this very dispatch on: one whose ``running`` names
        another dispatch (or none) is not this mission's, and the mission runs fresh."""
        if self._state is None or dispatch.work is None:
            return ()
        record = await self._state.get(space, worker_record_key(dispatch.work))
        if record is None:
            return ()
        try:
            worker = parse_worker(record.value)
        except ValidationError:
            logger.warning("Worker record %s does not parse; the mission runs fresh", record.key)
            return ()
        if worker.running != dispatch_id:
            return ()
        return tuple(history(message) for message in worker.transcript)

    async def sweep(self, keep: Collection[str]) -> None:
        """Remove every workspace whose dispatch is final or unknown (leftovers, #455).

        Runs on start before any lane: ``keep`` names the dispatches a restart re-queued, and a
        dispatch any marked space still has in flight keeps its workspace too. Only ULID-named
        workspaces are touched; with no state to read, nothing is.
        """
        if self._state is None:
            return
        names = [
            name for name in await asyncio.to_thread(self._sandbox.workspaces) if _ULID.match(name)
        ]
        if not names:
            return
        in_flight = set(keep)
        marked = await self._state.list(records.SYSTEM_SPACE, prefix=records.SPACES_PREFIX)
        for space in marked:
            for record in await self._state.list(
                space.key.removeprefix(records.SPACES_PREFIX), prefix="dispatches/"
            ):
                if record.value.get("status") not in FINAL:
                    in_flight.add(record.key.removeprefix("dispatches/"))
            for task in await self._state.list(
                space.key.removeprefix(records.SPACES_PREFIX), prefix="mission_tasks/"
            ):
                if task.value.get("managed") and (
                    task.value.get("lifecycle") not in ("completed", "failed", "revoked")
                    or task.value.get("execution") not in ENDED_EXECUTION_VALUES
                ):
                    source = task.value.get("source_dispatch_id")
                    if isinstance(source, str):
                        in_flight.add(source)
        for name in names:
            if name not in in_flight:
                await asyncio.to_thread(self._sandbox.remove, name)
                logger.info("removed the workspace of finished dispatch %s", name)

    async def _final(self, space: str, dispatch_id: str) -> bool:
        """Whether the dispatch's record is final, so no run needs its workspace again."""
        if self._state is None:
            return False
        try:
            record = await self._state.get(space, records.dispatch_key(dispatch_id))
        except Exception:
            logger.exception("could not read dispatch %s; its workspace stays", dispatch_id)
            return False
        return record is not None and record.value.get("status") in FINAL
