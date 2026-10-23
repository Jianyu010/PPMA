"""Hints keep space from the buttons and boxes around them (#1235, #1242).

Reads ``styles.css``: a hint never pulls up into the control above it, a hint right after a
button or a row of buttons starts below it with a gap, and its lines are set no tighter than
the body text's.
"""

import re

from ppma.api.gui import ASSETS

STYLES = (ASSETS / "styles.css").read_text(encoding="utf-8")


def _rules() -> list[tuple[set[str], str]]:
    """Every top-level rule as (its selectors, whitespace-normalised, and its declarations)."""
    rules = []
    for match in re.finditer(r"(?m)^([^@{}\s/][^{}]*)\{([^{}]*)\}", STYLES):
        selectors = {" ".join(s.split()) for s in match.group(1).split(",")}
        rules.append((selectors, match.group(2)))
    return rules


def _declaration(selector: str, prop: str) -> str:
    """The last value ``selector``'s own rules give ``prop``, as the cascade would."""
    values = [
        found.group(1).strip()
        for selectors, body in _rules()
        if selector in selectors
        for found in re.finditer(rf"(?:^|;|\s){re.escape(prop)}:\s*([^;]+)", body)
    ]
    assert values, f"no {prop} for {selector}"
    return values[-1]


def _px(value: str) -> list[int]:
    return [int(n) for n in re.findall(r"-?\d+", value)]


def test_a_hint_does_not_pull_up_into_the_box_above() -> None:
    top, _, bottom = _px(_declaration(".hint", "margin"))[:3]
    assert top >= 0
    assert bottom >= 12


def test_a_hint_after_buttons_starts_below_them_with_a_gap() -> None:
    for selector in (".btn + .hint", ".row + .hint"):
        assert _px(_declaration(selector, "margin-top"))[0] >= 8


def test_hint_lines_are_not_set_tighter_than_the_body() -> None:
    body = re.search(r"/([\d.]+)", _declaration("body", "font"))
    assert body
    assert float(_declaration(".hint", "line-height")) >= float(body.group(1))
