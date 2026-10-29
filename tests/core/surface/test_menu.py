"""The menu: one short line per visible entry, and a header that says what is not shown (#1767)."""

import json
from typing import Any

import pytest

from ppma.core.surface.entry import Entries, Entry, Handle, Origin, Tier
from ppma.core.surface.menu import MENU_FORMAT, PREVIEW_CHARS, menu_item, preview, render_menu
from ppma.core.surface.render import render_entry
from tests.core.surface.helpers import add, app_actor, at, core_actor


def _space() -> Entries:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="b-first", text="Weight 78.4 kg", confidence=0.9)
    add(entries, core_actor(), entry_id="a-second", text="Sleeps at 23:00", confidence=0.5)
    add(
        entries,
        app_actor("health", when=at(1)),
        entry_id="later",
        category="goal",
        text="70 kg by Dec 31",
        tier=Tier.PROFILE,
        origin=Origin.APP,
        source_app="health",
        confidence=0.3,
    )
    return entries


def _block(text: str) -> dict[str, Any]:
    parsed: dict[str, Any] = json.loads(text)
    return parsed


def _handle(
    app: str,
    item_id: str,
    *,
    kind: str | None = None,
    container: str | None = None,
    changeable: bool | None = None,
) -> Handle:
    return Handle(
        app=app,
        item_id=item_id,
        container=container,
        kind=kind,
        changeable=changeable,
        event_id=f"ev-{app}",
        seen_at=at(1),
    )


def _handled(entry: Entry, *handles: Handle) -> Entry:
    return entry.model_copy(update={"handles": handles})


def test_a_menu_line_carries_id_category_app_and_a_preview() -> None:
    entries = _space()
    assert menu_item(entries["later"]) == {
        "id": "later",
        "category": "goal",
        "app": ["health"],
        "preview": "70 kg by Dec 31",
    }


def test_an_entry_no_app_reported_has_an_empty_app_array() -> None:
    """ID17: ``app`` is ``[]``, present and not null or ``""`` — "no app" must be sayable."""
    entries: Entries = {}
    line = menu_item(add(entries, core_actor(), entry_id="core", text="Runs on Tuesdays"))
    assert line == {"id": "core", "category": "fact", "app": [], "preview": "Runs on Tuesdays"}
    assert "app" in line


def test_an_entry_two_apps_hold_names_both_sorted_and_never_a_primary() -> None:
    """ID16: calendar and mail both hold the item and ``source_app`` repeats one of them.

    The line names both in sorted order — "calendar" before "mail" is the sort, not a choice of
    primary — and the details keep each handle's own item id, container and changeability.
    """
    entries: Entries = {}
    reported = add(
        entries,
        app_actor("mail", when=at(1)),
        entry_id="both",
        category="commitment",
        text="Send the tax form by Friday",
        origin=Origin.APP,
        source_app="mail",
    )
    entry = _handled(
        reported,
        _handle("calendar", "g-71", kind="calendar", container="Personal", changeable=False),
        _handle("mail", "m-9", kind="list", container="INBOX", changeable=True),
    )
    line = menu_item(entry)
    assert line["app"] == ["calendar", "mail"]
    details = render_entry(entry)
    assert details["handles"] == [
        {"app": "calendar", "id": "g-71", "calendar": "Personal", "changeable": False},
        {"app": "mail", "id": "m-9", "list": "INBOX", "changeable": True},
    ]


def test_an_app_named_by_both_the_report_and_a_handle_appears_once() -> None:
    entries: Entries = {}
    reported = add(
        entries,
        app_actor("health", when=at(1)),
        entry_id="own",
        category="goal",
        text="70 kg by Dec 31",
        origin=Origin.APP,
        source_app="health",
    )
    entry = _handled(reported, _handle("health", "h-1"))
    assert menu_item(entry)["app"] == ["health"]


def test_a_handles_app_is_named_even_when_the_report_came_from_elsewhere() -> None:
    """``source_app`` is who first reported the entry; a later app's handle still names it."""
    entries: Entries = {}
    inferred = add(entries, core_actor(), entry_id="inferred", text="Dentist on the 14th")
    entry = _handled(inferred, _handle("calendar", "g-5", kind="calendar", container="Personal"))
    assert menu_item(entry)["app"] == ["calendar"]


def test_the_preview_is_cut_by_character_not_by_utf8_byte() -> None:
    entries: Entries = {}
    entry = add(entries, core_actor(), text="健" * 250)
    assert len(preview(entry).encode()) == 300  # 100 characters, three UTF-8 bytes each
    assert preview(entry) == "健" * PREVIEW_CHARS


