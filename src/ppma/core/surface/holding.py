"""Who holds a piece of an app's work: the holder record on a ``commitment`` (ADR-0039).

Pure state transitions, model-free. The record is Core state on the entry (``Entry.hold``): an
app reports it with ``app.holder`` (``apply_report``), the Core moves it with its own claims and
releases (``claimed``, ``claim_answered``, ``claimed_internally``, ``released``) and with the
user's hand-overs (``handed_over``, ``ask_issued``, ``ask_answered``). No verb names these and
no model answer reaches them, so a model can never give PPMA permission to take work.

Attribution (point 3): a report whose ``causation_id`` names PPMA's claim in force — or any claim
command still in flight for it — reads as ``ppma``, a released claim's no longer does. A report
that only repeats the hold PPMA's claim made (same holder, who and strength) is a refresh of
PPMA's own hold. The Core's ``held_since`` is when it first saw the current
``(holder, who, strength)``; a refresh keeps it. A hand-over ends only on a typed fact: a newer
hard hold PPMA did not cause, a close, or a release.

A claim's race is settled by the app, not by the order PPMA's commands went out (point 6): the
app answers with the claim it actually made, so every command issued while a claim was in flight
stays attributed to PPMA (``Hold.claims``) and a later command never erases the earlier one's
win. An outcome the app never reported (``unsettled``) leaves the attempt as possibly in force
without calling it lost, so rule 15 may try again and the app's next report settles it."""

from datetime import datetime
from typing import Literal

from ppma.core.surface.entry import HOLDERS, ClaimState, HandoverKind, Hold

INTERNAL_PREFIX = "internal:"
"""Prefix of the claim id of an internal claim (an app with no ``claim`` tool)."""

type ClaimResult = Literal["won", "lost", "unsettled"]
"""What a claim command's outcome settled: the app made it, the app refused it, or the app never
said (a failed or unreported handler) — the last may still be in force."""

MAX_CLAIMS = 4
"""How many claim commands a hold keeps: the earliest, which the app settles a race with (point 6),
and the newest ``MAX_CLAIMS - 1``. An attempt whose outcome never arrived is never settled, so the
set has to be bounded, and the id a report is most likely to name is kept."""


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


def in_flight(claim: str | None, claim_state: ClaimState | None) -> bool:
    """Whether a claim command is still unresolved: pending, or an outcome that never came back.

    An ``unsettled`` attempt may be in force, so the invitation it was issued under stays
    meaningful until the app settles it (#2165).
    """
    return claim is not None and claim_state in ("pending", None)


