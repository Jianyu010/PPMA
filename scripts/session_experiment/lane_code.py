"""Lane 1, GitHub-issue style code fixing: a small invoicing package and a slug library."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from scripts.session_experiment.common import Domain, Files, Task

RULES = """# Invoicing rules

All amounts are integer cents. Use exact arithmetic (fractions), never floats.

1. **Lines.** A line has `sku`, `quantity` (int), `unit_price` (int cents, >= 0) and `discount`
   (int percent, 0-100). Quantity must be positive, except for credit lines (§4).
2. **Net.** line net = quantity * unit_price * (100 - discount) / 100, rounded to whole cents,
   half up (0.5 goes to 1).
3. **Tax.** The rate depends on the invoice region, matched case-insensitively:
   DE 19%, FR 20%, NL 21%, UK 20%, US 0%. An unknown region raises `ValueError`.
   line tax = line net (after discount, already rounded) * rate, rounded per line the same way.
   Invoice net, tax and gross (net + tax) are sums over lines.
4. **Credit lines.** A negative quantity is a credit line; zero is never allowed. Rounding is
   half away from zero for every amount, so -112.5 cents becomes -113 and 112.5 becomes 113.
5. **Text rendering.** `render_text(invoice)` returns lines joined with "\\n" and no trailing
   newline:
   - `INVOICE <REGION>` with the region upper-cased;
   - one row per line: `f"{sku:<10}{quantity:>5}{amount(net):>12}"`;
   - then `f"{'NET':<15}{amount(net):>12}"`, the same for `TAX` and `GROSS`.
   `amount(c)` formats cents as `[-]units.cc`, e.g. 0 -> `0.00`, 5 -> `0.05`, -113 -> `-1.13`.
"""

MONEY = '''"""Money helpers."""

from fractions import Fraction


def round_cents(value: Fraction) -> int:
    """Round a fractional cent amount to whole cents."""
    return round(value)
'''

TAX = '''"""Tax rates."""

from fractions import Fraction

RATES = {"DE": Fraction(19, 100), "FR": Fraction(20, 100), "NL": Fraction(21, 100),
         "UK": Fraction(20, 100), "US": Fraction(0)}


def rate(region: str) -> Fraction:
    """Return the tax rate for a region."""
    return RATES[region]
'''

LINES = '''"""Invoice lines."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Line:
    sku: str
    quantity: int
    unit_price: int
    discount: int = 0

    def __post_init__(self) -> None:
        if self.quantity <= 0:
            raise ValueError("quantity must be positive")
        if not 0 <= self.discount <= 100:
            raise ValueError("discount out of range")
        if self.unit_price < 0:
            raise ValueError("unit price must not be negative")
'''

INVOICE = '''"""Invoices and totals."""

from dataclasses import dataclass, field
from fractions import Fraction

from invoicing.lines import Line
from invoicing.money import round_cents
from invoicing.tax import rate


@dataclass
class Invoice:
    region: str
    lines: list[Line] = field(default_factory=list)


def line_net(line: Line) -> int:
    return round_cents(Fraction(line.quantity * line.unit_price) * (100 - line.discount) / 100)


def line_tax(line: Line, region: str) -> int:
    return round_cents(Fraction(line.quantity * line.unit_price) * rate(region))


def totals(invoice: Invoice) -> dict[str, int]:
    net = sum(line_net(line) for line in invoice.lines)
    tax = sum(line_tax(line, invoice.region) for line in invoice.lines)
    return {"net": net, "tax": tax, "gross": net + tax}
