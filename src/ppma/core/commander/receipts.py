"""Durable event-linked receipts: which effect an event has already caused (#405 §3).

An early wake answers one event before the rest of its ingestion has run, and the wake that
follows the finished ingestion sees the same event again. Nothing in the ordinary machinery stops
that second wake from deciding the same ``ui.notify`` a second time: an open-work record would
(``spec §8.3``), but a settled one is gone by then — which is exactly the case here, since the
early wake's work is answered or silent long before the continuation runs.

So the Core keeps a receipt of its own: one record per ``(event, effect)``, where the effect is
the digest of ``(target, type, args)``. It is written in the same commit that issues the command,
so a crash cannot issue without a receipt; and it is consulted in *every* wake, so the second one
withholds an exact duplicate and says so in its rationale. A receipt is never deleted: it is the
one thing that survives the work record it was issued with.

Scope: only an early wake writes receipts, so the state grows with early wakes alone. The
suppression read is a plain state read, and the per-space command lock is what makes it safe: a
receipt is committed before the wake holding that lock releases it, and a wake arriving meanwhile
joins the holder for another round (``facade._surface_changed``) instead of deciding beside it. The
lock is enough because ``facade/wake.py`` — reached only from ``_surface_changed`` — is the one
place a command is issued, so nothing else can write a receipt after the read that missed it.
"""

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, ValidationError

from ppma.core.decisions import CommandDraft, Delta
from ppma.core.surface.entry import AwareUtc

RECEIPTS_PREFIX = "receipts/"
"""Prefix of a space's event-linked effect receipts."""


def receipt_key(event_id: str, digest: str) -> str:
    """``receipts/<event_id>/<digest>``: one effect one event has already caused."""
    return f"{RECEIPTS_PREFIX}{event_id}/{digest}"


def digest(target: str, type_: str, args: Mapping[str, Any]) -> str:
    """The identity of an effect: its target, type and canonical arguments.

    Arguments are canonicalised so two spellings of the same JSON are one effect; the rationale,
    the confidence and the deadline are deliberately *not* in it — the user does not need the same
    notification twice because the model worded its reason differently.

    ``default=str`` only ever sees what JSON cannot hold: a digest must not be the thing that fails
    a commit whose decision is already made (rule 1), and a spelt-out value still digests stably.
    """
    canonical = json.dumps(
        [target, type_, args],
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:32]


class Receipt(BaseModel):
    """One issued effect, linked to the event that caused it."""

    model_config = ConfigDict(frozen=True, extra="ignore")

    event_id: str
    target: str
    type: str
    digest: str
    command_id: str
    decision_id: str
    at: AwareUtc


def parse(value: object) -> Receipt | None:
    """The receipt a stored record holds, or ``None`` when it does not parse (tolerant reader)."""
    if not isinstance(value, dict):
        return None
    try:
        return Receipt.model_validate(value)
    except ValidationError:
        return None


def seen(receipts: Iterable[Receipt]) -> dict[str, Receipt]:
    """The receipts by digest: what each event has already caused, in one lookup."""
    return {receipt.digest: receipt for receipt in receipts}


def withheld(
    drafts: Sequence[CommandDraft],
    already: Mapping[str, Receipt],
    *,
    fast: bool = False,
) -> tuple[tuple[CommandDraft, ...], tuple[str, ...]]:
    """``drafts`` with every already-received effect dropped, and why each one was.

    The lookup is by effect alone, so scoping ``already`` to the events *this* wake is about is the
    reader's job: ``facade/wake.py`` reads ``receipts/<event_id>/`` for the wake's own events and
    nothing else. An effect one of them already caused is withheld for the whole wake — one effect,
    one telling — and the reason names the event and the command that first caused it.

    ``fast`` also drops a repeat *within* one decision. Only an early wake asks for it: a model on
    the early path may name the same effect twice in one answer, and issuing it twice tells the
    user twice. Every other wake keeps the old behaviour — an exact duplicate is issued, as it was
    before receipts existed — so the default path is unchanged (#405 F4).
    """
    kept: list[CommandDraft] = []
    reasons: list[str] = []
    batch: set[str] = set()
    for draft in drafts:
        key = digest(draft.target, draft.type, draft.args)
        if fast and key in batch:
            reasons.append(f"{draft.type} to {draft.target} repeated in the same decision")
            continue
        batch.add(key)
        found = already.get(key)
        if found is None:
            kept.append(draft)
        else:
            reasons.append(
                f"{draft.type} to {draft.target} was already issued for event "
                f"{found.event_id} (command {found.command_id})"
            )
    return tuple(kept), tuple(reasons)


def deltas(
    drafts: Sequence[CommandDraft],
    command_ids: Sequence[str],
    event_ids: Sequence[str],
    *,
    decision_id: str,
    at: datetime,
) -> tuple[Delta, ...]:
    """The receipts of ``drafts`` for every event of the wake, aligned with ``command_ids``.

    One record per ``(event, effect)``: the same effect caused by two events of one commit gets
    one receipt under each, so a later wake about either of them withholds it. The keys are
    deterministic, so a rebuilt commit writes the same set.
    """
    found: dict[str, Delta] = {}
    for command_id, draft in zip(command_ids, drafts, strict=True):
        for event_id in event_ids:
            receipt = Receipt(
                event_id=event_id,
                target=draft.target,
                type=draft.type,
                digest=digest(draft.target, draft.type, draft.args),
                command_id=command_id,
                decision_id=decision_id,
                at=at,
            )
            found[receipt_key(event_id, receipt.digest)] = Delta(
                key=receipt_key(event_id, receipt.digest),
                value=receipt.model_dump(mode="json"),
            )
    return tuple(found.values())
