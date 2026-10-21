- 2026-10-21 — **A near-miss entry id no longer drops the user's words (#961)**: before an intake
  verb applies, an entry id that is a near miss of exactly one existing entry (a stripped `:n`
  suffix, case, or edit distance at most two) is repaired to the real id and the repair is named
  in the rationale; an ambiguous near miss is still dropped as before.
