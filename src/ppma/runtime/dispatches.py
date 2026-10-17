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
"""

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

from ppma.core.core import Core, ResumedDispatch
from ppma.core.decisions import ActivationDecision, DispatchRequest
from ppma.core.triggers import DispatchResultTrigger
from ppma.hyper_agent.ports.harness import DispatchEnvelope, Harness
from ppma.missions.sandbox import Sandbox
from ppma.missions.worker import run_dispatch
from ppma.runtime.lanes import LaneItem, Lanes
from ppma.runtime.timers.activation import Sleeper, default_sleep
from ppma_contracts.dispatches import DispatchStatus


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
    ) -> None:
        self._core = core
        self._harness = harness
        self._sandbox = sandbox
        self._dispatches = lanes["dispatches"]
        self._clock = clock
        self._sleep = sleep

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
            goal=dispatch.goal,
            completion_criteria=dispatch.completion_criteria,
            context=dispatch.context,
            tool_scope=dispatch.tool_scope,
            budget=dispatch.budget,
            deadline=dispatch.deadline,
            stop_conditions=dispatch.stop_conditions,
            workspace=workspace,
            sensitivity=dispatch.sensitivity,
        )
        result = await run_dispatch(self._harness, envelope, clock=self._clock, sleep=self._sleep)
        await self._core.dispatch_status(space, dispatch_id, DispatchStatus.REVIEWING)
        self._dispatches.submit_detached(
            LaneItem(
                trigger=DispatchResultTrigger(
                    space=space,
                    dispatch_id=dispatch_id,
                    decision_id=decision_id,
                    result=result,
                )
            )
        )
