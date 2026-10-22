"""Rule 18: a correction that names its statement does what it says (spec §14, #1032).

"What PPMA knows" lets the user act on one ``about_me`` statement: **Edit** and **That's wrong**
send a ``user.correction`` with ``statement_id`` and ``action`` ``replace`` or ``wrong``,
**Forget this** sends ``forget``. The model still reads the correction as user input; after its
verbs, this deterministic rule makes sure the named entry ends the way the user said, whatever
the model answered (no model call):

- ``replace`` / ``wrong``: the entry is retired, ``replaced_by`` a user entry holding the
  correction's text (confidence 1, same category and tier). A user entry this event already made
  saying the same thing is that replacement; otherwise the rule creates one. Rule 4 then keeps
  every later app event and the Core's own passes from changing it.
- ``forget``: the entry is retired with nothing in its place.

A correction with no ``action`` (or one PPMA does not know, ADR-0024) stays plain user input. A
statement that is not an entry, is already gone, or is held work (rule 9) is left alone, with the
reason on the decision's rationale.
"""

from collections.abc import Callable, Mapping

from pydantic import ValidationError

from ppma.core.surface.entry import Claim, Entries, Entry, Link, LinkKind, Origin, Tier
from ppma.core.surface.primitives import Actor, add_evidence, create_entry, retire
from ppma_contracts.envelope import Message
from ppma_contracts.standard import USER_CORRECTION, CorrectionAction, UserCorrectionPayload

FORGOTTEN = "the user asked PPMA to forget this"
CORRECTED = "corrected by the user"


def correction_of(message: Message) -> UserCorrectionPayload | None:
    """The payload of a ``user.correction`` that names a statement and an action, else None."""
    if message.type != USER_CORRECTION:
        return None
    try:
        payload = UserCorrectionPayload.model_validate(message.payload)
    except ValidationError:
        return None
    if payload.action is None or not payload.statement_id:
        return None
    return payload


def _replacement(
    entries: Entries, before: Mapping[str, Entry], actor: Actor, target: Entry, text: str
) -> Entry | None:
    """A user entry this event made that already says ``text`` or replaced ``target``."""
    for entry_id, entry in entries.items():
        if (
            entry_id not in before
            and entry.active
            and entry.origin is Origin.USER
            and any(replica.event_id == actor.event_id for replica in entry.evidence)
            and (entry.claim.text.strip() == text or target.lifecycle.replaced_by == entry_id)
        ):
            return entry
    return None


def apply_correction(
    entries: Entries,
    before: Mapping[str, Entry],
    message: Message,
    actor: Actor,
    *,
    ids: Callable[[], str],
) -> list[str]:
    """Rule 18 for one event; rationale lines (none when the rule does not apply)."""
    payload = correction_of(message)
    if payload is None or not actor.user:
        return []
    statement_id = str(payload.statement_id)
    target = entries.get(statement_id)
    held = before.get(statement_id)
    if target is None or held is None or not held.active:
        return [f"rule 18: {statement_id} is not a statement PPMA holds; nothing to correct"]
    if held.hold is not None:
        return [f"rule 18: {statement_id} is work its app holds; it changes only there"]
    action = payload.action
    if action is CorrectionAction.FORGET:
        if target.active:
            retire(entries, actor, statement_id, FORGOTTEN)
        return [f"rule 18: {statement_id} forgotten at the user's word"]
    text = payload.text.strip()
    new = _replacement(entries, before, actor, target, text)
    if new is None:
        links = (Link(kind=LinkKind.CONTRADICTS, to=statement_id),)
        new = create_entry(
            entries,
            actor,
            entry_id=ids(),
            category=target.category,
            claim=Claim(text=text, data=dict(payload.structured or {})),
            confidence=1.0,
            tier=target.tier,
            until=target.until if target.tier is Tier.SITUATION else None,
            origin=Origin.USER,
            source_app=None,
            links=links if action is CorrectionAction.WRONG else (),
        )
        new = add_evidence(entries, actor, new.entry_id, text)
    if target.active:
        retire(entries, actor, statement_id, CORRECTED, replaced_by=new.entry_id)
    return [f"rule 18: {new.entry_id} is the user's correction of {statement_id}"]
