"""The menu: every visible entry as one short line a model can point at (#1767, from #1403 §4).

The design of record is #1403 §4; the section numbers below are the 2026-10-27 Core thin-surface
handoff's (§5.3 for the header, §5.4 for the four fields).

A surface used to be rendered as its entries' full text. Under Stage A the default representation
is a *menu*: for each visible entry its id, its category, the app it came from and a preview of at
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

MENU_FORMAT = "menu-v1"
"""The menu's format version. It appears in the header and in a read set, so a reader can tell
which shape of menu a recorded reading came from (#1767 §5.3)."""


def preview(entry: Entry, *, limit: int = PREVIEW_CHARS) -> str:
    """The claim's opening, on one line, at most ``limit`` Unicode characters.

    Whitespace is collapsed first, so a claim carrying newlines cannot break the one-line-per-entry
    shape the menu relies on; the cut is by character rather than by UTF-8 byte, because a CJK
    claim would otherwise lose two thirds of the length a Latin one gets (§5.4). No ellipsis is
    appended: it would spend characters to say what the framing already says.
    """
    return " ".join(entry.claim.text.split())[:limit]


def menu_item(entry: Entry) -> dict[str, JsonValue]:
    """One entry's menu line: identity and a hint, never the claim.

    ``app`` is present only for an entry that came from an app; the user's own words and
    PPMA's own inferences have no app to name, and inventing one would be a lie about origin.
    """
    item: dict[str, JsonValue] = {"id": entry.entry_id, "category": entry.category}
    if entry.source_app is not None:
        item["app"] = entry.source_app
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
