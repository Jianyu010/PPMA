"""What became of an effect PPMA issued for a mission (#774, #1809).

A mission proposes an effect, the Core issues the command, and the app answers: first with an
outcome, then with events. Whether the effect happened is a question only the app can answer, and
its answer is an event naming the item — never a model's word. This module is that record and
the pure rules that read it.

``surface/effects/<command_id>`` is written when the command is issued on a mission's report and
updated when the app's outcome names the item it made. ``item_ids`` are the values under an
id-shaped key in the command's args and in what the app reported it ran (the outcome's result and
its printed ``modified_args``): apps disagree on the key — gcal reports ``upstream_id``, eventkit
and outlook report ``id`` — so the value is the join, not the field. Text is never an id, and
neither is what the app accepted or rejected from the args.

**The window** is one constant: ``[issued_at, issued_at + EFFECT_WINDOW)``. An event counts as
evidence only inside it: not before the effect was issued, and not at the moment the window
closes — the same instant :func:`verdict_at` calls a closed, unanswered window (#1821 F2, F6).
There, an event naming an ``item_ids`` value confirms the effect, and a removal report naming it
contradicts; the later event's verdict stands and the earlier evidence stays on the record. No
timer marks the window's end: the
record holds ``window_ends_at``, so :func:`verdict_at` reads "unconfirmed" from it wherever the
ledger is read, after a restart too, and an effect is never contradicted by silence.

Nothing here wakes the Commander: these records are not under a ``SURFACE_TRIGGER_PREFIXES`` key.
A mission's review reads them when it runs (#1810).
"""

from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import Any, Final, Literal

from pydantic import BaseModel, ConfigDict

from ppma.core.decisions import CommandDraft, Delta
from ppma.core.surface.entry import AwareUtc
from ppma.storage.ports.read import StateRecord

EFFECTS_PREFIX = "surface/effects/"
"""Prefix of the effect records, one per mission-proposed command."""

EFFECT_WINDOW = timedelta(days=7)
"""How long an issued effect waits for the app to say what became of it (#774). One constant:
nothing else in the Core names a duration for attribution."""

CONFIRMED: Final[Literal["confirmed"]] = "confirmed"
CONTRADICTED: Final[Literal["contradicted"]] = "contradicted"
UNCONFIRMED: Final[Literal["unconfirmed"]] = "unconfirmed"
type Verdict = Literal["confirmed", "contradicted", "unconfirmed"]
"""What the app said about an effect: it is there, it is gone, or it never said (silence)."""

ID_FIELD = "id"
ID_SUFFIX = "_id"
"""The keys an app names its item by: ``id`` (eventkit, outlook) or ``upstream_id`` (gcal)."""
NOT_THE_ITEM = frozenset({"accepted", "rejected", "args", "closest"})
"""Keys whose content is what the app did with the command, not the item it made."""


class Evidence(BaseModel):
    """One app event's report about an effect's item."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    event_id: str
    item_id: str
    at: AwareUtc
    exists: bool
    """Whether the event reported the item there (``True``) or gone (``False``)."""


class Effect(BaseModel):
    """An issued mission effect as stored: what it meant, its window, and the app's verdict."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    command_id: str
    target: str
    type: str
    proposed_by: tuple[str, ...] = ()
    """The dispatch work ids whose reports proposed this effect (from the work record)."""
    issued_at: AwareUtc
    window_ends_at: AwareUtc
    item_ids: tuple[str, ...] = ()
    """The ids the args and the outcome's result named; each once, in that order."""
    verdict: Literal["confirmed", "contradicted"] | None = None
    """What the app said, the later event's verdict standing; ``None`` until it says anything."""
    evidence: tuple[Evidence, ...] = ()
    """Every app event that matched, oldest first, including the ones a later verdict replaced."""


def effect_key(command_id: str) -> str:
    """``surface/effects/<command_id>``."""
    return f"{EFFECTS_PREFIX}{command_id}"


