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
    assert re.findall(r"\S+ #app \{ padding-left: var\(--sheet-w\)", STYLES) == [
        "body.sheet-push #app { padding-left: var(--sheet-w)"
    ]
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


def test_the_knows_button_stays_beside_a_settings_sheet() -> None:
    # #1346: the knows button sits in the titlebar under the fixed sheet; beside a settings sheet
    # the titlebar starts at the sheet's edge, so What PPMA knows stays one click away.
    docked = _media("(min-width: 820px)")
    assert "body.sheet-open:not(.sheet-push) .titlebar { margin-left: var(--sheet-w); }" in docked


def test_the_wordmark_centres_beside_a_settings_sheet() -> None:
    # #1352: the knows button no longer moves inside a full-width titlebar (which put it over the
    # centred wordmark at 820-890px); the titlebar itself narrows to the space beside the sheet.
    assert ".knows-btn { left: calc(var(--sheet-w)" not in STYLES
    docked = _media("(min-width: 820px)")
    assert "body.sheet-open:not(.sheet-push) .titlebar { margin-left: var(--sheet-w); }" in docked


def test_switching_knows_and_settings_keeps_the_knows_button_and_orbit_still() -> None:
    # #1352: knows pads #app by the sheet's width, a settings sheet offsets the titlebar and (on a
    # stacked home) the orbit side by the same width. All three animate on #app's curve, so during
    # a switch one offset grows exactly as the other shrinks and nothing jumps under the sheet.
    curve = "0.24s cubic-bezier(0.2, 0.8, 0.2, 1)"
    docked = _media("(min-width: 820px)")
    assert f"#app {{ transition: padding-left {curve}; }}" in docked
    assert f".titlebar {{ transition: margin-left {curve}; }}" in docked
    stacked = _media("(min-width: 820px) and (max-width: 900px)")
    assert f".orbit-side {{ transition: padding-left {curve}; }}" in stacked
    # In the macOS shell the traffic lights sit over an open sheet, so the knows button keeps
    # the same 12px offset beside both kinds of sheet.
    assert "body.sheet-open.in-shell.os-darwin .knows-btn { left: 12px; }" in docked


def test_a_settings_sheet_leaves_every_orbit_bubble_in_view_on_a_stacked_home() -> None:
    # #1346: up to 900px the home stacks and centres the orbit, which a settings sheet would
    # half cover; the orbit side starts at the sheet's edge instead.
    stacked = _media("(min-width: 820px) and (max-width: 900px)")
    assert (
        "body.sheet-open:not(.sheet-push) .orbit-side { padding-left: var(--sheet-w); }" in stacked
    )


def test_the_feed_under_a_docked_settings_sheet_is_inert() -> None:
    # #1346: a docked sheet is not modal, so the feed it covers is inert while a settings page is
    # docked; dock() recomputes it on open (after unhiding), on close and on a breakpoint change.
    dock = MAIN.split("const dock = () => {", 1)[1].split("\n  };\n", 1)[0]
    assert (
        'feedRoot.inert = DOCKED.matches && !sheet.hidden && sheet.dataset.page !== "knows";'
        in dock
    )
    assert "orbitRoot.inert" not in MAIN
    # The gear sits in the bottom-left corner, under any open sheet.
    assert "gear.inert = !sheet.hidden;" in dock
    open_sheet = MAIN.split("function openSheet(page)", 1)[1].split("\n  }\n", 1)[0]
    assert open_sheet.index("sheet.hidden = false;") < open_sheet.index("dock();")
    close = MAIN.split("function closeSheet()", 1)[1].split("\n  }\n", 1)[0]
    # Inert lifts before focus returns to where it was, which may be in the feed.
    assert (
        close.index("sheet.hidden = true;")
        < close.index("dock();")
        < close.index("lastFocus?.focus?.();")
    )
    assert "dock();" in MAIN.split("const onDockChange = ", 1)[1].split("\n", 1)[0]


def test_an_open_menu_closes_under_any_sheet() -> None:
    # #1352: a sheet opened without a click on the menu (a hash change, the shell's tray
    # callback) closes the settings menu, so it is not left open and tabbable under the sheet.
    dock = MAIN.split("const dock = () => {", 1)[1].split("\n  };\n", 1)[0]
    assert "if (!sheet.hidden) toggleMenu(false);" in dock