def attribute(
    previous: Hold | None, holder: str, who: str | None, strength: str, causation_id: str | None
) -> str:
    """The holder a report reads as (ADR-0039 points 3 and 6)."""
    reported = holder if holder in HOLDERS else "unknown"
    if previous is None:
        return reported
    if causation_id is not None and causation_id in previous.released:
        return "none" if reported == "ppma" else reported
    if causation_id is not None and (
        causation_id == previous.claim or causation_id in previous.claims
    ):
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
    claims = previous.claims if previous is not None else ()
    claimed_at = previous.claimed_at if previous is not None else None
    if causation_id is not None and (causation_id == claim or causation_id in claims):
        # The app names the claim it settled: that one is in force, whatever PPMA issued last.
        # The other attempts stay: their own reports may still arrive (point 3).
        claim, claim_state = causation_id, "won"
        claimed_as = (holder if holder in HOLDERS else "unknown", who, kind)
        claims = _attempts(claims, causation_id)
    elif claim_state == "lost" and (previous is None or previous.triple != triple):
        # The app said what became of the work after PPMA lost its claim: decide afresh.
        claim, claim_state, claimed_as, claims, claimed_at = None, None, None, (), None
    elif (
        claim is not None
        and claim_state is None
        and attributed != "ppma"
        and (previous is None or previous.triple != triple)
    ):
        # The app reported a hold PPMA's unconfirmed claim did not cause: nothing of PPMA's is
        # there, so the attempt is over and the work is free to claim again. Its id stays among
        # the claims in flight: a report of it arriving late is still PPMA's (it did land).
        claim, claim_state, claimed_as, claimed_at = None, None, None, None
    if attributed != "ppma" and claim_state == "won":
        # Someone else holds it now: PPMA's claim is over, though not released by PPMA.
        claim, claim_state, claimed_as, claims, claimed_at = None, None, None, (), None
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
        if claim_state == "lost":
            # The app offering the work again is the invitation the contract promises a retry
            # for: a refused claim must not outlive it (#2165 F10). The offer reopens the claim,
            # never the work, and the claims in flight stay: a late report of one is still
            # PPMA's. A refresh of an offer already in force is not a new invitation.
            claim, claim_state, claimed_as, claimed_at = None, None, None, None
    claim_failure = (
        previous.claim_failure if previous is not None and claim_state == "lost" else None
    )
    claim_handover = None
    if previous is not None and in_flight(claim, claim_state):
        # An attempt the app never settled is still possibly in force, so its hand-over has to
        # survive an ordinary refresh as a pending one does (#2165 F12). A hold written before
        # ``claim_handover`` existed carries ``None``: backfill it from the hand-over in force, so
        # one new invitation still authorizes one retry (#2165 F11).
        claim_handover = (
            previous.claim_handover
            if previous.claim_handover is not None
            else (previous.handover or "")
        )
    changed = previous is None or (
        previous.triple != triple
        or previous.offered != offered
        or previous.until != until
        or previous.handover != handover
        or previous.claim != claim
        or previous.claim_state != claim_state
        or previous.claim_handover != claim_handover
        or previous.claim_failure != claim_failure
        or previous.claims != claims
        or previous.claimed_at != claimed_at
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
        claim_handover=claim_handover,
        claim_failure=claim_failure,
        claimed_as=claimed_as,
        claims=claims,
        claimed_at=claimed_at,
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


def _attempts(previous: tuple[str, ...], command_id: str) -> tuple[str, ...]:
    """The claim commands that may still be in force, oldest first (see ``MAX_CLAIMS``).

    A command already known keeps its place, so the earliest stays the earliest; only an unknown
    one is appended. The earliest is never truncated away: the app settles a race with the claim
    it made first (point 6).
    """
    ids = previous if command_id in previous else (*previous, command_id)
    return ids if len(ids) <= MAX_CLAIMS else (ids[0], *ids[1 - MAX_CLAIMS :])


def claimed(hold: Hold, command_id: str, *, now: datetime) -> Hold:
    """PPMA issued its claim command: pending until the outcome.

    The command joins the claims in flight rather than replacing them (point 6): the app
    settles the race with the claim it made, and that may be an earlier command than this one.
    A new attempt also clears the reported cause of the one before it.
    """
    return hold.model_copy(
        update={
            "claim": command_id,
            "claim_state": "pending",
            "claim_failure": None,
            "claims": _attempts(hold.claims, command_id),
            "claimed_at": now,
            "claim_handover": hold.handover or "",
        }
    )


def claim_answered(
    hold: Hold,
    command_id: str,
    *,
    result: ClaimResult,
    event_id: str,
    now: datetime,
    failure: str | None = None,
) -> Hold:
    """The claim's outcome: ``won`` makes PPMA the holder, ``lost`` is the app's refusal.

    ``unsettled`` — the app failed to say what became of it — keeps the attempt as possibly in
    force under a ``None`` state and starts its quiet period (``claimed_at``) over: it neither
    holds the work nor blocks claiming again, and the app's next report settles it. It never
    takes back a win the app already reported as caused by that command.

    A ``lost`` outcome keeps the app's reported cause (``failure``, bounded) so the user is told
    why PPMA could not take the work (#2165); it is never evidence of a competing holder. A later
    outcome for the same claim that names no cause keeps the one already reported: silence is not
    a correction.
    """
    if hold.claim != command_id and command_id not in hold.claims:
        return hold
    if result == "unsettled":
        if hold.claim != command_id or hold.claim_state == "won":
            # An outcome that says nothing neither demotes a claim the app already named as the
            # cause of its hold (point 3) nor settles one that is not in force.
            return hold
        return hold.model_copy(
            update={
                "claim_state": None,
                "claims": _attempts(hold.claims, command_id),
                "claimed_at": now,
                "event_id": event_id,
            }
        )
    gone = tuple(claim for claim in hold.claims if claim != command_id)
    if result == "lost":
        if hold.claim != command_id:
            return hold.model_copy(update={"claims": gone})
        # An owner instruction or a fresh app offer that arrived while this claim was still in
        # flight permits one new claim: the Core never keeps the work held on a claim the app
        # refused after the invitation was renewed (#2165). Neither grants ownership by itself,
        # and the comparison against ``claim_handover`` is what keeps one invitation to one
        # retry.
        retry = (
            hold.claim_handover is not None
            and hold.handover is not None
            and hold.handover != hold.claim_handover
            and hold.handover_kind in ("request", "answer", "offered")
        )
        return hold.model_copy(
            update={
                "claim": None if retry else hold.claim,
                "claim_state": None if retry else "lost",
                "claim_handover": None,
                "claimed_at": None if retry else hold.claimed_at,
                "claim_failure": failure[:1000] if failure else hold.claim_failure,
                "claims": gone,
                "event_id": event_id,
            }
        )
    return hold.model_copy(
        update={
            "claim": command_id,
            "claim_state": "won",
            "claim_handover": None,
            "claim_failure": None,
            "claims": _attempts(hold.claims, command_id),
            **_as_ppma(hold, event_id=event_id, now=now),
        }
    )


def claimed_internally(hold: Hold, decision_id: str, *, now: datetime) -> Hold:
    """An app with no ``claim`` tool: the Core commits PPMA as the holder itself."""
    claim = f"{INTERNAL_PREFIX}{decision_id}"
    return hold.model_copy(
        update={
            "claim": claim,
            "claim_state": "won",
            "claim_handover": None,
            "claim_failure": None,
            "claimed_as": None,
            "claims": (claim,),
            "claimed_at": now,
            **_as_ppma(hold, event_id=f"decision:{decision_id}", now=now),
        }
    )


def released(hold: Hold, *, trigger: str, now: datetime) -> Hold:
    """PPMA let go of the work: back to nobody, the claim recorded as released, hand-over over."""
    gone = tuple(dict.fromkeys((*hold.claims, *((hold.claim,) if hold.claim is not None else ()))))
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
            "claim_handover": None,
            "claim_failure": None,
            "claimed_as": None,
            "claims": (),
            "claimed_at": None,
            "released": tuple(dict.fromkeys((*hold.released, *gone))),
            "handover": None,
            "handover_kind": None,
            "handover_at": None,
        }
    )


