"""How readily PPMA acts on its own: the owner's proactivity dial, in five levels (#820).

The dial is one owner setting per space, ``settings/proactivity``: a number in ``[0, 1]`` that
the Core snaps to the nearest :data:`LEVELS` stop, so every stop changes something a user can see
and a test can pin. It is not a confidence threshold: command confidence still comes from the
separate calibration layer (``core.calibration``), and auto-execute versus ask stays the app's
(ADR-0006). A level sets the
three things that do decide how proactive PPMA is:

1. ``kinds``: which wake kinds reach the model (``None``: all). A wake left with none is
   recorded as held, with no model call (``facade.wake``); a plan's effect step is held at Off.
2. ``framing``: one line added to the ``command.decide`` framing (Balanced adds none, so the
   default path's prompt is unchanged).
3. ``asks_in_row``: the most ``ui.ask`` commands in a row (#494's cap, per level).

A user request is answered at every level (rule 2). The exit check still runs at every level,
since keeping or letting go of an entry is memory, not action; its ``act`` wake is filtered like
any other. With no record the level is Balanced, today's behavior. Only ``facade.proactivity``
writes the record, so learning never moves it (invariant 11).
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from ppma.core.decisions import Delta
from ppma.storage.ports.read import StateReader
from ppma_contracts.standard import UI_ASK, UI_DELIVER_BRIEF, UI_NOTIFY

PROACTIVITY_KEY = "settings/proactivity"
"""The space's dial: ``{value, set_at}`` (``value`` already snapped to a level)."""

HELD_PREFIX = "proactivity/held/"
"""One record per wake the dial held back, ``{at, kinds}``, kept for :data:`WINDOW`."""

FAST_WAKE = "fast_event"
"""``ingestor.progress.FAST_WAKE``, spelled here: the Commander imports this module, and the
ingestor package imports the Commander (a test pins the two equal)."""

WINDOW = timedelta(days=7)
"""How far back :func:`counts` looks, and how long a held record is kept."""

FOLLOW_THROUGH = frozenset(
    {
        "user_request",
        "answer",
        "outcome",
        "mission_report",
        # A watch's review continues work the owner already authorized (#170 review F12).
        "mission_watch",
        "plan_step",
        "unplaced",
        "flow_cleared",
        "missed",
        "worker_retired",
        # The app's record contradicts an effect a mission already proposed: finishing what is
        # out includes hearing that it did not hold (#774, #1810).
        "effect_contradicted",
        # ADR-0042: PPMA's own intake housekeeping, never a new matter for the user.
        "noise_pattern",
        "filter_probe",
    }
)
"""The wake kinds of work already out or asked for: what Quiet still decides on."""


@dataclass(frozen=True, slots=True)
class Level:
    """One stop of the dial."""

    value: float
    name: str
    summary: str
    """What the stop means, in one sentence the PPMA app shows."""
    kinds: frozenset[str] | None
    framing: str
    asks_in_row: int


LEVELS: tuple[Level, ...] = (
    Level(
        0.0,
        "off",
        "PPMA only answers what you ask it. It starts nothing on its own.",
        frozenset({"user_request"}),
        "Proactivity is off: answer the user's request and start nothing else.",
        1,
    ),
    Level(
        0.25,
        "quiet",
        "PPMA answers you and finishes work already under way, but opens nothing new.",
        FOLLOW_THROUGH,
        "Proactivity is quiet: act on what the user asked and continue work already out; do not "
        "open new matters or ask about things the user did not raise.",
        2,
    ),
    Level(
        0.5,
        "balanced",
        "PPMA acts when acting clearly helps you now.",
        None,
        "",
        3,
    ),
    Level(
        0.75,
        "active",
        "PPMA looks for next steps and takes or suggests them rather than wait.",
        None,
        "Proactivity is active: when something on the surface could use a next step, take or "
        "propose it rather than wait; ask when the step is the user's to decide.",
        4,
    ),
    Level(
        1.0,
        "eager",
        "PPMA moves every open matter forward, and asks you whenever a choice is yours.",
        None,
        "Proactivity is eager: for every open matter on the surface with no work out, take or "
        "propose a next step now; prefer acting to waiting, and ask when the choice is the "
        "user's.",
        5,
    ),
)

