"""Execution-control capabilities used to supervise a bounded mission attempt.

This is an internal Missions port, not the Core/Host message protocol. It deliberately models
stop confirmation separately from delivery or cancellation requests: only an observed stopped
attempt can resolve a pause.
"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from ppma.common.profiling import NULL_PROFILER, Component, Profiler


class ExecutionState(StrEnum):
    """Observable state of one delegated execution attempt."""

    RUNNING = "running"
    STOPPED = "stopped"
    UNKNOWN = "unknown"


class StopDisposition(StrEnum):
    """Result of asking an execution backend to stop an attempt."""

    ACCEPTED = "accepted"
    CONFIRMED_STOPPED = "confirmed_stopped"
    UNSUPPORTED = "unsupported"
    FAILED = "failed"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class StopRequest:
    """A stop request correlated to a single attempt and control message."""

    control_id: str
    dispatch_id: str
    attempt_id: str


@dataclass(frozen=True, slots=True)
class StopAcknowledgement:
    """Backend acknowledgement; acceptance alone does not prove termination."""

    control_id: str
    dispatch_id: str
    attempt_id: str
    disposition: StopDisposition


@dataclass(frozen=True, slots=True)
class StopConfirmation:
    """Outcome after requesting stop and reconciling observable execution state."""

    request: StopRequest
    state: ExecutionState
    reason: str | None = None
    inspections: int = 0

    @property
    def confirmed(self) -> bool:
        """Whether this exact execution attempt is known to have stopped."""
        return self.state is ExecutionState.STOPPED and self.reason is None


class ExecutionControl(Protocol):
    """Optional control surface implemented by inspectable mission harnesses."""

    async def stop(self, request: StopRequest) -> StopAcknowledgement: ...

    async def inspect(self, request: StopRequest) -> ExecutionState: ...


async def confirm_stop(
    control: ExecutionControl,
    request: StopRequest,
    *,
    timeout: float = 30.0,
    inspection_interval: float = 10.0,
    max_inspections: int = 3,
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    profiler: Profiler = NULL_PROFILER,
) -> StopConfirmation:
    """Request stop, then confirm the same attempt has stopped.

    Stale acknowledgements, unsupported stop, inspection errors and exhausted deadlines all
    remain explicitly unconfirmed. A delivery acknowledgement or accepted stop request never
    suffices to claim pause completion.
    """
    with profiler.span("missions.stop_confirm", component=Component.MISSIONS):
        return await _confirm_stop(
            control,
            request,
            timeout=timeout,
            inspection_interval=inspection_interval,
            max_inspections=max_inspections,
            sleep=sleep,
        )


async def _confirm_stop(
    control: ExecutionControl,
    request: StopRequest,
    *,
    timeout: float,
    inspection_interval: float,
    max_inspections: int,
    sleep: Callable[[float], Awaitable[None]],
) -> StopConfirmation:
    if timeout <= 0 or inspection_interval < 0 or max_inspections < 0:
        raise ValueError("stop confirmation limits must be non-negative and timeout positive")

    try:
        acknowledgement = await asyncio.wait_for(control.stop(request), timeout=timeout)
    except TimeoutError:
        return StopConfirmation(request, ExecutionState.UNKNOWN, "stop request timed out")
    except Exception as exc:
        return StopConfirmation(
            request, ExecutionState.UNKNOWN, f"stop request failed: {type(exc).__name__}"
        )

    if (
        acknowledgement.control_id != request.control_id
        or acknowledgement.dispatch_id != request.dispatch_id
        or acknowledgement.attempt_id != request.attempt_id
    ):
        return StopConfirmation(request, ExecutionState.UNKNOWN, "stale stop acknowledgement")
    if acknowledgement.disposition is StopDisposition.UNSUPPORTED:
        return StopConfirmation(request, ExecutionState.UNKNOWN, "stop unsupported")
    if acknowledgement.disposition is StopDisposition.FAILED:
        return StopConfirmation(request, ExecutionState.UNKNOWN, "stop failed")
    if acknowledgement.disposition is StopDisposition.UNKNOWN:
        return StopConfirmation(request, ExecutionState.UNKNOWN, "stop outcome unknown")
    if acknowledgement.disposition is StopDisposition.CONFIRMED_STOPPED:
        return StopConfirmation(request, ExecutionState.STOPPED)

    inspections = 0
    for attempt in range(max_inspections):
        if attempt:
            await sleep(inspection_interval)
        try:
            state = await asyncio.wait_for(control.inspect(request), timeout=timeout)
        except TimeoutError:
            state = ExecutionState.UNKNOWN
        except Exception:
            state = ExecutionState.UNKNOWN
        inspections += 1
        if state is ExecutionState.STOPPED:
            return StopConfirmation(request, state, inspections=inspections)
        if state is ExecutionState.RUNNING:
            continue

    return StopConfirmation(
        request,
        ExecutionState.UNKNOWN,
        "execution termination could not be confirmed",
        inspections=inspections,
    )