'''

VISIBLE_TESTS = """import unittest

from invoicing.invoice import Invoice, line_net, line_tax, totals
from invoicing.lines import Line


class InvoiceTest(unittest.TestCase):
    def test_net_rounds_half_up(self):
        self.assertEqual(line_net(Line("a", 1, 125, 10)), 113)

    def test_tax_after_discount(self):
        self.assertEqual(line_tax(Line("a", 2, 1000, 50), "DE"), 190)

    def test_region_case_insensitive(self):
        self.assertEqual(line_tax(Line("a", 1, 1000), "fr"), 200)

    def test_unknown_region(self):
        with self.assertRaises(ValueError):
            line_tax(Line("a", 1, 1000), "XX")

    def test_totals(self):
        inv = Invoice("NL", [Line("a", 3, 333, 0), Line("b", 1, 250, 20)])
        self.assertEqual(totals(inv), {"net": 1199, "tax": 252, "gross": 1451})


if __name__ == "__main__":
    unittest.main()
"""

SEED_HIDDEN = """
from fractions import Fraction
from invoicing.invoice import Invoice, line_net, line_tax, totals
from invoicing.lines import Line
from invoicing.money import round_cents
assert round_cents(Fraction(5, 2)) == 3 and round_cents(Fraction(7, 2)) == 4
assert line_net(Line("a", 1, 25, 10)) == 23
assert line_tax(Line("a", 1, 250, 0), "Uk") == 50
assert line_tax(Line("a", 1, 5, 50), "DE") == 1
try:
    line_tax(Line("a", 1, 1), "EU")
except ValueError:
    pass
else:
    raise AssertionError("unknown region must raise ValueError")
inv = Invoice("de", [Line("a", 2, 1999, 15), Line("b", 1, 1, 50)])
assert totals(inv) == {"net": 3399, "tax": 646, "gross": 4045}, totals(inv)
"""

CREDIT_HIDDEN = """
from invoicing.invoice import Invoice, line_net, line_tax, totals
from invoicing.lines import Line
assert line_net(Line("a", -1, 125, 10)) == -113
assert line_tax(Line("a", -1, 125, 10), "DE") == -21
try:
    Line("a", 0, 100)
except ValueError:
    pass
else:
    raise AssertionError("zero quantity must raise")
inv = Invoice("FR", [Line("a", 2, 1000), Line("r", -1, 1000, 25)])
assert totals(inv) == {"net": 1250, "tax": 250, "gross": 1500}, totals(inv)
assert line_net(Line("a", 1, 125, 10)) == 113
"""

RENDER_HIDDEN = """
from invoicing.invoice import Invoice, render_text
from invoicing.lines import Line
inv = Invoice("nl", [Line("widget", 3, 333), Line("gizmo", 1, 250, 20)])
want = "\\n".join([
    "INVOICE NL",
    f"{'widget':<10}{3:>5}{'9.99':>12}",
    f"{'gizmo':<10}{1:>5}{'2.00':>12}",
    f"{'NET':<15}{'11.99':>12}",
    f"{'TAX':<15}{'2.52':>12}",
    f"{'GROSS':<15}{'14.51':>12}",
])
got = render_text(inv)
assert got == want, repr(got)
small = render_text(Invoice("US", [Line("x", 1, 5)]))
assert small.splitlines()[1] == f"{'x':<10}{1:>5}{'0.05':>12}", repr(small)
"""

SLUG_README = """# slugkit

`slugify(text, max_len=None)` turns a title into a URL slug:

1. Unicode is normalised with NFKD and combining marks are dropped ("Crème" -> "Creme").
2. The result is lower-cased.
3. Every run of characters that are not ASCII letters or digits becomes a single "-".
4. Leading and trailing "-" are removed.
5. If `max_len` is given and the slug is longer, it is cut to at most `max_len` characters at a
   "-" boundary (whole words only) with no trailing "-". If even the first word is longer than
   `max_len`, the first word is cut to `max_len` characters.
6. An empty result is returned as "n-a".
"""

SLUG_SRC = '''"""Slugs."""

import re


def slugify(text, max_len=None):
    slug = text.lower()
    slug = re.sub(r"[^a-z0-9]", "-", slug)
    slug = slug.strip("-")
    if max_len is not None:
        slug = slug[:max_len]
    return slug
