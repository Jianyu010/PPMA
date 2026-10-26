"""Handles: each app's address of the item an entry is about (ADR-0046).

When several apps report one real-world item (Google Calendar and EventKit, GitHub and
Reminders), the entry keeps one handle per app: the app's item id, its container and whether PPMA
may change the item through it. Handles are the Core's, never a verb's. One ``(app, item id)`` is
on at most one active entry, and an entry holds at most one handle per app. An entry stored
before handles reads as one ``legacy`` handle derived from its ``source_app`` and
``claim.data`` (point 7), never written back. Pure: reads and returns entries, imports only from
the surface.
"""

from collections.abc import Iterable, Mapping

from ppma.core.surface.entry import Entries, Entry, Handle, JsonValue

CONTAINER_KINDS = ("calendar", "list")
"""The ``claim.data`` / payload fields that name an item's container (#1092)."""


def item_key(item_id: str) -> str:
    """How item ids compare: stripped and case-folded, as ``core.changeability`` keys them."""
    return item_id.strip().casefold()


def _legacy(entry: Entry) -> Handle | None:
    """The one handle an entry stored before handles implies, if its data names an item."""
    data = entry.claim.data
    item_id = data.get("id")
    if entry.source_app is None or not isinstance(item_id, str) or not item_id.strip():
        return None
    changeable = data.get("changeable")
    container, kind = _container(data)
    return Handle(
        app=entry.source_app,
        item_id=item_id.strip(),
        container=container,
        kind=kind,
        changeable=changeable if isinstance(changeable, bool) else None,
        event_id="",
        seen_at=entry.times.last_seen,
        by="legacy",
    )


def _container(data: Mapping[str, JsonValue]) -> tuple[str | None, str | None]:
    for kind in CONTAINER_KINDS:
        value = data.get(kind)
        if isinstance(value, str) and value.strip():
            return value.strip(), kind
    return None, None


def handles_of(entry: Entry) -> tuple[Handle, ...]:
    """The entry's handles: its own, else the one its stored data implies (point 7)."""
    if entry.handles:
        return entry.handles
    legacy = _legacy(entry)
    return (legacy,) if legacy is not None else ()


def handle_for(entry: Entry, app: str) -> Handle | None:
    """The entry's handle for ``app``, if it has one."""
    return next((handle for handle in handles_of(entry) if handle.app == app), None)


def _same(handle: Handle, app: str, item_id: str) -> bool:
    return handle.app == app and item_key(handle.item_id) == item_key(item_id)


def find_holder(entries: Iterable[Entry], app: str, item_id: str) -> Entry | None:
    """The active entry holding ``app``'s handle for ``item_id`` (point 3), if any.

    Only stored handles count: a legacy entry is found by its data as before (``identity``)."""
    return next(
        (
            entry
            for entry in sorted(entries, key=lambda candidate: candidate.entry_id)
            if entry.active and any(_same(handle, app, item_id) for handle in entry.handles)
        ),
        None,
    )


def with_handle(entry: Entry, handle: Handle) -> Entry:
    """The entry with ``handle`` in place of the same app's handle: one per app per entry, so an
    item an app reports under a new id never leaves its stale id to decide (#1333 F1).

    A legacy entry first keeps its implied handle, so a second app's handle never hides the
    first. A handle restated for the same item keeps how it first joined (``by``)."""
    current = list(handles_of(entry))
    for index, old in enumerate(current):
        if old.app == handle.app:
            same = item_key(old.item_id) == item_key(handle.item_id)
            by = old.by if same and old.by != "legacy" else handle.by
            current[index] = handle.model_copy(update={"by": by})
            break
    else:
        current.append(handle)
    kept = tuple(
        old.model_copy(update={"by": "own"}) if old.by == "legacy" else old for old in current
    )
    return entry.model_copy(update={"handles": kept})


def without_handle(entry: Entry, app: str, item_id: str) -> Entry:
    """The entry without ``app``'s handle for ``item_id`` (a removal report, or a move)."""
    kept = tuple(handle for handle in entry.handles if not _same(handle, app, item_id))
    return entry if len(kept) == len(entry.handles) else entry.model_copy(update={"handles": kept})


def place_handle(entries: Entries, entry_id: str, handle: Handle) -> str | None:
    """Put ``handle`` on ``entry_id``, taking it off any other active entry (one handle, one
    entry). Returns the entry it moved from, if any."""
    moved: str | None = None
    for other_id, other in sorted(entries.items()):
        if other_id == entry_id or not other.active:
            continue
        lighter = without_handle(other, handle.app, handle.item_id)
        if lighter is not other:
            entries[other_id] = lighter
            moved = other_id
    entries[entry_id] = with_handle(entries[entry_id], handle)
    return moved


def can_change(entry: Entry, app: str | None) -> bool:
    """Whether PPMA may change the entry's item through ``app`` (point 6).

    ``app``'s own handle decides when it has one. A command to an app with no handle (a
    ``ui.ask`` to the inbox) may offer a change while any handle is not ``changeable: false``;
    an entry with no handle keeps #1092's ``claim.data.changeable``.
    """
    handles = handles_of(entry)
    if not handles:
        return entry.claim.data.get("changeable") is not False
    own = next((handle for handle in handles if handle.app == app), None)
    if own is not None:
        return own.changeable is not False
    return any(handle.changeable is not False for handle in handles)


def others_can_change(entry: Entry, app: str) -> bool:
    """Whether another app's stored handle may change the item: then the claim says nothing
    about ``app``'s read-only copy, which its handle carries (point 7)."""
    return any(handle.app != app and handle.changeable is not False for handle in entry.handles)
