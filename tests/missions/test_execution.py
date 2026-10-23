"""Execution stop reconciliation for Missions."""

import asyncio

from ppma.missions.execution import (
    ExecutionState,
    StopAcknowledgement,
    StopDisposition,
    StopRequest,
    confirm_stop,
)


class FakeControl:
    """Record stop calls and return a sequence of observed attempt states."""

    def __init__(
        self,
        states: tuple[ExecutionState, ...],
        *,
        disposition: StopDisposition = StopDisposition.ACCEPTED,
        stale_ack: bool = False,
    ) -> None:
        self.states = list(states)
        self.disposition = disposition
        self.stale_ack = stale_ack
        self.stop_calls = 0
        self.inspect_calls = 0

    async def stop(self, request: StopRequest) -> StopAcknowledgement:
        self.stop_calls += 1
        return StopAcknowledgement(
            control_id="stale" if self.stale_ack else request.control_id,
            dispatch_id=request.dispatch_id,
            attempt_id=request.attempt_id,
            disposition=self.disposition,
        )

    async def inspect(self, request: StopRequest) -> ExecutionState:
        del request
        self.inspect_calls += 1
        return self.states.pop(0) if self.states else ExecutionState.UNKNOWN


def _request() -> StopRequest:
    return StopRequest("control-1", "dispatch-1", "attempt-1")


def test_stop_is_confirmed_only_after_inspection_reports_stopped() -> None:
    control = FakeControl((ExecutionState.RUNNING, ExecutionState.STOPPED))
    confirmation = asyncio.run(confirm_stop(control, _request(), sleep=_no_wait))
    assert confirmation.confirmed
    assert confirmation.inspections == 2
    assert control.stop_calls == 1


def test_accepted_stop_without_confirmation_remains_unknown() -> None:
    control = FakeControl((ExecutionState.RUNNING, ExecutionState.UNKNOWN))
    confirmation = asyncio.run(confirm_stop(control, _request(), max_inspections=1, sleep=_no_wait))
    assert not confirmation.confirmed
    assert confirmation.state is ExecutionState.UNKNOWN
    assert confirmation.reason == "execution termination could not be confirmed"


def test_stale_stop_acknowledgement_does_not_inspect_or_confirm() -> None:
    control = FakeControl((ExecutionState.STOPPED,), stale_ack=True)
    confirmation = asyncio.run(confirm_stop(control, _request()))
    assert not confirmation.confirmed
    assert confirmation.reason == "stale stop acknowledgement"
    assert control.inspect_calls == 0


def test_unsupported_stop_is_explicit_and_never_claims_paused() -> None:
    control = FakeControl((), disposition=StopDisposition.UNSUPPORTED)
    confirmation = asyncio.run(confirm_stop(control, _request()))
    assert not confirmation.confirmed
    assert confirmation.reason == "stop unsupported"
    assert control.inspect_calls == 0


async def _no_wait(_: float) -> None:
    return None
