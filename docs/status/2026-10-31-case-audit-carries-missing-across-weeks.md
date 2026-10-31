- 2026-10-31 — **The case audit's 14-day escalation now survives the weekly window (#2149 F6)**:
  a bug is audited in exactly one report — the week its fix closed — so an entry whose fix merged
  inside a seven-day window can never be 14 days old, and no `source/weekly` issue was ever filed.
  Each report now carries its still-missing set forward in a hidden
  `<!-- ppma-case-audit-open: … -->` marker, the age counts from the week a report first recorded
  the case missing, and the escalation is filed *before* the report is published so a failed write
  never drops the entry (F14); only the newest report's set is read, so an escalated or remediated
  entry is not resurrected by an older one (F9). A second run in the same week recomputes the whole
  week from that week's window start instead of republishing only the gap (F7). Only comments
  written by `github-actions[bot]` are trusted — for the window, the carried set and the week's own
  comment (F8, F11, F12) — a window that is inverted or ends in the future is ignored, and
  PR-controlled text is escaped into its table cell so a waiver reason cannot forge the marker
  (F13). A retired `case.yaml` no longer counts as coverage, nor does a fixture it declares,
  matching the gate (F10), and a missing-declaration row names the fix PR rather than the bug
  (F5).
