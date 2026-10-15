"""Diagnostic activity board: what the demo Runtime is doing right now (PPMA#116).

The board is demo-only scenery. ``bootstrap`` builds one per generation and hands it to the
:class:`~ppma.runtime.service.Runtime`; ``/_demo/reset`` builds a fresh board with the rest of the
take. The Runtime asks it to record an :class:`Activity` as a lane starts handing a trigger to the
Epistemic Core and to close it when that call returns. It is **diagnostic, never authoritative**: it
reads (never writes) the stores and holds no persistence write port. With no board wired the Runtime
behaves exactly as before.

Per space the board allocates a 1-based ascending ``seq``, keeps the last 20 activities and reports
``head`` (the newest ``seq`` started in this take). ``snapshot`` renders the status payload the
``GET /_demo/status`` route serves: ``working`` while an activity runs, else ``waiting`` while a
command or dispatch is outstanding (or a lane is backing off a transient failure), else ``idle``.
A retrying lane adds one ``retry`` entry to ``waiting_for`` naming its trigger, lane and error
class.
"""

import copy
import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from ppma.epistemic.core import Handled
from ppma.epistemic.triggers import (
    COMMAND_EXPIRY,
    DispatchResultTrigger,
    EventTrigger,
    SurfaceChangedTrigger,
    TimerTrigger,
    Trigger,
    UserMessageTrigger,
)
from ppma.persistence.read import StateReader
from ppma_contracts.dispatches import DispatchStatus
from ppma_contracts.standard import COMMAND_OUTCOME

LOG = logging.getLogger(__name__)

ACTIVITY_WINDOW = 20
"""How many of a space's most recent activities the board keeps for ``recent``."""

_COMMANDS = "commands/"
_LABELS = "calibration/labels/"
_DISPATCHES = "dispatches/"
_HUBS = "surface/hubs/"
_IN_FLIGHT = (DispatchStatus.QUEUED, DispatchStatus.RUNNING, DispatchStatus.REVIEWING)
_SUMMARY_LIMIT = 72
_READ_ATTEMPTS = 5

Snapshot = dict[str, Any]
"""The rendered ``/_demo/status`` body fields the board owns (state, current, waiting_for, …)."""


def _clip(text: str, limit: int = _SUMMARY_LIMIT) -> str:
    """Collapse whitespace and clip a viewer-facing summary to ``limit`` characters."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "\u2026"


@dataclass(slots=True)
class _Retrying:
    """A trigger whose lane is backing off a transient failure: rendered as a ``retry`` wait."""

    trigger: Trigger
    lane: str | None
    attempt: int
    max_attempts: int
    delay: float
    error: str
    since: datetime


@dataclass(slots=True)
class Activity:
    """One trigger a lane handed to the Core: the running record the board renders."""

    seq: int
    phase: str
    lane: str | None
    trigger_kind: str
    trigger_ref: str | None
    hub_id: str | None
    summary: str
    started_at: datetime
    started_wall: datetime
    ended_wall: datetime | None = None
    decision_id: str | None = None
    activation: str | None = None
    label_pending: bool = False
    """The hub's name is still to be read into ``summary`` (done best-effort by ``snapshot``)."""

    def render(self) -> Snapshot:
        """The JSON-ready shape of one activity (``started_at``/``started_wall`` ISO strings)."""
        return {
            "seq": self.seq,
            "phase": self.phase,
            "lane": self.lane,
            "trigger": {"kind": self.trigger_kind, "ref": self.trigger_ref},
            "hub_id": self.hub_id,
            "summary": self.summary,
            "started_at": self.started_at.isoformat(),
            "started_wall": self.started_wall.isoformat(),
            "ended_wall": self.ended_wall.isoformat() if self.ended_wall is not None else None,
            "decision_id": self.decision_id,
            "activation": self.activation,
        }