DEFAULT = LEVELS[2]
"""Balanced: the level of a space with no setting."""


def level(value: object) -> Level:
    """The stop nearest ``value``; ``ValueError`` outside ``[0, 1]`` (or not a number)."""
    if isinstance(value, bool) or not isinstance(value, int | float) or not 0.0 <= value <= 1.0:
        raise ValueError(f"proactivity must be a number in [0, 1]: {value!r}")
    number = float(value)
    return min(LEVELS, key=lambda stop: (abs(stop.value - number), stop.value))


def read(record: Mapping[str, Any] | None) -> tuple[Level, str | None]:
    """The level a stored record holds and when it was set (Balanced, ``None`` without one)."""
    if record is None:
        return DEFAULT, None
    try:
        found = level(record.get("value"))
    except ValueError:
        return DEFAULT, None
    set_at = record.get("set_at")
    return found, set_at if isinstance(set_at, str) else None


async def load(state: StateReader, space: str) -> Level:
    """The level in force in ``space`` (Balanced without a setting)."""
    record = await state.get(space, PROACTIVITY_KEY)
    return read(record.value if record is not None else None)[0]


def setting_delta(found: Level, *, at: datetime) -> Delta:
    """The ``settings/proactivity`` record for ``found``, set at ``at``."""
    return Delta(key=PROACTIVITY_KEY, value={"value": found.value, "set_at": at.isoformat()})


def allowed(found: Level, kinds: Iterable[str]) -> tuple[str, ...]:
    """The wake kinds ``found`` lets reach the model, in order.

    ``fast_event`` (#405) is how a wake runs, not why: it stays only beside a kind that is let
    through, so an early wake on a new matter is held like the late one would be.
    """
    kinds = tuple(kinds)
    if found.kinds is None:
        return kinds
    reasons = tuple(kind for kind in kinds if kind in found.kinds)
    if not reasons:
        return ()
    return tuple(kind for kind in kinds if kind in found.kinds or kind == FAST_WAKE)


def held_delta(decision_id: str, kinds: Iterable[str], *, at: datetime) -> Delta:
    """The record of one wake the dial held back."""
    return Delta(
        key=f"{HELD_PREFIX}{decision_id}", value={"at": at.isoformat(), "kinds": list(kinds)}
    )


def expired_held(held: Iterable[tuple[str, Mapping[str, Any]]], now: datetime) -> list[Delta]:
    """Deletions of the held records older than :data:`WINDOW` (``(key, value)`` pairs)."""
    return [
        Delta(key=key, value=None)
        for key, value in held
        if (at := _time(value.get("at"))) is None or at < now - WINDOW
    ]


def counts(
    commands: Iterable[Mapping[str, Any]],
    dispatches: Iterable[Mapping[str, Any]],
    held: Iterable[Mapping[str, Any]],
    now: datetime,
) -> dict[str, int]:
    """What PPMA did in the last :data:`WINDOW`: asks, notifications, other commands, missions,
    and the wakes the dial held back. Reads the ``commands/``, ``dispatches/`` and held records."""
    since = now - WINDOW
    found = {"asks": 0, "notifications": 0, "actions": 0, "missions": 0, "held": 0}
    for command in commands:
        at = _time(command.get("issued_at"))
        if at is None or at < since:
            continue
        type_ = command.get("type")
        if type_ == UI_ASK:
            found["asks"] += 1
        elif type_ in (UI_NOTIFY, UI_DELIVER_BRIEF):
            found["notifications"] += 1
        else:
            found["actions"] += 1
    for dispatch in dispatches:
        at = _time(dispatch.get("created_at"))
        if at is not None and at >= since:
            found["missions"] += 1
    for record in held:
        at = _time(record.get("at"))
        if at is not None and at >= since:
            found["held"] += 1
    return found


def as_json(found: Level, set_at: str | None, activity: Mapping[str, int]) -> dict[str, Any]:
    """What the owner's route returns: the level, every stop and the last week's counts."""
    return {
        "value": found.value,
        "level": found.name,
        "pinned": set_at is not None,
        "set_at": set_at,
        "levels": [
            {"value": stop.value, "level": stop.name, "summary": stop.summary} for stop in LEVELS
        ],
        "window_days": WINDOW.days,
        "counts": dict(activity),
    }


def _time(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None