def handed_over(hold: Hold, kind: HandoverKind, ref: str, *, now: datetime) -> Hold:
    """The user handed the work to PPMA (a ``user.request`` naming it, a yes to rule 15's ask)."""
    if (
        kind in ("request", "answer")
        and in_flight(hold.claim, hold.claim_state)
        and hold.handover != ref
    ):
        # Remember a later owner instruction without replacing the in-flight command. Its
        # outcome may permit one new claim, never execution before successful ownership. An
        # attempt whose outcome never came back is still in flight (``in_flight``), so the
        # instruction is not dropped while the app has yet to settle it (#2165 F12).
        return hold.model_copy(
            update={
                "claim_handover": hold.claim_handover
                if hold.claim_handover is not None
                else (hold.handover or ""),
                "handover": ref,
                "handover_kind": kind,
                "handover_at": now,
            }
        )
    if kind in ("request", "answer") and hold.claim_state == "lost" and hold.handover != ref:
        # A new owner instruction permits another claim, never the work itself. Keeping a lost
        # claim forever also keeps a transient refusal forever. Replaying the same handover must
        # not reopen it, and pending/won attempts are never replaced here; the claims still in
        # flight stay, since a late report of one of them is still PPMA's.
        return hold.model_copy(
            update={
                "claim": None,
                "claim_state": None,
                "claim_handover": None,
                "claim_failure": None,
                "claimed_as": None,
                "claimed_at": None,
                "handover": ref,
                "handover_kind": kind,
                "handover_at": now,
            }
        )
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
    "MAX_CLAIMS",
    "ClaimResult",
    "Hold",
    "apply_report",
    "ask_answered",
    "ask_issued",
    "attribute",
    "claim_answered",
    "claimed",
    "claimed_internally",
    "handed_over",
    "in_flight",
    "released",
]
