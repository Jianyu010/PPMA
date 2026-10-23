"""Read-only app items as a plain fact on the entries they shape (#1092).

Some apps read more than they may change: ``eventkit`` senses every calendar and list but writes
only its own. Their events already say so in the payload (``ppma: false``). The Core turns that
fact into an entry fact the Commander reads: the claim says, in plain words, where the item lives
and that PPMA can read it but not change it, and its data carries ``changeable: false`` (with the
item's id and container) so the deterministic command guard never has to guess from wording.

The newest report wins (#1123): each event's report gives way to the newest one recorded for its
item (``ppma.core.changeability``), and the Commander's view applies the newest reports too.
"""

import re
from collections.abc import Collection, Mapping, Sequence

from ppma.core.changeability import Report, item_key, newer, report_of
from ppma.core.surface.entry import Claim, Entries, Entry, JsonValue
from ppma.core.surface.handles import others_can_change, with_handle
from ppma_contracts.envelope import Message


def _fact(report: Report) -> str:
    """The plain sentence of a read-only report: where the item lives and what PPMA may do."""
    if report.container is not None and report.kind is not None:
        return f"in your {report.container} {report.kind}; PPMA can read it but not change it"
    return "PPMA can read it but not change it"


def _names_item(entry: Entry, item_id: str) -> bool:
    """Whether the entry's data names this item (its id, or the work URI an app reports)."""
    folded = item_id.casefold()
    return any(
        isinstance(value, str) and value.strip().casefold() == folded
        for key, value in entry.claim.data.items()
        if key in ("id", "work")
    )


def _without_fact(text: str, data: Mapping[str, JsonValue]) -> str:
    """``text`` without the read-only sentence. The container the entry stores is matched as it
    is first, so a name with a dot (``jianyu010@gmail.com``) loses its clause too (review F17)."""
    for kind in ("calendar", "list"):
        container = data.get(kind)
        if isinstance(container, str) and container:
            own = re.compile(
                rf"\s*In your {re.escape(container)} {kind}; PPMA can read it but not change it\.?",
                re.IGNORECASE,
            )
            text = own.sub("", text)
    return _FACT_SENTENCE.sub("", text).rstrip()


def _with_fact_text(text: str, fact: str, data: Mapping[str, JsonValue]) -> str:
    sentence = fact[0].upper() + fact[1:]
    if not sentence.endswith((".", "!", "?")):
        sentence += "."
    if sentence in text:
        return text
    base = _without_fact(text, data)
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
    text = _with_fact_text(entry.claim.text, fact, entry.claim.data)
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
    text = _without_fact(entry.claim.text, entry.claim.data)
    return entry.model_copy(update={"claim": Claim(text=text, data=data)})


def _handle_says(entry: Entry, report: Report) -> Entry:
    """The entry with the report's app's stored handle saying what the report says (ADR-0046)."""
    for handle in entry.handles:
        if handle.app == report.app and item_key(handle.item_id) == item_key(report.item_id):
            container = report.container or handle.container
            kind = report.kind or handle.kind
            said = handle.model_copy(
                update={"changeable": report.writable, "container": container, "kind": kind}
            )
            return with_handle(entry, said) if said != handle else entry
    return entry


def _clear(entries: Entries, entry_id: str, entry: Entry, report: Report, notes: list[str]) -> None:
    entry = _handle_says(entry, report)
    entries[entry_id] = entry
    if entry.claim.data.get("changeable") is False:
        entries[entry_id] = _cleared(entry)
        notes.append(f"changeable: {entry_id} may now be changed")


def _stamp(entries: Entries, entry_id: str, entry: Entry, report: Report, notes: list[str]) -> None:
    entry = _handle_says(entry, report)
    entries[entry_id] = entry
    fact = _fact(report)
    if others_can_change(entry, report.app):
        # ADR-0046 point 7: another app may change the item, so the claim must not say PPMA
        # cannot; the read-only copy is on its own handle.
        if entry.claim.data.get("changeable") is False:
            entries[entry_id] = _cleared(entry)
        notes.append(f"read-only: {report.app}'s copy of {entry_id} is {fact}")
        return
    updated = _annotated(entry, report.item_id, report.container, report.kind, fact)
    if updated is not None:
        entries[entry_id] = updated
        notes.append(f"read-only: {entry_id} is {fact}")


