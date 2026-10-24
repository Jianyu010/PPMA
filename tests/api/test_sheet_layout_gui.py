"""#885: a settings sheet docks beside the home on a wide window instead of covering it.

Reads ``styles.css`` and ``main.js``: from 820px the sheet takes a left column, the home gets the
same width as left padding (so "PPMA is listening." stays visible beside it), no scrim dims it, and
the sheet is not modal; closing removes the padding. Below 820px the sheet still slides over a
dimmed home. The right pane is too narrow for feed and orbit side by side until 1440px, so there
they stack, as on a narrow window.

#1342: only "What PPMA knows" moves the home (``body.sheet-push``); a settings sheet sits over the
home's left side and leaves it, orbit included, where it was.
"""

import re

from ppma.api.gui import ASSETS

STYLES = (ASSETS / "styles.css").read_text(encoding="utf-8")
MAIN = (ASSETS / "js" / "main.js").read_text(encoding="utf-8")


def _media(query: str) -> str:
    """The body of the first ``@media <query>`` block (one level of nested rules)."""
    start = STYLES.index(f"@media {query} {{")
    body = STYLES[start:]
    depth, end = 0, 0
    for i, char in enumerate(body):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                end = i
                break
    return body[: end + 1]


def test_wide_window_docks_the_sheet_and_moves_the_home_right() -> None:
    docked = _media("(min-width: 820px)")
    assert "--sheet-w: clamp(" in docked
    assert ".sheet { width: var(--sheet-w);" in docked
    assert "body.sheet-push #app { padding-left: var(--sheet-w); }" in docked
    # No dimmed backdrop beside a docked sheet.
    assert ".scrim { display: none; }" in docked


def test_closing_the_sheet_restores_the_full_width_home() -> None:
    # The padding exists only while body has sheet-push, and closing removes that class.
    assert re.findall(r"padding-left: var\(--sheet-w\)", STYLES) == ["padding-left: var(--sheet-w)"]
    close = MAIN.split("function closeSheet()", 1)[1].split("\n  }\n", 1)[0]
    assert 'document.body.classList.remove("sheet-open", "sheet-push");' in close


def test_only_what_ppma_knows_moves_the_home() -> None:
    # #1342: openSheet sets sheet-push for knows and clears it for every settings page, so a
    # settings sheet never pads or restacks the home and the orbit stays in view.
    open_sheet = MAIN.split("function openSheet(page)", 1)[1].split("\n  }\n", 1)[0]
    assert 'document.body.classList.toggle("sheet-push", page === "knows");' in open_sheet
    assert "body.sheet-open #app" not in STYLES
    assert "body.sheet-open .home" not in STYLES
    assert "body.sheet-open .orbit" not in STYLES
    # A sheet over the still home keeps its edge shadow.
    assert "body:not(.sheet-push) .sheet { box-shadow:" in _media("(min-width: 820px)")


def test_the_right_pane_stacks_feed_and_orbit_until_both_fit() -> None:
    stacked = _media("(min-width: 820px) and (max-width: 1440px)")
    assert "body.sheet-push .home.linked { display: block; padding: 0; }" in stacked
    assert "body.sheet-push .orbit-side { position: static;" in stacked
    # Percent, not vw: the orbit sits in the pane, not the window, so it never overflows it.
    assert "body.sheet-push .orbit { width: min(340px, 86%); }" in stacked


def test_narrow_window_keeps_the_overlay_and_main_js_matches_the_breakpoint() -> None:
    # Outside the docked query the sheet keeps its overlay width and the scrim stays.
    base = STYLES.split(".sheet {", 1)[1].split("}", 1)[0]
    assert "width: min(540px, 100%);" in base
    assert ".sheet-open .scrim { opacity: 1; }" in STYLES
    assert 'const DOCKED = window.matchMedia("(min-width: 820px)");' in MAIN


def test_a_docked_sheet_is_not_modal() -> None:
    assert 'sheet.setAttribute("aria-modal", String(!DOCKED.matches))' in MAIN
    assert 'DOCKED.addEventListener("change", onDockChange);' in MAIN
    open_sheet = MAIN.split("function openSheet(page)", 1)[1].split("\n  }\n", 1)[0]
    assert "dock();" in open_sheet


def test_narrowing_with_a_sheet_open_moves_focus_into_it() -> None:
    # Below 820px an open sheet turns modal again over a dimmed home (#1203): the listener takes
    # focus off the home and puts it on the sheet's close button.
    assert 'DOCKED.addEventListener("change", onDockChange);' in MAIN
    on_dock_change = MAIN.split("const onDockChange = ", 1)[1].split("\n", 1)[0]
    assert "dock();" in on_dock_change
    assert "!DOCKED.matches" in on_dock_change
    assert "!sheet.hidden" in on_dock_change
    assert "sheet.contains(document.activeElement)" in on_dock_change
    assert 'sheet.querySelector(".icon-btn")?.focus()' in on_dock_change
