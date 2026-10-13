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
command or dispatch is outstanding, else ``idle``.
"""

import copy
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

ACTIVITY_WINDOW = 20
"""How many of a space's most recent activities the board keeps for ``recent``."""

_COMMANDS = "commands/"
_LABELS = "calibration/labels/"
_DISPATCHES = "dispatches/"
_HUBS = "surface/hubs/"
_IN_FLIGHT = (DispatchStatus.QUEUED, DispatchStatus.RUNNING, DispatchStatus.REVIEWING)
_SUMMARY_LIMIT = 72

Snapshot = dict[str, Any]
"""The rendered ``/_demo/status`` body fields the board owns (state, current, waiting_for, …)."""


def _clip(text: str, limit: int = _SUMMARY_LIMIT) -> str:
    """Collapse whitespace and clip a viewer-facing summary to ``limit`` characters."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= limit:
        return collapsed
    return collapsed[: limit - 1].rstrip() + "\u2026"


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
        self._heads: dict[str, int] = {}

    # ------------------------------------------------------------------ record
    async def start(self, trigger: Trigger, lane: str | None) -> Activity:
        """Record a running activity for a trigger a lane just handed to the Core."""
        space = trigger.space
        kind, ref = self._identify(trigger)
        summary = await self._summary(trigger)
        # Allocate the seq and append in one synchronous step, after the only await: two starts
        # that overlap (a slow hub lookup) can then never land in ``recent`` out of seq order.
        seq = self._heads.get(space, 0) + 1
        self._heads[space] = seq
        activity = Activity(
            seq=seq,
            phase=self._phase(trigger),
            lane=lane,
            trigger_kind=kind,
            trigger_ref=ref,
            hub_id=self._hub_id(trigger),
            summary=summary,
            started_at=self._sim_clock(),
            started_wall=self._wall_clock(),
        )
        recent = self._recent.setdefault(space, [])
        recent.append(activity)
        self._trim(recent)
        return activity

    def _trim(self, recent: list[Activity]) -> None:
        """Keep the last ``window`` activities, evicting only finished ones (oldest first).

        An activity still running is never evicted, however many newer ones finish around it, so
        ``current`` keeps reporting it until it ends (the list may briefly exceed the window).
        """
        excess = len(recent) - self._window
        if excess <= 0:
            return
        evict = [activity for activity in recent if activity.ended_wall is not None][:excess]
        for activity in evict:
            recent.remove(activity)

    def finish(self, activity: Activity, handled: Handled | None) -> None:
        """Close ``activity``: stamp the wall end and, when it committed, its decision and kind."""
        activity.ended_wall = self._wall_clock()
        if handled is not None:
            activity.decision_id = handled.decision.decision_id
            activity.activation = handled.decision.kind.value
        for recent in self._recent.values():
            if activity in recent:
                self._trim(recent)  # it may have been held past the window while it ran
                break

    # ------------------------------------------------------------------ read
    async def snapshot(self, space: str) -> Snapshot:
        """Render status fields for ``space`` (state precedence working > waiting > idle)."""
        # Read the stores first; then render every in-memory field in one synchronous step, so
        # an activity starting or finishing during the read cannot split the snapshot.
        waiting_for = await self._waiting_for(space)
        recent = self._recent.get(space, [])
        running = [activity for activity in recent if activity.ended_wall is None]
        current = max(running, key=lambda item: item.seq).render() if running else None
        state = "working" if current is not None else ("waiting" if waiting_for else "idle")
        return {
            "state": state,
            "current": current,
            "waiting_for": waiting_for,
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

    async def _summary(self, trigger: Trigger) -> str:
        if isinstance(trigger, EventTrigger):
            return f"taking in {trigger.message.type} from {trigger.message.source.app}"
        if isinstance(trigger, SurfaceChangedTrigger):
            label = await self._hub_label(trigger.space, self._hub_id(trigger))
            return f"reviewing {label}" if label else "reviewing the surface"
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
    async def _waiting_for(self, space: str) -> list[Snapshot]:
        """Commands with no outcome yet (unexpired) and dispatches still running, via read ports."""
        if self._state is None:
            return []
        now = self._sim_clock()
        settled = {
            record.key.removeprefix(_LABELS)
            for record in await self._state.list(space, prefix=_LABELS)
        }
        waits: list[Snapshot] = []
        for record in await self._state.list(space, prefix=_COMMANDS):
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
        for record in await self._state.list(space, prefix=_DISPATCHES):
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
        return waits
