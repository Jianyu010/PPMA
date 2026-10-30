- 2026-10-31 — **The live moved-reminder test measures "Friday" from the day the user speaks, so a
  Friday Weekly run no longer fails it (#2154)**: `test_a_moved_reminder_follows_the_commitment`
  computed the expected Friday anchored to *tomorrow* (the original reminder day), which coincides
  with the coming Friday on six weekdays but demands *next* Friday when the lane runs on a Friday —
  while the docstring's rule is "the coming Friday" and a live model asked on a Friday moves the
  reminder to today. The 2026-10-30 Weekly run (41021263989) failed `make live` on exactly that
  assertion. The anchor now sits on the day the request is made; on every other weekday the expected
  date is unchanged, and the rule-16 checks (no step pending before Friday, none of the mother's
  commitments ending before it) still hold.
