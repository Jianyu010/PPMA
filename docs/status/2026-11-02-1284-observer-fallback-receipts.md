- 2026-11-02 — **Weekly and candidate observer receipts preserve audited fields (#1284)**:
  trusted fallback validators now accept the writers' bounded platform rows and ref-POST audit
  counters without replacing valid PASS or post-write BLOCKED receipts; malformed receipts still
  fail closed. Offline tests execute both embedded workflow validators; release gates stay unchanged.
