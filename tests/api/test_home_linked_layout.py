"""Regression checks for the linked-app home layout (#675)."""

import re

from ppma.api.gui import ASSETS


def test_linked_home_places_feed_left_and_app_orbit_right() -> None:
    css = (ASSETS / "styles.css").read_text(encoding="utf-8")
    main = (ASSETS / "js" / "main.js").read_text(encoding="utf-8")

    # Keep the DOM's reading order and use explicit grid placement for desktop.
    assert 'h("div", { class: "home" }, orbitRoot, feedRoot)' in main
    home = re.search(r"\.home\.linked\s*\{([^}]*)\}", css)
    assert home is not None
    assert "grid-template-columns: minmax(0, 620px) minmax(340px, 1fr)" in home[1]

    feed = re.search(r"\.home\.linked \.feed\s*\{([^}]*)\}", css)
    orbit = re.search(r"\.home\.linked \.orbit-side\s*\{([^}]*)\}", css)
    assert feed is not None and "grid-column: 1" in feed[1] and "grid-row: 1" in feed[1]
    assert orbit is not None and "grid-column: 2" in orbit[1] and "grid-row: 1" in orbit[1]


def test_narrow_home_keeps_stacked_layout() -> None:
    css = (ASSETS / "styles.css").read_text(encoding="utf-8")
    assert "@media (max-width: 900px)" in css
    assert ".home.linked { display: block; padding: 0; }" in css
    assert ".orbit-side { position: static; height: auto; padding-top: 12px; }" in css
