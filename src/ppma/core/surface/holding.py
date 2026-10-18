"""Who holds a piece of an app's work: the holder record on a ``commitment`` (ADR-0039).

Pure state transitions, model-free. The record is Core state on the entry (``Entry.hold``): an
app reports it with ``app.holder`` (``apply_report``), the Core moves it with its own claims and
releases (``claimed``, ``claim_answered``, ``claimed_internally``, ``released``) and with the
user's hand-overs (``handed_over``, ``ask_issued``, ``ask_answered``). No verb names these and
no model answer reaches them, so a model can never give PPMA permission to take work.

Attribution (point 3): a report whose ``causation_id`` names PPMA's claim in force reads as
``ppma``, a released claim's no longer does. A report that only repeats the hold PPMA's claim
made (same holder, who and strength) is a refresh of PPMA's own hold. The Core's ``held_since``
is when it first saw the current ``(holder, who, strength)``; a refresh keeps it. A hand-over
ends only on a typed fact: a newer hard hold PPMA did not cause, a close, or a release.
"""

from datetime import datetime
from typing import Literal

from ppma.core.surface.entry import HOLDERS, HandoverKind, Hold

INTERNAL_PREFIX = "internal:"
"""Prefix of the claim id of an internal claim (an app with no ``claim`` tool)."""


def _held_since(
    previous: Hold | None,
    triple: tuple[str, str | None, str],
    since: datetime | None,
    now: datetime,
) -> datetime:
    if previous is not None and previous.triple == triple:
        return previous.held_since
    if since is not None and since < now:
        return since
    return now


def attribute(
    previous: Hold | None, holder: str, who: str | None, strength: str, causation_id: str | None
) -> str:
    """The holder a report reads as (ADR-0039 points 3 and 6)."""
    reported = holder if holder in HOLDERS else "unknown"
    if previous is None:
        return reported
    if causation_id is not None and causation_id in previous.released:
        return "none" if reported == "ppma" else reported
    if causation_id is not None and causation_id == previous.claim:
        return "ppma"
    if previous.claim_state == "won" and previous.claim is not None:
        if previous.claimed_as == (reported, who, strength):
            return "ppma"
        if previous.claim.startswith(INTERNAL_PREFIX) and reported in ("none", "unknown"):
            # The app cannot see an internal claim: its "nobody" leaves PPMA's hold standing.
            return "ppma"
    return reported


def apply_report(
    previous: Hold | None,
    *,
    work: str,
    holder: str,
    strength: str,
    who: str | None,
    offered: bool,
    until: datetime | None,
    since: datetime | None,
    causation_id: str | None,
    event_id: str,
    now: datetime,
) -> Hold:
    """The record after an ``app.holder`` report (``closed`` is the caller's: it retires)."""
    attributed = attribute(previous, holder, who, strength, causation_id)
    kind: Literal["hard", "soft"] = "soft" if strength == "soft" else "hard"
    triple = (attributed, who if attributed == "other" else None, kind)
    held_since = _held_since(previous, triple, since, now)
    claim = previous.claim if previous is not None else None
    claim_state = previous.claim_state if previous is not None else None
    claimed_as = previous.claimed_as if previous is not None else None
    if causation_id is not None and causation_id == claim:
        claim_state = "won"
        claimed_as = (holder if holder in HOLDERS else "unknown", who, kind)
    elif claim_state == "lost" and (previous is None or previous.triple != triple):
        # The app said what became of the work after PPMA lost its claim: decide afresh.
        claim, claim_state, claimed_as = None, None, None
    if attributed != "ppma" and claim_state == "won":
        # Someone else holds it now: PPMA's claim is over, though not released by PPMA.
        claim, claim_state, claimed_as = None, None, None
    handover = previous.handover if previous is not None else None
    handover_kind = previous.handover_kind if previous is not None else None
    handover_at = previous.handover_at if previous is not None else None
    if (
        handover_at is not None
        and kind == "hard"
        and attributed in ("user", "other")
        and held_since > handover_at
    ):
        # Someone took the work in the app after it was handed over (point 5).
        handover, handover_kind, handover_at = None, None, None
    if handover_kind == "offered" and not offered:
        handover, handover_kind, handover_at = None, None, None
    if offered and handover is None:
        handover, handover_kind, handover_at = event_id, "offered", now
    changed = previous is None or (
        previous.triple != triple
        or previous.offered != offered
        or previous.until != until
        or previous.handover != handover
        or previous.claim != claim
        or previous.claim_state != claim_state
    )
    return Hold(
        work=work,
        holder=attributed,
        strength=kind,
        who=triple[1],
        offered=offered,
        until=until if kind == "soft" else None,
        event_id=event_id if changed or previous is None else previous.event_id,
        held_since=held_since,
        handover=handover,
        handover_kind=handover_kind,
        handover_at=handover_at,
        claim=claim,
        claim_state=claim_state,
        claimed_as=claimed_as,
        released=previous.released if previous is not None else (),
        asked=previous.asked if previous is not None else None,
        asked_for=previous.asked_for if previous is not None else None,
    )


