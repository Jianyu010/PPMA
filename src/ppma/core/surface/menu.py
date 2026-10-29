"""The menu: every visible entry as one short line a model can point at (#1767, from #1403 §4).

The design of record is #1403 §4; the section numbers below are the 2026-10-27 Core thin-surface
handoff's (§5.3 for the header, §5.4 for the four fields).

A surface used to be rendered as its entries' full text. Under Stage A the default representation
is a *menu*: for each visible entry its id, its category, the apps it came from and a preview of at
most :data:`PREVIEW_CHARS` characters. The model reads many of these cheaply, and asks for the few
entries it needs in full, which then arrive as ``SURFACE_DETAILS_EXTERNAL``.

Two properties matter more than the layout. A menu line is a *pointer*, not evidence of having read
the entry — ``ReadCoverage`` counts only full text — and the header says how much of the surface the
menu is showing, so a bounded window can never be read as "the surface holds nothing else".

This module is pure in the strict sense (handoff §10): it takes entries and returns text. It reads
no storage, imports no other Core module — only the entry model beside it — and holds no state.
"""

import json
from collections.abc import Sequence
from datetime import datetime

from ppma.core.surface.entry import Entry, JsonValue

PREVIEW_CHARS = 100
"""How many Unicode characters of an entry's claim a menu line shows (handoff §5.4).

Characters, not UTF-8 bytes: a CJK claim would otherwise be cut at a third of the length a Latin
one gets, which is exactly where a preview stops being a usable hint.
"""

MENU_FORMAT = "menu-v2"
"""The menu's format version. It appears in the header and in a read set, so a reader can tell
which shape of menu a recorded reading came from (#1767 §5.3).

``menu-v2`` is ``menu-v1`` with a different ``app`` field: an always-present array of the entry's
apps instead of the entry's single ``source_app``, omitted when it had none (§4.2 requirement 5).
The item's shape changed, so the version had to: a reading recorded as ``menu-v1`` says the
line's app was a string, and the handoff requires an incompatible layout to be told apart rather
than reinterpreted (§5.3, and its §5 note on invalidating a session across a layout change)."""


def preview(entry: Entry, *, limit: int = PREVIEW_CHARS) -> str:
    """The claim's opening, on one line, at most ``limit`` Unicode characters.

    Whitespace is collapsed first, so a claim carrying newlines cannot break the one-line-per-entry
    shape the menu relies on; the cut is by character rather than by UTF-8 byte, because a CJK
    claim would otherwise lose two thirds of the length a Latin one gets (§5.4). No ellipsis is
    appended: it would spend characters to say what the framing already says.
    """
    return " ".join(entry.claim.text.split())[:limit]


def menu_apps(entry: Entry) -> tuple[str, ...]:
    """The apps a menu line names (§4.2 requirement 5): the Core's non-empty ``source_app`` and
    every handle's ``app``, as one array, sorted and deduplicated.

    Sorted and deduplicated rather than reduced to one "primary" app, because an entry several
    apps report (ADR-0046) has no primary: ``source_app`` is only the app whose report created the
    entry, and on most entries it names a handle's app again. An entry no app reported, and none
    of whose items an app holds, has no app to name at all and says so with ``[]`` - not by
    leaving the key out and not with an empty string. A reader has to be able to tell "no app"
    from "this line predates the field", and a missing key reads as the second.

    This is a projection, not a grant: it is not the entry's ``origin``, and it carries none of a
    handle's permissions or ids. Those stay in the details, which is where a reader may act on
    them (§4.2 requirement 5, last clause).
    """
    named = {app for app in (entry.source_app, *(handle.app for handle in entry.handles)) if app}
    return tuple(sorted(named))


def menu_item(entry: Entry) -> dict[str, JsonValue]:
    """One entry's menu line: identity and a hint, never the claim.

    ``app`` is always an array, ``[]`` when no app reported the entry and no app holds its item
    (§4.2 requirement 5). It is not the origin and not a permission.
    """
    item: dict[str, JsonValue] = {"id": entry.entry_id, "category": entry.category}
    item["app"] = list(menu_apps(entry))
    item["preview"] = preview(entry)
    return item


def _order(entry: Entry) -> tuple[datetime, str]:
    return (entry.times.first_seen, entry.entry_id)


def render_menu(
    visible: Sequence[Entry],
    *,
    listed: Sequence[Entry] | None = None,
    details_shown: int = 0,
    scope: str = "external",
) -> str:
    """The menu block's text: a header saying how much is shown, then one line per listed entry.

    ``visible`` is the whole authoritative set this request could read — it is what
    ``visible_total`` counts, and it is not the same thing as what is listed. ``listed`` defaults to
    all of ``visible``; a caller that must bound the menu passes the subset it chose, and the header
    then says so through ``menu_shown`` and ``menu_incomplete``, which is the only thing that lets a
    reader tell "nothing else exists" from "nothing else is shown" (§5.3). ``details_shown`` counts
    the entries whose full text this request also carries; they keep their menu line, so an expanded
    entry is still visible as a pointer.

    Lines are ordered by creation time then id, the order ``render_surface`` uses, so the two
    representations of one space sort identically.
    """
    if details_shown < 0:
        raise ValueError("details_shown cannot be negative")
    everything = sorted(visible, key=_order)
    shown = everything if listed is None else sorted(listed, key=_order)
    known = {entry.entry_id for entry in everything}
    unknown = sorted(entry.entry_id for entry in shown if entry.entry_id not in known)
    if unknown:
        raise ValueError(f"listed entries not visible: {', '.join(unknown)}")
    header: dict[str, JsonValue] = {
        "format": MENU_FORMAT,
        "scope": scope,
        "visible_total": len(everything),
        "menu_shown": len(shown),
        "details_shown": details_shown,
        "menu_incomplete": len(shown) != len(everything),
    }
    block: dict[str, JsonValue] = {"menu": header, "entries": [menu_item(entry) for entry in shown]}
    return json.dumps(block, ensure_ascii=False, separators=(", ", ": "))
