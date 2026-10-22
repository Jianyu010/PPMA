"""Hints keep space from the buttons and boxes around them (#1235).

Reads ``styles.css``: a hint never pulls up into the control above it, a hint right after a
button or a row of buttons starts below it with a gap, and its lines are not set tight.
"""

import re

from ppma.api.gui import ASSETS

STYLES = (ASSETS / "styles.css").read_text(encoding="utf-8")


def _rule(selector: str) -> str:
    """The declarations of the first rule whose selector list is exactly ``selector``."""
    match = re.search(rf"(?m)^{re.escape(selector)}\s*\{{([^}}]*)\}}", STYLES)
    assert match, f"no rule for {selector}"
    return match.group(1)


def _px(value: str) -> list[int]:
    return [int(n) for n in re.findall(r"-?\d+", value)]


def test_a_hint_does_not_pull_up_into_the_box_above() -> None:
    margin = re.search(r"margin:\s*([^;]+);", _rule(".hint"))
    assert margin
    top, _, bottom = _px(margin.group(1))[:3]
    assert top >= 0
    assert bottom >= 12


def test_a_hint_after_buttons_starts_below_them_with_a_gap() -> None:
    body = _rule(".btn + .hint,\n.row + .hint")
    gap = re.search(r"margin-top:\s*(\d+)px", body)
    assert gap
    assert int(gap.group(1)) >= 8


def test_hint_lines_are_not_set_tight() -> None:
    height = re.search(r"line-height:\s*([\d.]+)", _rule(".hint"))
    assert height
    assert float(height.group(1)) >= 1.4
