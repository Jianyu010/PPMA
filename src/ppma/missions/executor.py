"""Run and supervise bounded mission attempts behind an injectable execution port."""

import asyncio
import logging
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime

from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring, TraceLink
from ppma.hyper_agent.ports.harness import (
    DispatchOutcome,
    DispatchResult,
    Harness,
)
from ppma.hyper_agent.ports.types import ModelProvenance, Usage
from ppma.missions.execution import (
    ExecutionState,
    StopAcknowledgement,
    StopDisposition,
    StopRequest,
)
from ppma.missions.roots import detached_root
from ppma.missions.task_manager import ExecutionBinding, TaskInput
from ppma.missions.worker import run_dispatch

logger = logging.getLogger(__name__)

AttemptKey = tuple[str, str]
MAX_RETAINED_STATES = 1024
MAX_PENDING_RESULTS = 1024
ResultSink = Callable[[ExecutionBinding, DispatchResult], Awaitable[None]]
InputSink = Callable[[ExecutionBinding, TaskInput], Awaitable[bool]]


class PendingResultOverflowError(RuntimeError):
    """Raised when failed result proposals exceed the bounded retry queue."""


class MissionExecutor:
    """Own live asyncio handles for attempts while keeping results as Core proposals.

    The executor does not own task state or retry failed execution. A Host-provided ``result_sink``
    must hand each terminal proposal to the normal Core review path.
    """

    def __init__(
        self,
        harness: Harness,
        result_sink: ResultSink,
        *,
        input_sink: InputSink | None = None,
        stop_timeout: float = 30.0,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        on_finished: Callable[[], None] = lambda: None,
        profiling: ProfilingWiring = NO_PROFILING,
    ) -> None:
        if stop_timeout <= 0:
            raise ValueError("stop_timeout must be positive")
        self._harness = harness
        self._profiling = profiling
        self._profiler = profiling.profiler
        self._result_sink = result_sink
        self._input_sink = input_sink
        self._stop_timeout = stop_timeout
        self._clock = clock
        self._on_finished = on_finished
        self._runs: dict[AttemptKey, asyncio.Task[None]] = {}
        self._states: OrderedDict[AttemptKey, ExecutionState] = OrderedDict()
        self._bindings: dict[AttemptKey, ExecutionBinding] = {}
        self._pending_results: OrderedDict[AttemptKey, tuple[ExecutionBinding, DispatchResult]] = (
            OrderedDict()
        )
        self._result_lock = asyncio.Lock()
        self._submitting_results: set[AttemptKey] = set()

    async def start(self, binding: ExecutionBinding) -> None:
        """Start one attempt exactly once in this process; no automatic retry is performed."""
        key = self._key(binding.dispatch_id, binding.attempt_id)
        if key in self._runs or key in self._states:
            raise RuntimeError("execution attempt already exists")
        if len(self._runs) + len(self._pending_results) >= MAX_PENDING_RESULTS:
            raise PendingResultOverflowError(
                f"mission executor capacity is full ({MAX_PENDING_RESULTS} active or "
                "pending attempts)"
            )
        if binding.envelope.dispatch_id != binding.dispatch_id:
            raise ValueError("execution binding dispatch ID does not match its envelope")
        self._bindings[key] = binding
        self._states[key] = ExecutionState.RUNNING
        link = self._profiler.capture()
        self._runs[key] = asyncio.create_task(self._run(key, binding, link))

    async def stop(self, request: StopRequest) -> StopAcknowledgement:
        """Cancel the owned run and await its cancellation boundary before confirming stopped."""
        key = self._key(request.dispatch_id, request.attempt_id)
        task = self._runs.get(key)
        binding = self._bindings.get(key)
        if task is None:
            disposition = (
                StopDisposition.CONFIRMED_STOPPED
                if self._states.get(key) is ExecutionState.STOPPED
                else StopDisposition.UNKNOWN
            )
            return self._ack(request, disposition)
        if task.done():
            state = self._states.get(key, ExecutionState.UNKNOWN)
            disposition = (
                StopDisposition.CONFIRMED_STOPPED
                if state is ExecutionState.STOPPED
                else StopDisposition.UNKNOWN
            )
            return self._ack(request, disposition)

        execution_already_ended = self._states.get(key) is ExecutionState.STOPPED
        if execution_already_ended:
            # The child has ended. A parked proposal is a separate durable-delivery obligation,
            # never a reason to delay or falsify physical stop confirmation. Do not cancel it.
            return self._ack(request, StopDisposition.CONFIRMED_STOPPED)

        task.cancel()
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=self._stop_timeout)
        except asyncio.CancelledError:
            if not task.cancelled():
                # Cancellation belongs to the caller; it is not proof the child attempt stopped.
                raise
            self._states[key] = ExecutionState.STOPPED
            try:
                await self._report_stopped(key, binding)
            except PendingResultOverflowError:
                # Stop confirmation is independent of whether the bounded proposal queue has room.
                logger.exception("confirmed stop proposal could not fit in the pending queue")
            return self._ack(request, StopDisposition.CONFIRMED_STOPPED)
        except TimeoutError:
            return self._ack(request, StopDisposition.UNKNOWN)
        except Exception:
            self._states[key] = ExecutionState.UNKNOWN
            return self._ack(request, StopDisposition.UNKNOWN)
        self._states[key] = ExecutionState.STOPPED
        return self._ack(request, StopDisposition.CONFIRMED_STOPPED)

    async def inspect(self, request: StopRequest) -> ExecutionState:
        """Inspect a process-local attempt; absent handles stay unknown after restart."""
        key = self._key(request.dispatch_id, request.attempt_id)
        if self._states.get(key) is ExecutionState.STOPPED:
            return ExecutionState.STOPPED
        task = self._runs.get(key)
        if task is not None and not task.done():
            return ExecutionState.RUNNING
        return self._states.get(key, ExecutionState.UNKNOWN)

    def busy(self) -> bool:
        """Whether an execution or its final proposal is still being handled."""
        return bool(self._runs or self._pending_results)

    def owns_attempt(self, dispatch_id: str, attempt_id: str) -> bool:
        """Whether a live execution/result handle still owns this workspace."""
        return self._key(dispatch_id, attempt_id) in self._runs

    async def inject(self, dispatch_id: str, attempt_id: str, message: TaskInput) -> bool:
        """Pass live input to an injected channel only when the adapter supports it."""
        key = self._key(dispatch_id, attempt_id)
        if self._states.get(key) is not ExecutionState.RUNNING or self._input_sink is None:
            return False
        binding = self._bindings.get(key)
        if binding is None:
            return False
        return await self._input_sink(binding, message)

    async def close(self) -> None:
        """Stop all locally owned attempts and wait for bounded cancellation reconciliation."""
        requests = [
            StopRequest(f"shutdown:{attempt}", dispatch, attempt)
            for dispatch, attempt in self._runs
            if self._states.get((dispatch, attempt)) is ExecutionState.RUNNING
        ]
        for request in requests:
            await self.stop(request)
        await self.retry_pending_results()

    async def retry_pending_results(self) -> int:
        """Retry proposals whose Host/Core sink did not durably accept them."""
        delivered = 0
        for _key, (binding, result) in tuple(self._pending_results.items()):
            if await self._send_result(binding, result):
                delivered += 1
        return delivered

    async def _run(
        self, key: AttemptKey, binding: ExecutionBinding, link: TraceLink | None
    ) -> None:
        """Run one attempt inside its own finite root, linked to the control that started it."""
        with detached_root(self._profiler, "missions.execution", link):
            try:
                try:
                    result = await run_dispatch(
                        self._harness,
                        binding.envelope,
                        clock=self._clock,
                        profiling=self._profiling,
                    )
                except asyncio.CancelledError:
                    self._states[key] = ExecutionState.STOPPED
                    raise
                except Exception:
                    logger.exception("mission attempt ended without a staged dispatch result")
                    self._states[key] = ExecutionState.UNKNOWN
                    return
                self._states[key] = ExecutionState.STOPPED
                try:
                    await self._send_result(binding, result)
                except PendingResultOverflowError:
                    self._states[key] = ExecutionState.UNKNOWN
                    logger.exception("mission result proposal exceeded the bounded retry queue")
            finally:
                self._forget_live_handles(key)
                self._on_finished()

    async def _report_stopped(self, key: AttemptKey, binding: ExecutionBinding | None) -> None:
        if binding is None:
            return
        result = DispatchResult(
            dispatch_id=binding.dispatch_id,
            outcome=DispatchOutcome.STOPPED,
            report="",
            evidence=(),
            artifacts=(),
            log="execution stopped by a confirmed lifecycle control",
            proposed_delta=None,
            usage=Usage(),
            provenance=ModelProvenance(
                adapter=self._harness.name,
                model=None,
                at=self._clock(),
            ),
        )
        await self._send_result(binding, result)

    async def _send_result(self, binding: ExecutionBinding, result: DispatchResult) -> bool:
        key = self._key(binding.dispatch_id, binding.attempt_id)
        async with self._result_lock:
            if key in self._submitting_results:
                return False  # One in-flight proposal per attempt; a retry never duplicates it.
            if (
                key not in self._pending_results
                and len(self._pending_results) >= MAX_PENDING_RESULTS
            ):
                raise PendingResultOverflowError(
                    f"pending result queue is full ({MAX_PENDING_RESULTS}); "
                    f"proposal for {binding.dispatch_id}/{binding.attempt_id} was not retained"
                )
            self._pending_results[key] = (binding, result)
            self._pending_results.move_to_end(key)
            self._submitting_results.add(key)
        try:
            # The Host must durably stage the result; model review is a separate obligation.
            # No executor-wide lock is held across this potentially slow external await.
            with self._profiler.span("missions.result_submit", component=Component.MISSIONS):
                await self._result_sink(binding, result)
        except Exception:
            logger.exception("could not submit mission result proposal for Core review")
            return False
        else:
            self._pending_results.pop(key, None)
            return True
        finally:
            # Cancellation also leaves the bounded proposal in the retry queue.
            self._submitting_results.discard(key)

    def _forget_live_handles(self, key: AttemptKey) -> None:
        """Drop finished Task/envelope references while retaining bounded stop evidence."""
        self._runs.pop(key, None)
        self._bindings.pop(key, None)
        self._states.move_to_end(key)
        while len(self._states) > MAX_RETAINED_STATES:
            candidate = next(
                (
                    item
                    for item, state in self._states.items()
                    if state is not ExecutionState.RUNNING
                    and item not in self._runs
                    and item not in self._pending_results
                ),
                None,
            )
            if candidate is None:
                break
            self._states.pop(candidate, None)

    def _ack(self, request: StopRequest, disposition: StopDisposition) -> StopAcknowledgement:
        return StopAcknowledgement(
            request.control_id,
            request.dispatch_id,
            request.attempt_id,
            disposition,
        )

    @staticmethod
    def _key(dispatch_id: str, attempt_id: str) -> AttemptKey:
        if not dispatch_id or not attempt_id:
            raise ValueError("dispatch and attempt IDs must be non-empty")
        return dispatch_id, attempt_id
