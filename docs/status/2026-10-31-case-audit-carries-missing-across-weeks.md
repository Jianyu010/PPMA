- 2026-10-31 — **The case audit's 14-day escalation now survives the weekly window (#2149 F6)**:
  a bug is audited in exactly one report — the week its fix closed — so an entry whose fix merged
  inside a seven-day window can never be 14 days old, and no `source/weekly` issue was ever filed.
  Each report now carries its still-missing set forward in a hidden
  `<!-- ppma-case-audit-open: … -->` marker, the age counts from the week a report first recorded
  the case missing, and an escalated bug leaves the set (the filed issue tracks it from there). A
  second run in the same week recomputes the whole week from that week's window start instead of
  republishing only the gap (F7); only comments the audit's own token wrote are read, and a window
  ending in the future is ignored, so a copied or hand-edited report cannot skip a week (F8); and
  a missing-declaration row names the fix PR rather than the bug (F5).
