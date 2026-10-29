- 2026-10-29 — **Money admission is now measured at the engine edge, not only in the store
  (#157 B4)**: `tests/bootstrap/test_money_admission_integration.py` joins `MoneyAgent`,
  `LedgerMonetary` and a real `SqliteMonetaryBudget` and covers the cases only that join shows.
  Two concurrent paid asks against a dispatch ceiling one attempt wide admit exactly one, and the
  refused ask carries `calls = 0` (nothing was sent). A transient failure keeps its attempt's
  reservation and the retry reserves a second one, so an unmeasured failed attempt is never
  refunded into headroom. A hot-swapped engine pays into the ledger it did not open: the swap
  neither raises nor resets a ceiling, and earlier spend still bounds it. A settlement that
  happens after UTC midnight stays on the admission day, while the new day starts with its own
  ceiling. A reported cost above the attempt's reservation is recorded as spent, not absorbed:
  the overage is not returned as headroom and the next attempt is refused before egress. All five
  use fake engines — no model call, no network (AGENTS.md §4 inv. 12). This is offline evidence
  only: no provider-enforced cap, no real pre-egress monetary measurement, and the F8/F9
  follow-ups (the Core's own S2 asks carry no terms; a mid-day ceiling change refuses paid calls
  until UTC midnight) remain open.