def unstamp_shared(entries: Entries, entry_id: str) -> bool:
    """Take #1092's sentence off an entry a stored handle may change (ADR-0046 point 7): the
    sentence says PPMA cannot change the item, which any such handle disproves, whichever app
    stamped it and whether or not the entry has a ``source_app`` (#1333 F2)."""
    entry = entries[entry_id]
    if entry.claim.data.get("changeable") is not False:
        return False
    if not any(handle.changeable is not False for handle in entry.handles):
        return False  # unknown writability may change it, as ``can_change`` reads it
    entries[entry_id] = _cleared(entry)
    return True


def mark_unchangeable(
    entries: Entries,
    events: Sequence[Message],
    before: Collection[str] = (),
    newest: Mapping[tuple[str, str], Report] | None = None,
) -> tuple[str, ...]:
    """Put each read-only event's fact on the entries it shaped; return one note per entry.

    An entry is the event's when it names its item, or is new in this replay and carries the
    event as evidence: an older entry the event merely reinforced (a relation, a same-titled
    event of PPMA's own calendar) is never stamped, and one naming a different item never is.
    Annotating is idempotent; a command guard then reads ``changeable: false`` rather than
    inferring it from the model's wording. An event of an item the owner allowed since
    (``writable``) takes the mark off the entries that name it.

    ``newest`` is the newest report recorded per ``(app, item_key)``: an event older than it
    gives way to it, so intake reaching reports out of order (a lagging lane, a re-read) never
    lets an older one win (#1123).
    """
    notes: list[str] = []
    for message in events:
        report = report_of(message)
        if report is None:
            continue
        recorded = (newest or {}).get((report.app, item_key(report.item_id)))
        # The record wins unless the event is strictly newer: on a tie it is the later-recorded
        # report, as the store keeps it (review F13).
        if recorded is not None and report.at <= recorded.at:
            report = recorded
        for entry_id, entry in sorted(entries.items()):
            if not entry.active:
                continue
            known = _names_item(entry, report.item_id)
            shaped = entry_id not in before and any(
                replica.event_id == message.id for replica in entry.evidence
            )
            if report.writable:
                if known:
                    _clear(entries, entry_id, entry, report, notes)
                elif shaped and entry.claim.data.get("id") is None:
                    # The event's own new entry still names its item, so a move can (review F9).
                    data: dict[str, JsonValue] = {**entry.claim.data, "id": report.item_id}
                    entries[entry_id] = entry.model_copy(
                        update={"claim": Claim(text=entry.claim.text, data=data)}
                    )
                continue
            other = entry.claim.data.get("id") not in (None, report.item_id)
            if (shaped or known) and not (other and not known):
                _stamp(entries, entry_id, entry, report, notes)
    return tuple(notes)


def apply_newest(entries: Entries, reports: Sequence[Report]) -> tuple[str, ...]:
    """Make each active entry naming a reported item read as its newest report says (#1123).

    One pass indexes the entries by the item they name; only those are touched. An entry an app
    shaped matches only that app's reports, and those of the apps whose handles it holds
    (ADR-0046); of several matching reports of one app (an ``id`` and a
    ``work`` both reported) the newest wins.
    """
    by_item: dict[str, list[str]] = {}
    by_handle: dict[tuple[str, str], list[str]] = {}
    for entry_id, entry in sorted(entries.items()):
        if not entry.active:
            continue
        for handle in entry.handles:
            by_handle.setdefault((handle.app, item_key(handle.item_id)), []).append(entry_id)
        for key in ("id", "work"):
            value = entry.claim.data.get(key)
            if isinstance(value, str) and value.strip():
                named = by_item.setdefault(item_key(value), [])
                if entry_id not in named:
                    named.append(entry_id)
    chosen: dict[tuple[str, str], Report] = {}
    for report in reports:
        key = item_key(report.item_id)
        handled = by_handle.get((report.app, key), [])
        for entry_id in dict.fromkeys((*by_item.get(key, ()), *handled)):
            source = entries[entry_id].source_app
            if source is not None and source != report.app and entry_id not in handled:
                continue
            if newer(report, chosen.get((entry_id, report.app))):
                chosen[(entry_id, report.app)] = report
    notes: list[str] = []
    for (entry_id, _), report in sorted(chosen.items()):
        entry = entries[entry_id]
        if report.writable:
            _clear(entries, entry_id, entry, report, notes)
        else:
            _stamp(entries, entry_id, entry, report, notes)
    return tuple(notes)