'''

SLUG_TESTS = """import unittest

from slugkit import slugify


class SlugTest(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(slugify("Hello, World!"), "hello-world")

    def test_accents(self):
        self.assertEqual(slugify("Crème Brûlée"), "creme-brulee")

    def test_max_len_whole_words(self):
        self.assertEqual(slugify("one two three", max_len=9), "one-two")


if __name__ == "__main__":
    unittest.main()
"""

SLUG_HIDDEN = """
from slugkit import slugify
assert slugify("  --Hello__World--  ") == "hello-world"
assert slugify("Ünïcödé  Ça va") == "unicode-ca-va", slugify("Ünïcödé  Ça va")
assert slugify("!!!") == "n-a"
assert slugify("") == "n-a"
assert slugify("alpha beta gamma", max_len=10) == "alpha-beta"
assert slugify("alpha beta gamma", max_len=11) == "alpha-beta"
assert slugify("supercalifragilistic word", max_len=5) == "super"
assert slugify("a b", max_len=100) == "a-b"
"""


def run_check(cwd: Path, source: str) -> tuple[bool, str]:
    """Run hidden assertions with `cwd` on sys.path; the model never sees them."""
    if not cwd.is_dir():
        return False, f"missing {cwd.name}"
    try:
        done = subprocess.run(
            [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, '.')\n{source}"],
            cwd=cwd,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except subprocess.TimeoutExpired:
        return False, "check timed out"
    if done.returncode == 0:
        return True, "ok"
    return False, (done.stderr.strip().splitlines() or ["failed"])[-1][:200]


def run_unittests(cwd: Path, path: str) -> tuple[bool, str]:
    """Run a visible unittest file the model was told not to edit."""
    src = f"import runpy, sys; sys.argv=['t']; runpy.run_path('{path}', run_name='__main__')"
    return run_check(cwd, src)


def _unchanged(root: Path, rel: str, original: str) -> bool:
    path = root / rel
    return path.is_file() and path.read_text(encoding="utf-8") == original


def _seed(root: Path, before: Path) -> tuple[bool, str]:
    if not _unchanged(root, "project/tests/test_invoice.py", VISIBLE_TESTS):
        return False, "visible tests were edited"
    ok, why = run_unittests(root / "project", "tests/test_invoice.py")
    if not ok:
        return False, f"visible tests: {why}"
    return run_check(root / "project", SEED_HIDDEN)


def _regress(root: Path) -> tuple[bool, str]:
    ok, why = run_unittests(root / "project", "tests/test_invoice.py")
    if not ok:
        return False, f"tests: {why}"
    return run_check(root / "project", SEED_HIDDEN)


def _credit(root: Path, before: Path) -> tuple[bool, str]:
    ok, why = _regress(root)
    if not ok:
        return False, f"regressed: {why}"
    return run_check(root / "project", CREDIT_HIDDEN)


def _render(root: Path, before: Path) -> tuple[bool, str]:
    ok, why = _regress(root)
    if not ok:
        return False, f"regressed: {why}"
    return run_check(root / "project", RENDER_HIDDEN)


def project() -> tuple[Files, Task, Task, Task]:
    """The invoicing project with its seed, same-task and same-project tasks."""
    files = {
        "project/RULES.md": RULES,
        "project/invoicing/__init__.py": "",
        "project/invoicing/money.py": MONEY,
        "project/invoicing/tax.py": TAX,
        "project/invoicing/lines.py": LINES,
        "project/invoicing/invoice.py": INVOICE,
        "project/tests/__init__.py": "",
        "project/tests/test_invoice.py": VISIBLE_TESTS,
    }
    seed = Task(
        "code.seed",
        "Issue #41 in the invoicing package under project/: the tests in "
        "project/tests/test_invoice.py fail. Fix the package so it follows project/RULES.md §1-3 "
        "and the tests pass (run them from project/ with `python3 -m unittest discover -s tests "
        "-t .`). Do not edit the tests. There may be more than one bug.",
        _seed,
    )
    same_task = Task(
        "code.credit",
        "Issue #42 in the invoicing package under project/: implement credit lines exactly as "
        "project/RULES.md §4 says (negative quantities, zero never allowed, half away from zero "
        "rounding for all amounts). Keep §1-3 behaviour and the existing tests passing; add a "
        "test for credit lines to project/tests/test_invoice.py.",
        _credit,
    )
    same_project = Task(
        "code.render",
        "Issue #43 in the invoicing package under project/: add `render_text(invoice)` to "
        "project/invoicing/invoice.py, exactly as project/RULES.md §5 specifies. Keep the "
        "existing tests passing.",
        _render,
    )
    return files, seed, same_task, same_project


def sibling(base: str) -> Domain:
    """The slug library, a different code project in the same domain."""
    files = {
        f"{base}/slugkit/README.md": SLUG_README,
        f"{base}/slugkit/slugkit.py": SLUG_SRC,
        f"{base}/slugkit/test_slugkit.py": SLUG_TESTS,
    }

    def verify(root: Path, before: Path) -> tuple[bool, str]:
        if not _unchanged(root, f"{base}/slugkit/test_slugkit.py", SLUG_TESTS):
            return False, "visible tests were edited"
        ok, why = run_unittests(root / base / "slugkit", "test_slugkit.py")
        if not ok:
            return False, f"visible tests: {why}"
        return run_check(root / base / "slugkit", SLUG_HIDDEN)

    task = Task(
        "code.slug",
        f"Issue #7 in the slug library under {base}/slugkit/: `slugify` does not follow "
        f"{base}/slugkit/README.md and test_slugkit.py fails. Fix slugkit.py so it follows the "
        "README exactly. Do not edit the tests.",
        verify,
    )
    return Domain(files, task)