def test_a_short_claim_is_shown_whole_and_a_long_one_is_a_prefix() -> None:
    entries: Entries = {}
    short = add(entries, core_actor(), entry_id="s", text="Weight 78.4 kg")
    long = add(entries, core_actor(), entry_id="l", text="x" * 400)
    assert preview(short) == "Weight 78.4 kg"
    assert preview(long) == "x" * PREVIEW_CHARS


def test_the_preview_collapses_whitespace_so_a_claim_stays_one_line() -> None:
    entries: Entries = {}
    entry = add(entries, core_actor(), text="Weight\n  78.4\tkg  \n")
    assert preview(entry) == "Weight 78.4 kg"
    assert "\n" not in preview(entry)


def test_the_header_counts_the_visible_set_and_the_listed_subset() -> None:
    entries = _space()
    block = _block(render_menu(list(entries.values()), listed=[entries["b-first"]]))
    assert block["menu"] == {
        "format": MENU_FORMAT,
        "scope": "external",
        "visible_total": 3,
        "menu_shown": 1,
        "details_shown": 0,
        "menu_incomplete": True,
    }
    assert [line["id"] for line in block["entries"]] == ["b-first"]


def test_a_menu_that_lists_everything_says_it_is_complete() -> None:
    entries = _space()
    block = _block(render_menu(list(entries.values())))
    assert block["menu"]["menu_shown"] == 3
    assert block["menu"]["visible_total"] == 3
    assert block["menu"]["menu_incomplete"] is False


def test_an_empty_surface_is_a_complete_empty_menu() -> None:
    block = _block(render_menu([]))
    assert block["menu"]["visible_total"] == 0
    assert block["menu"]["menu_incomplete"] is False
    assert block["entries"] == []


def test_an_expanded_entry_keeps_its_menu_line_and_details_are_counted() -> None:
    entries = _space()
    block = _block(render_menu(list(entries.values()), details_shown=2))
    assert block["menu"]["details_shown"] == 2
    assert len(block["entries"]) == 3


def test_lines_sort_by_creation_then_id_whatever_order_they_arrive_in() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="b", text="second by id")
    add(entries, core_actor(), entry_id="a", text="first by id")
    add(entries, core_actor(when=at(1)), entry_id="0", text="created later")
    forward = render_menu(list(entries.values()))
    backward = render_menu(list(reversed(list(entries.values()))))
    assert forward == backward
    assert [line["id"] for line in _block(forward)["entries"]] == ["a", "b", "0"]


def test_the_same_entries_render_to_the_same_text() -> None:
    entries = _space()
    once = render_menu(list(entries.values()))
    assert render_menu(list(entries.values())) == once


def test_unrendered_claim_text_never_reaches_the_menu() -> None:
    entries: Entries = {}
    add(entries, core_actor(), entry_id="long", text=("a" * PREVIEW_CHARS) + "TAIL-MUST-NOT-APPEAR")
    rendered = render_menu(list(entries.values()))
    assert "TAIL-MUST-NOT-APPEAR" not in rendered


def test_a_listed_entry_outside_the_visible_set_is_rejected() -> None:
    visible: Entries = {}
    add(visible, core_actor(), entry_id="seen", text="On the surface")
    elsewhere: Entries = {}
    hidden = add(elsewhere, core_actor(), entry_id="hidden", text="Not on it")
    with pytest.raises(ValueError, match="hidden"):
        render_menu(list(visible.values()), listed=[hidden])


def test_details_shown_cannot_be_negative() -> None:
    with pytest.raises(ValueError, match="negative"):
        render_menu([], details_shown=-1)


def test_the_header_and_a_line_keep_a_stable_field_order() -> None:
    """Field order is part of ``menu-v2``: what a reader records is the block text (#1767 §5.3)."""
    entries = _space()
    block = _block(render_menu(list(entries.values())))
    assert list(block["menu"]) == [
        "format",
        "scope",
        "visible_total",
        "menu_shown",
        "details_shown",
        "menu_incomplete",
    ]
    lines = {line["id"]: line for line in block["entries"]}
    assert list(lines["later"]) == ["id", "category", "app", "preview"]
    assert list(lines["b-first"]) == ["id", "category", "app", "preview"]


def test_the_scope_goes_into_the_header() -> None:
    block = _block(render_menu([], scope="internal"))
    assert block["menu"]["scope"] == "internal"
