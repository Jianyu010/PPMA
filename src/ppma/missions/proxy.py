"""Missions-side mailbox facade over the task manager.

The Host adapter owns decoding the shared protocol into these internal value objects. This module
does not define a second wire schema or accept direct app traffic.
"""

import asyncio
import logging
from dataclasses import dataclass
from functools import partial

from ppma.common.profiling import NO_PROFILING, Component, ProfilingWiring, TraceLink
from ppma.missions.roots import detached_root
from ppma.missions.task_manager import (
    InputDeliveryResult,
    TaskControl,
    TaskControlResult,
    TaskInput,
    TaskManager,
    TaskSnapshot,
)

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class InboxReceipt:
    """Missions mailbox receipt; it never means execution processed the message."""

    message_id: str
    status: str
    duplicate: bool = False
    reason: str | None = None


class MissionProxy:
    """Accept Host-authorized controls, snapshots and event copies for Missions."""

    def __init__(self, manager: TaskManager, *, profiling: ProfilingWiring = NO_PROFILING) -> None:
        self._manager = manager
        self._profiler = profiling.profiler
        self._controls: dict[tuple[str, str, str], asyncio.Task[TaskControlResult]] = {}
        self._control_bodies: dict[
            tuple[str, str, str], tuple[asyncio.Task[TaskControlResult], TaskControl]
        ] = {}

    def apply_snapshot(self, snapshot: TaskSnapshot) -> bool:
        """Refresh the manager's committed-state cache without triggering execution."""
        return self._manager.apply_snapshot(snapshot)

    async def deliver_control(self, control: TaskControl) -> InboxReceipt:
        """Accept a committed control and process it asynchronously.

        The Core retains the control until the manager reports its correlated result. If this
        process exits after the receipt, Host recovery may safely redeliver the same control ID.
        """
        key = (control.space, control.task_id, control.control_id)
        with self._profiler.span("missions.proxy.submit", component=Component.MISSIONS):
            pending = self._controls.get(key)
            if pending is not None and not pending.done():
                accepted = self._control_bodies.get(key)
                if accepted is not None and accepted[1] != control:
                    return InboxReceipt(
                        control.control_id,
                        "rejected",
                        reason=(
                            "idempotency_conflict: control ID conflicts with an in-flight request"
                        ),
                    )
                return InboxReceipt(control.control_id, "received", duplicate=True)
            task = asyncio.create_task(self._handle(control, self._profiler.capture()))
            self._controls[key] = task
            self._control_bodies[key] = (task, control)
            task.add_done_callback(partial(self._control_done, key))
            return InboxReceipt(control.control_id, "received")

    async def _handle(self, control: TaskControl, link: TraceLink | None) -> TaskControlResult:
        """Handle one accepted control in its own root trace, linked to its submission."""
        with detached_root(self._profiler, "missions.control", link):
            return await self._manager.handle(control)

    async def deliver_input(self, space: str, message: TaskInput) -> InputDeliveryResult:
        """Accept an event input or report that it must remain pending for a later turn."""
        return await self._manager.deliver_input(space, message)

    async def drain(self) -> None:
        """Wait for controls already accepted by this process to report their outcomes."""
        pending = tuple(self._controls.values())
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    def _control_done(
        self, key: tuple[str, str, str], task: asyncio.Task[TaskControlResult]
    ) -> None:
        if self._controls.get(key) is task:
            self._controls.pop(key, None)
        accepted = self._control_bodies.get(key)
        if accepted is not None and accepted[0] is task:
            self._control_bodies.pop(key, None)
        if task.cancelled():
            logger.warning("mission control processing was cancelled for task %s", key[1])
            return
        error = task.exception()
        if error is not None:
            logger.error(
                "mission control processing failed for task %s (%s)",
                key[1],
                type(error).__name__,
                exc_info=error,
            )
