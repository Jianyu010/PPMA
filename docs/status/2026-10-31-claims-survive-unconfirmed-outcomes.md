- 2026-10-31 — **What is now true (#2109)**: the app settles a claim's race, not the order PPMA's
  commands went out, so every claim command still in flight for the work is kept on the holder
  record (`Hold.claims`) and a report caused by any of them reads as PPMA's — the claim the app
  names is the one in force, and a later command no longer erases an earlier one's win or lets the
  app's report of it read as the user's hold. And a claim whose outcome came back `failed` (the
  handler could not run or could not say what it wrote) is no longer recorded as lost: it keeps
  the attempt as possibly in force, blocks nothing, and rule 15 claims again once
  `CLAIM_RETRY` (15 minutes) has passed, holding the work and refusing a repeat claim proposal
  meanwhile so a failing app is neither hammered nor believed, with the app's next `app.holder`
  settling it; `rejected`, `expired` and
  `dismissed` still lose. `executed` or `modified` still wins. ADR-0039 Amendment 2,
  `core/surface/holding.py`, `core/ingestor/holding.py`, `core/commander/holding.py`.
