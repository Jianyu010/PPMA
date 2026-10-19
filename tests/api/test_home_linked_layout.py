"""Regression checks for the linked-app home layout (#675)."""

import re

from ppma.api.gui import ASSETS


def test_linked_home_places_feed_left_and_app_orbit_right() -> None:
    css = (ASSETS / "styles.css").read_text(encoding="utf-8")
    main = (ASSETS / "js" / "main.js").read_text(encoding="utf-8")

    # DOM reading and keyboard focus order must match the visual left-to-right order.
    assert 'h("div", { class: "home" }, feedRoot, orbitRoot)' in main
    home = re.search(r"\.home\.linked\s*\{([^}]*)\}", css)
    assert home is not None
    assert "grid-template-columns: minmax(0, 620px) minmax(340px, 1fr)" in home[1]

    # CSS auto-placement follows DOM order, avoiding focus-order mismatches.
    assert ".home.linked .feed { grid-column:" not in css
    assert ".home.linked .orbit-side { grid-column:" not in css


def test_narrow_home_keeps_stacked_layout() -> None:
    css = (ASSETS / "styles.css").read_text(encoding="utf-8")
    assert "@media (max-width: 900px)" in css
    assert ".home.linked { display: block; padding: 0; }" in css
    assert ".orbit-side { position: static; height: auto; padding-top: 12px; }" in css