def item_ids(source: Any) -> tuple[str, ...]:
    """The item ids ``source`` names, each once, in the order met.

    An id is the string under a key named ``id`` or ending ``_id``; nested objects and lists are
    read too, while :data:`NOT_THE_ITEM` keys are not. Schema-agnostic on purpose: a command's
    args and the app's own report come from connectors that need not agree on one key.
    """
    found: list[str] = []
    _collect(source, found)
    return tuple(dict.fromkeys(found))


def _collect(value: Any, found: list[str]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            if key in NOT_THE_ITEM:
                continue
            if isinstance(item, str):
                if (key == ID_FIELD or str(key).endswith(ID_SUFFIX)) and item.strip():
                    found.append(item.strip())
            else:
                _collect(item, found)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _collect(item, found)


def issued(
    command_id: str, draft: CommandDraft, *, proposed_by: Iterable[str], now: datetime
) -> Effect:
    """The record of ``draft`` issued as ``command_id`` for the missions in ``proposed_by``."""
    return Effect(
        command_id=command_id,
        target=draft.target,
        type=draft.type,
        proposed_by=tuple(proposed_by),
        issued_at=now,
        window_ends_at=now + EFFECT_WINDOW,
        item_ids=item_ids(dict(draft.args)),
    )


def answered(effect: Effect, *reported: Any) -> Effect:
    """``effect`` with the ids the app's own report named; unchanged when it names none.

    The sources are the outcome's result and the args it says it actually executed: an app that
    rewrote a create's arguments made the item under the id it printed there.
    """
    found = list(effect.item_ids)
    for source in reported:
        found.extend(item_ids(source))
    merged = tuple(dict.fromkeys(found))
    return effect if merged == effect.item_ids else effect.model_copy(update={"item_ids": merged})


def verdict(
    effect: Effect,
    *,
    app: str,
    item_id: str,
    removal: bool,
    event_id: str,
    at: datetime,
) -> Effect | None:
    """``effect`` with the verdict this app event gives it, else ``None`` (not about it).

    Not about it: another app, an id the effect never named, or a moment outside its window —
    before the effect was issued, or at or after the instant the window closes (the instant
    :func:`verdict_at` already calls an unanswered, closed window). The event's verdict stands
    even when the effect already had one, and both stay as evidence.
    """
    if app != effect.target or item_id not in effect.item_ids:
        return None
    if not effect.issued_at <= at < effect.window_ends_at:
        return None
    if any(report.event_id == event_id for report in effect.evidence):
        # The same event counted twice (a refused event read again) says nothing new.
        return None
    report = Evidence(event_id=event_id, item_id=item_id, at=at, exists=not removal)
    return effect.model_copy(
        update={
            "verdict": CONTRADICTED if removal else CONFIRMED,
            "evidence": (*effect.evidence, report),
        }
    )


def verdict_at(effect: Effect, now: datetime) -> Verdict | None:
    """The effect's verdict as of ``now``: the app's, else ``unconfirmed`` once the window closed.

    ``None`` while the window is open and the app has said nothing yet: the question is still
    open, and only silence past ``window_ends_at`` is an answer (#774).
    """
    if effect.verdict is not None:
        return effect.verdict
    return UNCONFIRMED if now >= effect.window_ends_at else None


def contradiction_text(effect: Effect) -> str:
    """The Core's own sentence for a contradicted effect, naming the app's record (#1810).

    It is the wake's text, so the Commander reads what the app reported without having to infer
    it from refs, and the review's, so the transcript says the same to the next mission.
    """
    item = effect.evidence[-1].item_id if effect.evidence else ", ".join(effect.item_ids)
    return (
        f"The app reports {effect.target} {item} gone, so the {effect.type} a mission proposed "
        "did not hold; the Commander decides what its outcome is."
    )


def parse(record: StateRecord) -> Effect:
    """The effect ``record`` holds."""
    return Effect.model_validate(record.value)


def record(effect: Effect) -> Delta:
    """The delta writing ``effect`` at its key."""
    return Delta(key=effect_key(effect.command_id), value=effect.model_dump(mode="json"))