def _as_ppma(hold: Hold, *, event_id: str, now: datetime) -> dict[str, object]:
    triple = ("ppma", None, "hard")
    return {
        "holder": "ppma",
        "who": None,
        "strength": "hard",
        "until": None,
        "event_id": event_id,
        "held_since": hold.held_since if hold.triple == triple else now,
    }


def claimed(hold: Hold, command_id: str) -> Hold:
    """PPMA issued its claim command: pending until the outcome."""
    return hold.model_copy(update={"claim": command_id, "claim_state": "pending"})


def claim_answered(hold: Hold, command_id: str, *, won: bool, event_id: str, now: datetime) -> Hold:
    """The claim's outcome: ``executed`` makes PPMA the holder, else the claim is lost."""
    if hold.claim != command_id:
        return hold
    if not won:
        return hold.model_copy(update={"claim_state": "lost", "event_id": event_id})
    return hold.model_copy(
        update={"claim_state": "won", **_as_ppma(hold, event_id=event_id, now=now)}
    )


def claimed_internally(hold: Hold, decision_id: str, *, now: datetime) -> Hold:
    """An app with no ``claim`` tool: the Core commits PPMA as the holder itself."""
    return hold.model_copy(
        update={
            "claim": f"{INTERNAL_PREFIX}{decision_id}",
            "claim_state": "won",
            "claimed_as": None,
            **_as_ppma(hold, event_id=f"decision:{decision_id}", now=now),
        }
    )


def released(hold: Hold, *, trigger: str, now: datetime) -> Hold:
    """PPMA let go of the work: back to nobody, the claim recorded as released, hand-over over."""
    gone = (hold.claim,) if hold.claim is not None else ()
    return hold.model_copy(
        update={
            "holder": "none",
            "who": None,
            "strength": "hard",
            "until": None,
            "event_id": trigger,
            "held_since": now,
            "claim": None,
            "claim_state": None,
            "claimed_as": None,
            "released": tuple(dict.fromkeys((*hold.released, *gone))),
            "handover": None,
            "handover_kind": None,
            "handover_at": None,
        }
    )


def handed_over(hold: Hold, kind: HandoverKind, ref: str, *, now: datetime) -> Hold:
    """The user handed the work to PPMA (a ``user.request`` naming it, a yes to rule 15's ask)."""
    if hold.handover is not None and hold.handover_kind != "offered":
        return hold
    return hold.model_copy(update={"handover": ref, "handover_kind": kind, "handover_at": now})


def ask_issued(hold: Hold, command_id: str) -> Hold:
    """Rule 15 asked the user whether PPMA may take work they seem to be on."""
    return hold.model_copy(update={"asked": command_id, "asked_for": hold.held_since})


def ask_answered(hold: Hold, command_id: str, *, yes: bool, ref: str, now: datetime) -> Hold:
    """The user answered rule 15's ask: a yes is a hand-over, anything else leaves it be."""
    if hold.asked != command_id:
        return hold
    answered = hold.model_copy(update={"asked": None})
    return handed_over(answered, "answer", ref, now=now) if yes else answered


__all__ = [
    "HOLDERS",
    "INTERNAL_PREFIX",
    "Hold",
    "apply_report",
    "ask_answered",
    "ask_issued",
    "attribute",
    "claim_answered",
    "claimed",
    "claimed_internally",
    "handed_over",
    "released",
]
