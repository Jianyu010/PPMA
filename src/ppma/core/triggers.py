"""What starts a ``Core.handle``, and the budget it runs under (ADR-0009).

``Core.handle(trigger, profile)`` is the single reasoning entry point. A user question and
a self-posed question are the same call with a different ``Trigger``; latency, routing and
streaming differ only through the ``Profile`` that the Runtime lane supplies.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from ppma.hyper_agent.ports.harness import DispatchResult
from ppma.hyper_agent.ports.tasks import check_route_key
from ppma_contracts.converse import ConverseRequest
from ppma_contracts.envelope import Message


@dataclass(frozen=True, slots=True)
class EventTrigger:
    """A message already recorded in the ledger (app event, or a ``command.outcome``)."""

    space: str
    seq: int
    message: Message
    reread: bool = False
    """Owner-requested replay of an engine-refused event, not a new inbound event (#560)."""


@dataclass(frozen=True, slots=True)
class UserMessageTrigger:
    """A converse turn. ``turn_id`` is the ledger message id of the recorded user turn.

    ``deadline`` is the absolute instant the reply must be answered or explicitly given up by
    (#773 §15): the interactive bound starts when the server accepts the request, so time spent
    queued before this trigger ran is already subtracted. Every ask and check of this one reply
    inherits it instead of taking a fresh bound; ``None`` leaves the reply unbounded.
    """

    space: str
    turn_id: str
    request: ConverseRequest
    deadline: datetime | None = None


@dataclass(frozen=True, slots=True)
class TimerTrigger:
    """One of PPMA's own timers fired (deadlines, command expiry, scheduled reviews)."""

    space: str
    timer_id: str
    fired_at: datetime
    payload: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class DispatchResultTrigger:
    """A bounded dispatch finished; its result is a proposal awaiting review (invariant 4)."""

    space: str
    dispatch_id: str
    decision_id: str
    result: DispatchResult


@dataclass(frozen=True, slots=True)
class SurfaceChangedTrigger:
    """An action phase over a committed surface diff; never performs event intake.

    ``causes`` names the unreviewed changes this pass reviews: the ledger ids of the events whose
    intake changed the surface, or ``timer:<timer_id>`` for a due hub action timer. Empty (as on
    recovery) reviews every unreviewed change.
    """

    space: str
    diff: tuple[str, ...]
    at: datetime
    version: int
    causes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ContinuationTrigger:
    """The rest of one event's ingestion, owed by an early Commander wake (#405).

    An event whose gate verdict committed with ``fast`` set has had its early response sent but
    not its extract and jurisdiction. The Runtime queues this trigger for it: in the same
    ``handle`` that committed the gate, so the Commander is scheduled first, and again on a
    restart for every event whose progress record still says ingestion is owed.
    """

    space: str
    event_id: str


SURFACE_TRIGGER_PREFIXES: tuple[str, ...] = (
    "surface/entries/",
    "surface/work/",
    "surface/wake/",
)
"""State-key prefixes whose change in a handled decision makes the Runtime queue a
``SurfaceChangedTrigger``: the entries, open work and
wake records (plan 2026-10-16 §9.1 rule 5)."""

COMMAND_EXPIRY = "command_expiry"
"""``TimerTrigger.payload["kind"]`` for a command that reached its deadline without an outcome."""


def command_expiry_trigger(space: str, command_id: str, fired_at: datetime) -> TimerTrigger:
    """The timer PPMA schedules per issued command, fired at its deadline (ADR-0011)."""
    return TimerTrigger(
        space,
        timer_id=f"expiry:{command_id}",
        fired_at=fired_at,
        payload={"kind": COMMAND_EXPIRY, "command_id": command_id},
    )


Trigger = (
    EventTrigger
    | UserMessageTrigger
    | TimerTrigger
    | DispatchResultTrigger
    | SurfaceChangedTrigger
    | ContinuationTrigger
)


@dataclass(frozen=True, slots=True)
class Profile:
    """Execution budget for one ``handle``; each Runtime lane has a default profile.

    ``routing`` maps a port task key (e.g. ``"converse.reply"``) to an adapter name, overriding
    bootstrap's defaults. ``stream`` asks the Core to emit reply text as it is produced.
    ``urgent`` lets the lane's events into a space's ingest lock before waiting background work:
    a user is waiting on them (#688).
    """

    name: str
    latency_budget_s: float
    stream: bool = False
    cost_cap_usd: float | None = None
    routing: Mapping[str, str] = field(default_factory=dict)
    urgent: bool = False

    def __post_init__(self) -> None:
        for key in self.routing:
            check_route_key(key)


INTERACTIVE = Profile(name="interactive", latency_budget_s=10.0, stream=True, urgent=True)
BACKGROUND = Profile(name="background", latency_budget_s=120.0)
DISPATCHES = Profile(name="dispatches", latency_budget_s=300.0)

RESPONSES = Profile(name="responses", latency_budget_s=30.0)
"""Reserved Commander capacity so slow intake cannot occupy every response worker (#405)."""
