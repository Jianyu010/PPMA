Task: fix the `invoicing` package in `project/` so it conforms to RULES.md §1–3 (and §4–5) and `project/tests/test_invoice.py` passes.

Four bugs fixed (tests untouched):
1. `money.py` — `round_cents` used Python's `round()`, which is banker's rounding (112.5 → 112). Replaced with exact `Fraction` half-away-from-zero rounding (§2/§4). Also added the missing `amount()` formatter (§5).
2. `tax.py` — `rate()` was case-sensitive and raised `KeyError`, not `ValueError`, for unknown regions. Now matches case-insensitively and raises `ValueError`.
3. `invoice.py` — `line_tax` computed tax on the gross undiscounted amount instead of the discounted net; `totals`/`line_net` also divided by 100 as float-ish `Fraction(x)/100` (now an exact single `Fraction`). Added `render_text` per §5.
4. `lines.py` — `__post_init__` rejected all non-positive quantities, but §4 requires negative quantities (credit lines) to be allowed and only zero forbidden.

Verified: `cd project && python3 -m unittest discover -s tests -t .` → 5/5 OK, plus manual checks of half-up/away-from-zero rounding (113 / -113), credit-line tax (-95), region casing (`fr`, `us`), `ValueError` on `XX`, `amount()` formatting, `render_text` output (no trailing newline), and quantity/discount/unit-price validation. Nothing left open.
