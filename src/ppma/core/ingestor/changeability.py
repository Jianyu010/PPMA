"""Read-only app items as a plain fact on the entries they shape (#1092).

Some apps read more than they may change: ``eventkit`` senses every calendar and list but writes
only its own. Their events already say so in the payload (``ppma: false``). The Core turns that
fact into an entry fact the Commander reads: the claim says, in plain words, where the item lives
and that PPMA can read it but not change it, and its data carries ``changeable: false`` (with the
item's id and container) so the deterministic command guard never has to guess from wording.
"""

import re
from collections.abc import Collection, Sequence

from ppma.core.surface.entry import Claim, Entries, Entry, JsonValue
from ppma_contracts.envelope import Message


def item_fact(message: Message) -> tuple[str, str | None, str | None, str] | None:
    """``(item id, container, kind, fact)`` for a read-only event, else ``None``.

    ``kind`` is ``calendar`` or ``list`` when the event names the container. Only an explicit
    ``false`` counts: a missing flag leaves the item's changeability unknown. An event's
    ``writable`` (the owner switched its calendar on, #1094) wins over ``ppma`` when it is there.
    """
    payload = message.payload
    if payload.get("writable", payload.get("ppma")) is not False:
        return None
    item_id = payload.get("id")
    if not isinstance(item_id, str) or not item_id.strip():
        return None
    container: str | None = None
    kind: str | None = None
    for field, name in (("calendar", "calendar"), ("list", "list")):
        value = payload.get(field)
        if isinstance(value, str) and value.strip():
            container, kind = value.strip(), name
            break
    fact = (
        f"in your {container} {kind}; PPMA can read it but not change it"
        if container is not None
        else "PPMA can read it but not change it"
    )
    return item_id.strip(), container, kind, fact


def _names_item(entry: Entry, item_id: str) -> bool:
    """Whether the entry's data names this item (its id, or the work URI an app reports)."""
    folded = item_id.casefold()
    return any(
        isinstance(value, str) and value.strip().casefold() == folded
        for key, value in entry.claim.data.items()
        if key in ("id", "work")
    )


def _with_fact_text(text: str, fact: str) -> str:
    sentence = fact[0].upper() + fact[1:]
    if not sentence.endswith((".", "!", "?")):
        sentence += "."
    if sentence in text:
        return text
    base = _FACT_SENTENCE.sub("", text).rstrip()
    if base and not base.endswith((".", "!", "?")):
        base += "."
    return f"{base} {sentence}" if base else sentence


def _annotated(
    entry: Entry, item_id: str, container: str | None, kind: str | None, fact: str
) -> Entry | None:
    data: dict[str, JsonValue] = dict(entry.claim.data)
    wanted: dict[str, JsonValue] = {"id": item_id, "changeable": False, "ppma": False}
    if container is not None and kind is not None:
        wanted[kind] = container
    text = _with_fact_text(entry.claim.text, fact)
    changed = any(data.get(key) != value for key, value in wanted.items())
    if not changed and text == entry.claim.text:
        return None
    data.update(wanted)
    return entry.model_copy(update={"claim": Claim(text=text, data=data)})


_FACT_SENTENCE = re.compile(
    r"\s*(?:In your [^.;]+ (?:calendar|list); )?PPMA can read it but not change it\.?",
    re.IGNORECASE,
)
"""The sentence :func:`_with_fact_text` appends, so a later permission can take it away."""


def _cleared(entry: Entry) -> Entry:
    """The entry without the read-only mark: the owner has since allowed changes (#1094)."""
    data: dict[str, JsonValue] = {
        key: value
        for key, value in entry.claim.data.items()
        if key not in ("changeable", "ppma", "calendar", "list")
    }
    text = _FACT_SENTENCE.sub("", entry.claim.text).rstrip()
    return entry.model_copy(update={"claim": Claim(text=text, data=data)})


def _writable_item(message: Message) -> str | None:
    """The id of an event whose item the owner allows PPMA to change, else ``None``."""
    payload = message.payload
    item_id = payload.get("id")
    writable = payload.get("writable")
    allowed = writable is True or (writable is None and payload.get("ppma") is True)
    if not allowed or not isinstance(item_id, str) or not item_id.strip():
        return None
    return item_id.strip()


def mark_unchangeable(
    entries: Entries, events: Sequence[Message], before: Collection[str] = ()
) -> tuple[str, ...]:
    """Put each read-only event's fact on the entries it shaped; return one note per entry.

    An entry is the event's when it names its item, or is new in this replay and carries the
    event as evidence: an older entry the event merely reinforced (a relation, a same-titled
    event of PPMA's own calendar) is never stamped, and one naming a different item never is.
    Annotating is idempotent; a command guard then reads ``changeable: false`` rather than
    inferring it from the model's wording. An event of an item the owner allowed since
    (``writable``) takes the mark off the entries that name it.
    """
    notes: list[str] = []
    for message in events:
        writable = _writable_item(message)
        if writable is not None:
            for entry_id, entry in sorted(entries.items()):
                if (
                    entry.active
                    and entry.claim.data.get("changeable") is False
                    and _names_item(entry, writable)
                ):
                    entries[entry_id] = _cleared(entry)
                    notes.append(f"changeable: {entry_id} may now be changed")
            continue
        found = item_fact(message)
        if found is None:
            continue
        item_id, container, kind, fact = found
        for entry_id, entry in sorted(entries.items()):
            if not entry.active:
                continue
            shaped = entry_id not in before and any(
                replica.event_id == message.id for replica in entry.evidence
            )
            known = _names_item(entry, item_id)
            other = entry.claim.data.get("id") not in (None, item_id)
            if not (shaped or known) or (other and not known):
                continue
            updated = _annotated(entry, item_id, container, kind, fact)
            if updated is None:
                continue
            entries[entry_id] = updated
            notes.append(f"read-only: {entry_id} is {fact}")
    return tuple(notes)
