"""Rule 18: a correction that names its statement does what it says (spec §14, #1032).

"What PPMA knows" lets the user act on one ``about_me`` statement: **Edit** and **That's wrong**
send a ``user.correction`` with ``statement_id`` and ``action`` ``replace`` or ``wrong``,
**Forget this** sends ``forget``. The model still reads the correction as user input; after its
verbs, this deterministic rule makes sure the named entry ends the way the user said, whatever
the model answered (no model call):

- ``replace`` / ``wrong``: the rule always creates the replacement itself, a user entry holding
  exactly the correction's text (confidence 1, same category and tier; ``wrong`` links it
  ``contradicts`` the old one), and retires the entry ``replaced_by`` it. Whatever the model made
  in its place from the same event (an entry with the same text, or the one it superseded the
  statement with) is retired into the rule's entry, so the user's own words land once, with the
  rule's confidence, tier and ``until``. A corrected situation gets an ``until`` at least
  ``CORRECTED_TTL`` away, so a statement already due does not take the correction with it.
  Rule 4 then keeps every later app event from changing it.
- ``forget``: the entry is retired with nothing in its place, and so is every entry the model
  made from the correction itself.

An app's own record (``origin: app``) is never retired here: it states what its app holds and
stays until that app changes it (primitives rule 10, ADR-0025 Amendment 1). ``replace`` and
``wrong`` then put the user's entry beside it, linked ``contradicts``, for the Commander to bring
the app in line by a command; ``forget`` leaves it to its app. The user's earlier entries against
the record (an earlier Edit, *That's wrong* or *Forget this* of it) give way to the newer one, as
a corrected statement does (#1205): one user entry stands beside the record, the newest.

A correction naming a statement an earlier correction already replaced (the user corrected it
again before the first one committed, or acts on what the view showed before) applies to that
replacement instead, following the chain to its end (#1144), through the model's stand-in this
rule retired into it: the user's latest word wins, however slow the model is. Only replacements
this rule made are followed, never another ``replaced_by``.

A correction with no ``action`` (or one PPMA does not know, ADR-0024) stays plain user input. A
statement that is not an entry, is already gone, or is held work (rule 9), or a ``replace`` or
``wrong`` with a blank text, is left alone, with the reason on the decision's rationale.
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta

from pydantic import ValidationError

from ppma.core.ingestor.user_words import challenge_links, made_by
from ppma.core.readable import readable
from ppma.core.surface.entry import Claim, Entries, Entry, JsonValue, Link, LinkKind, Origin, Tier
from ppma.core.surface.primitives import Actor, add_evidence, create_entry, retire
from ppma_contracts.envelope import Message
from ppma_contracts.standard import USER_CORRECTION, CorrectionAction, UserCorrectionPayload

FORGOTTEN = "the user asked PPMA to forget this"
CORRECTED = "corrected by the user"
MADE_FROM_FORGET = "made from a correction asking PPMA to forget"
RESTATED = "the user's own words replace it"
NOT_RELIED_ON = "The user asked PPMA not to rely on this"
"""How *Forget this* on an app's record reads: the user's entry that challenges it (#1143)."""

CORRECTED_TTL = timedelta(days=7)
"""The least time a corrected situation stays before its ``until`` (the old one may be due)."""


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


def _until(target: Entry, at: datetime) -> datetime | None:
    """The replacement's ``until``: a situation's, kept at least ``CORRECTED_TTL`` away."""
    if target.tier is not Tier.SITUATION:
        return None
    floor = at + CORRECTED_TTL
    return floor if target.until is None or target.until < floor else target.until


def _beside(
    entries: Entries,
    actor: Actor,
    target: Entry,
    text: str,
    data: dict[str, JsonValue],
    *,
    ids: Callable[[], str],
    contradicts: bool = True,
    earlier: Sequence[Entry] = (),
) -> Entry:
    """The user's entry for a correction of ``target``, in its category and tier.

    A correction of the user's own correction of an app's record keeps challenging that record
    (#1143 review F1): it takes over ``target``'s ``contradicts`` links to app records, and those
    of the ``earlier`` user entries it replaces beside one (#1205)."""
    own = (Link(kind=LinkKind.CONTRADICTS, to=target.entry_id),) if contradicts else ()
    taken = (link for old in (target, *earlier) for link in challenge_links(entries, old))
    new = create_entry(
        entries,
        actor,
        entry_id=ids(),
        category=target.category,
        claim=Claim(text=text, data=data),
        confidence=1.0,
        tier=target.tier,
        until=_until(target, actor.at),
        origin=Origin.USER,
        source_app=None,
        links=tuple(dict.fromkeys((*own, *taken))),
    )
    return add_evidence(entries, actor, new.entry_id, text)


def _next(entries: Entries, entry: Entry) -> Entry | None:
    """The entry a correction of the retired ``entry`` moves on to, if this rule replaced it.

    Rule 18 retires a corrected statement into its own user entry (``CORRECTED``), and retires
    the model's stand-in for it there too (``RESTATED``, #1202 review F1): a statement the model
    superseded first is followed through that stand-in."""
    successor = entry.lifecycle.replaced_by
    nxt = entries.get(successor) if successor is not None and not entry.active else None
    if nxt is None:
        return None
    if entry.lifecycle.reason in (CORRECTED, RESTATED):
        return nxt if nxt.origin is Origin.USER else None
    # The model's stand-in counts only once this rule has retired it into the user's words.
    stand_in = not nxt.active and nxt.lifecycle.reason == RESTATED
    return nxt if stand_in and _next(entries, nxt) is not None else None


def _current(entries: Entries, statement_id: str) -> str:
    """The statement a correction of ``statement_id`` applies to (#1144).

    While it is retired by this rule's own correction (see ``_next``), the user's word applies
    to its replacement, to the end of the chain."""
    seen = {statement_id}
    entry = entries.get(statement_id)
    while entry is not None:
        nxt = _next(entries, entry)
        if nxt is None or nxt.entry_id in seen:
            break
        seen.add(nxt.entry_id)
        entry = nxt
    return statement_id if entry is None else entry.entry_id


def _earlier_words(entries: Entries, record_id: str, made: Sequence[Entry]) -> list[Entry]:
    """The user's active entries against the app's record ``record_id`` from earlier events.

    The record itself is never retired (rule 10), so these stand for the statement the user
    corrected before; a newer correction of the record replaces them (#1205)."""
    fresh = {entry.entry_id for entry in made}
    return [
        entry
        for entry_id, entry in sorted(entries.items())
        if entry.active
        and entry.origin is Origin.USER
        and entry_id not in fresh
        and entry.has_link(LinkKind.CONTRADICTS, record_id)
    ]


def _give_way(entries: Entries, actor: Actor, earlier: Sequence[Entry], new: Entry) -> list[str]:
    """Retire the user's ``earlier`` entries into ``new``, as a corrected statement (#1205)."""
    for entry in earlier:
        retire(entries, actor, entry.entry_id, CORRECTED, replaced_by=new.entry_id)
    return [f"rule 18: {entry.entry_id} gave way to {new.entry_id}" for entry in earlier]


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
    named = str(payload.statement_id)
    statement_id = _current(entries, named)
    target = entries.get(statement_id)
    # A replacement an earlier correction in this run made is held, though not yet committed.
    held = before.get(statement_id, None if statement_id == named else target)
    if target is None or held is None or not held.active:
        return [f"rule 18: {named} is not a statement PPMA holds; nothing to correct"]
    redirected = (
        [f"rule 18: {named} was already corrected; this applies to {statement_id}"]
        if statement_id != named
        else []
    )
    if held.hold is not None:
        held_line = f"rule 18: {statement_id} is work its app holds; it changes only there"
        return [*redirected, held_line]
    made = made_by(entries, before, actor.event_id)
    # Rule 10 (ADR-0025 Amendment 1): an app's own record stays until its app changes it.
    app_record = target.origin is Origin.APP
    earlier = _earlier_words(entries, statement_id, made) if app_record else []
    if payload.action is CorrectionAction.FORGET:
        if app_record:
            # #1143: the record stays (rule 10); the user's word against it challenges it, so
            # PPMA stops relying on it while the app itself is unchanged.
            said = f"{NOT_RELIED_ON}: {target.claim.text}"
            mine = _beside(entries, actor, target, said, {}, ids=ids, earlier=earlier)
            lines = [
                f"rule 18: {statement_id} is {target.source_app}'s record; it stays until "
                f"{target.source_app} changes it, challenged by {mine.entry_id}",
                *_give_way(entries, actor, earlier, mine),
            ]
        else:
            if target.active:
                retire(entries, actor, statement_id, FORGOTTEN)
            lines = [f"rule 18: {statement_id} forgotten at the user's word"]
        for entry in made:
            if not entries[entry.entry_id].active:
                continue
            retire(entries, actor, entry.entry_id, MADE_FROM_FORGET)
            lines.append(f"rule 18: {entry.entry_id} was made from the forget; retired")
        return redirected + lines
    text = payload.text.strip()
    if not readable(text):
        # The contract allows a blank text, or one only of characters that draw nothing; a
        # replacement needs words (#1109 review F8, F12).
        blank = f"rule 18: {statement_id} left alone; the correction says nothing to put there"
        return [*redirected, blank]
    data = dict(payload.structured or {})
    # Beside an app's record the user's word contradicts it, whatever the action: the record stays.
    contradicts = app_record or payload.action is CorrectionAction.WRONG
    new = _beside(
        entries, actor, target, text, data, ids=ids, contradicts=contradicts, earlier=earlier
    )
    lines = [f"rule 18: {new.entry_id} is the user's correction of {statement_id}"]
    if target.active and not app_record:
        retire(entries, actor, statement_id, CORRECTED, replaced_by=new.entry_id)
    elif app_record:
        lines.append(f"rule 18: {statement_id} is {target.source_app}'s record; it stays beside it")
        lines.extend(_give_way(entries, actor, earlier, new))
    # What the model put in the statement's place, or said again in the user's words, gives way
    # to the rule's own entry: one entry holds the correction, on the rule's terms.
    stand_in = target.lifecycle.replaced_by
    for entry in made:
        current = entries[entry.entry_id]
        # Beside an app's record the model's stand-in is the entry it linked against the record
        # (#1125's shape for the user's word on an app's fact), review F16.
        contra = app_record and current.has_link(LinkKind.CONTRADICTS, statement_id)
        if not current.active or not (
            entry.entry_id == stand_in or current.claim.text.strip() == text or contra
        ):
            continue
        retire(entries, actor, entry.entry_id, RESTATED, replaced_by=new.entry_id)
        lines.append(f"rule 18: {entry.entry_id} gave way to {new.entry_id}")
    return redirected + lines