class DemoActivity:
    """Per-space activity board for the demo stage (diagnostic; reads only).

    ``sim_clock`` and ``wall_clock`` are injected so tests are deterministic: ``sim_clock`` is the
    take's :class:`~ppma.runtime.demo_clock.DemoClock` (activity and wait instants), ``wall_clock``
    is a real UTC clock (when a call actually returned). ``state`` is only read, to report
    outstanding commands/dispatches and to name the hub an action pass reviews.
    """

    def __init__(
        self,
        *,
        sim_clock: Callable[[], datetime],
        wall_clock: Callable[[], datetime],
        state: StateReader | None = None,
        window: int = ACTIVITY_WINDOW,
    ) -> None:
        self._sim_clock = sim_clock
        self._wall_clock = wall_clock
        self._state = state
        self._window = window
        self._recent: dict[str, list[Activity]] = {}
        self._running: dict[str, dict[int, Activity]] = {}
        self._heads: dict[str, int] = {}
        self._retrying: dict[str, dict[int, _Retrying]] = {}

    # ------------------------------------------------------------------ record
    def start(self, trigger: Trigger, lane: str | None) -> Activity:
        """Record a running activity for a trigger a lane is handing to the Core.

        Synchronous and store-free: the board is diagnostic, so it must never delay (or, by
        failing, stop) the hand-off. A hub's name is read later, best-effort, by ``snapshot``.
        """
        space = trigger.space
        kind, ref = self._identify(trigger)
        hub_id = self._hub_id(trigger)
        seq = self._heads.get(space, 0) + 1
        self._heads[space] = seq
        activity = Activity(
            seq=seq,
            phase=self._phase(trigger),
            lane=lane,
            trigger_kind=kind,
            trigger_ref=ref,
            hub_id=hub_id,
            summary=self._summary(trigger),
            started_at=self._sim_clock(),
            started_wall=self._wall_clock(),
            label_pending=isinstance(trigger, SurfaceChangedTrigger) and hub_id is not None,
        )
        # History is strictly the newest ``window`` by seq; running activities are tracked on
        # their own, so one that runs long is still reported as working (and never pushes a
        # newer one out of the history).
        recent = self._recent.setdefault(space, [])
        recent.append(activity)
        del recent[: max(0, len(recent) - self._window)]
        self._running.setdefault(space, {})[seq] = activity
        return activity

    def finish(self, activity: Activity, handled: Handled | None) -> None:
        """Close ``activity``: stamp the wall end and, when it committed, its decision and kind."""
        activity.ended_wall = self._wall_clock()
        if handled is not None:
            activity.decision_id = handled.decision.decision_id
            activity.activation = handled.decision.kind.value
        for running in self._running.values():
            if running.get(activity.seq) is activity:
                del running[activity.seq]
                break

    def retrying(
        self,
        trigger: Trigger,
        lane: str | None,
        attempt: int,
        max_attempts: int,
        delay: float,
        exc: BaseException,
    ) -> None:
        """Record that ``trigger``'s lane is backing off before attempt ``attempt + 1``.

        Synchronous and store-free like ``start``: the board is diagnostic. Only the exception's
        class name is kept (its message may carry URLs or secrets, and this is viewer-facing).
        """
        self._retrying.setdefault(trigger.space, {})[id(trigger)] = _Retrying(
            trigger=trigger,
            lane=lane,
            attempt=attempt,
            max_attempts=max_attempts,
            delay=delay,
            error=type(exc).__name__,
            since=self._wall_clock(),
        )

    def retry_done(self, trigger: Trigger) -> None:
        """Clear a trigger's retry entry once its backoff wait elapsed (success or next attempt)."""
        retrying = self._retrying.get(trigger.space)
        if retrying is not None:
            retrying.pop(id(trigger), None)

    # ------------------------------------------------------------------ read
    async def snapshot(self, space: str) -> Snapshot:
        """Render status fields for ``space`` (state precedence working > waiting > idle)."""
        # Read the stores first; then render every in-memory field in one synchronous step, so
        # an activity starting or finishing during the read cannot split the snapshot.
        #
        # One instant, by construction (single event loop): `_waiting_for` retries until the state
        # version did not move across its reads, and from its final version check to the return
        # below there is no `await`, so no commit and no board change can interleave. An outcome's
        # activity is finished only after its commit, so a finished outcome is never rendered next
        # to its command still waiting. Keep this tail free of `await`.
        await self._label_hubs(space)
        waiting_for, failed_dispatches = await self._waiting_for(space)
        waiting_for += self._retry_waits(space)
        running = list(self._running.get(space, {}).values())
        # `recent` is strictly the newest `window`; an activity that has aged out of it while
        # still running is reported through `current` (and `state`) only.
        recent = self._recent.get(space, [])
        current = max(running, key=lambda item: item.seq).render() if running else None
        state = "working" if current is not None else ("waiting" if waiting_for else "idle")
        return {
            "state": state,
            "current": current,
            "waiting_for": waiting_for,
            "failed_dispatches": copy.deepcopy(failed_dispatches),
            "head": self._heads.get(space, 0),
            "recent": copy.deepcopy([activity.render() for activity in recent]),
        }

    # ------------------------------------------------------------------ cursor
    @staticmethod
    def _identify(trigger: Trigger) -> tuple[str, str | None]:
        if isinstance(trigger, EventTrigger):
            kind = "outcome" if trigger.message.type == COMMAND_OUTCOME else "event"
            return kind, trigger.message.id
        if isinstance(trigger, SurfaceChangedTrigger):
            return "surface", None
        if isinstance(trigger, TimerTrigger):
            return "timer", trigger.timer_id
        if isinstance(trigger, DispatchResultTrigger):
            return "dispatch", trigger.dispatch_id
        if isinstance(trigger, UserMessageTrigger):
            return "converse", trigger.turn_id
        return "other", None

    @staticmethod
    def _phase(trigger: Trigger) -> str:
        if isinstance(trigger, SurfaceChangedTrigger):
            return "action"
        if isinstance(trigger, TimerTrigger):
            return "expiry" if trigger.payload.get("kind") == COMMAND_EXPIRY else "timer"
        if isinstance(trigger, DispatchResultTrigger):
            return "dispatch_review"
        if isinstance(trigger, UserMessageTrigger):
            return "converse"
        if isinstance(trigger, EventTrigger):
            return "intake"
        return "other"

    @staticmethod
    def _hub_id(trigger: Trigger) -> str | None:
        if isinstance(trigger, SurfaceChangedTrigger):
            for key in trigger.diff:
                if key.startswith(_HUBS):
                    return key.removeprefix(_HUBS)
            return None
        if isinstance(trigger, TimerTrigger):
            hub_id = trigger.payload.get("hub_id")
            return str(hub_id) if hub_id else None
        return None

    async def _label_hubs(self, space: str) -> None:
        """Name the hub each action pass reviews (once each); a failed read keeps the default."""
        pending = [
            activity
            for activity in [*self._recent.get(space, []), *self._running.get(space, {}).values()]
            if activity.label_pending
        ]
        for activity in pending:
            activity.label_pending = False  # one attempt, even if two snapshots overlap
            try:
                label = await self._hub_label(space, activity.hub_id)
            except Exception:  # diagnostics only: a broken read never breaks /_demo/status
                LOG.warning("demo activity: could not read hub %s", activity.hub_id, exc_info=True)
                continue
            if label:
                activity.summary = f"reviewing {label}"

    def _summary(self, trigger: Trigger) -> str:
        if isinstance(trigger, EventTrigger):
            return f"taking in {trigger.message.type} from {trigger.message.source.app}"
        if isinstance(trigger, SurfaceChangedTrigger):
            return "reviewing the surface"
        if isinstance(trigger, TimerTrigger):
            kind = trigger.payload.get("kind")
            if kind == COMMAND_EXPIRY:
                return "checking a command deadline"
            return f"timer: {kind or 'scheduled'}"
        if isinstance(trigger, DispatchResultTrigger):
            return "reviewing dispatch result"
        if isinstance(trigger, UserMessageTrigger):
            return "answering a message"
        return "working"

    async def _hub_label(self, space: str, hub_id: str | None) -> str | None:
        if self._state is None or hub_id is None:
            return None
        record = await self._state.get(space, f"{_HUBS}{hub_id}")
        if record is None:
            return None
        summary = record.value.get("summary")
        return _clip(summary) if isinstance(summary, str) and summary else None

    # ------------------------------------------------------------------ waits
    def _retry_waits(self, space: str) -> list[Snapshot]:
        """One ``retry`` entry per trigger whose lane is backing off a transient failure.

        Reads only the board's in-memory set (no store), so it stays inside ``snapshot``'s single
        synchronous instant. The error is named by class only — never its message.
        """
        waits: list[Snapshot] = []
        for entry in self._retrying.get(space, {}).values():
            trigger_summary = self._summary(entry.trigger)
            waits.append(
                {
                    "kind": "retry",
                    "trigger": trigger_summary,
                    "lane": entry.lane,
                    "summary": (
                        f'retrying "{trigger_summary}" after a model-call failure '
                        f"(attempt {entry.attempt}/{entry.max_attempts}, "
                        f"next try in {entry.delay:g} s): {entry.error}"
                    ),
                    "since": entry.since.isoformat(),
                }
            )
        return waits

    async def _waiting_for(self, space: str) -> tuple[list[Snapshot], list[Snapshot]]:
        """Commands with no outcome yet (unexpired) and dispatches still running, via read ports.

        The labels, commands and dispatches are separate reads, so they are retried until the
        space's state version did not move across them: the result describes one version (a
        command settled mid-read is never reported as still waiting). Bounded; the last read
        wins if commits keep landing.
        """
        if self._state is None:
            return [], []
        waits: list[Snapshot] = []
        failures: list[Snapshot] = []
        for _ in range(_READ_ATTEMPTS):
            before = await self._state.version(space)
            waits, failures = await self._read_waits(self._state, space)
            if await self._state.version(space) == before:
                break
        return waits, failures

    async def _read_waits(
        self, state: StateReader, space: str
    ) -> tuple[list[Snapshot], list[Snapshot]]:
        now = self._sim_clock()
        settled = {
            record.key.removeprefix(_LABELS) for record in await state.list(space, prefix=_LABELS)
        }
        waits: list[Snapshot] = []
        for record in await state.list(space, prefix=_COMMANDS):
            command_id = record.key.removeprefix(_COMMANDS)
            if command_id in settled:
                continue
            expires_at = record.value.get("expires_at")
            if isinstance(expires_at, str) and datetime.fromisoformat(expires_at) <= now:
                continue
            waits.append(
                {
                    "kind": "command",
                    "id": command_id,
                    "target": record.value.get("target"),
                    "type": record.value.get("type"),
                    "since": record.value.get("issued_at"),
                    "expires_at": expires_at if isinstance(expires_at, str) else None,
                }
            )
        in_flight = {status.value for status in _IN_FLIGHT}
        failures: list[Snapshot] = []
        for record in await state.list(space, prefix=_DISPATCHES):
            if record.value.get("status") == "failed":
                failures.append(
                    {
                        "id": record.key.removeprefix(_DISPATCHES),
                        "title": record.value.get("title"),
                        "summary": record.value.get("summary"),
                        "diagnostics": record.value.get("diagnostics"),
                        "updated_at": record.updated_at.isoformat(),
                    }
                )
                continue
            if record.value.get("status") not in in_flight:
                continue
            waits.append(
                {
                    "kind": "dispatch",
                    "id": record.key.removeprefix(_DISPATCHES),
                    "title": record.value.get("title"),
                    "since": record.value.get("created_at"),
                }
            )
        failures.sort(key=lambda item: (item["updated_at"], item["id"]), reverse=True)
        return waits, failures[:ACTIVITY_WINDOW]
