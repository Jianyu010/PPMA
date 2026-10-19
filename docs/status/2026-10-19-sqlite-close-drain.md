- 2026-10-19 — **SQLite shutdown drains completed work (#825)**: closing a store explicitly
  removes the futures it has awaited, so a delayed completion callback cannot leave shutdown
  spinning on already-finished work. Cancellation shielding and connection ownership are unchanged.
