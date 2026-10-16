"""Dispatch lifecycle: a DISPATCH decision becomes a bounded sandboxed run (ARCHITECTURE.md §2).

After ``core.handle`` returns a DISPATCH decision, the Runtime runs
``DispatchRunner.start_dispatch`` as a
background task. It advances the dispatch to running, runs the harness in a fresh sandbox, marks the
dispatch reviewing, then submits the staged result to the dispatches lane so the Core reviews it.
The worker
enforces the budget and stages a proposal; nothing here commits state (invariant 4).
"""

from collections.abc import Callable
from datetime import UTC, datetime

from ppma.core.core import EpistemicCore
from ppma.core.decisions import ActivationDecision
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
        core: EpistemicCore,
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
        dispatch = decision.dispatch
        await self._core.dispatch_status(space, dispatch_id, DispatchStatus.RUNNING)
        envelope = DispatchEnvelope(
            dispatch_id=dispatch_id,
            goal=dispatch.goal,
            completion_criteria=dispatch.completion_criteria,
            context=dispatch.context,
            tool_scope=dispatch.tool_scope,
            budget=dispatch.budget,
            deadline=dispatch.deadline,
            stop_conditions=dispatch.stop_conditions,
            workspace=self._sandbox.create(dispatch_id),
        )
        result = await run_dispatch(self._harness, envelope, clock=self._clock, sleep=self._sleep)
        await self._core.dispatch_status(space, dispatch_id, DispatchStatus.REVIEWING)
        self._dispatches.submit_detached(
            LaneItem(
                trigger=DispatchResultTrigger(
                    space=space,
                    dispatch_id=dispatch_id,
                    decision_id=decision.decision_id,
                    result=result,
                )
            )
        )
