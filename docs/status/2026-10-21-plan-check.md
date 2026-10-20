- 2026-10-21 — **A plan follows what it is about (#909)**: before each decide the Core checks
  the woken entries against the plans about them (and user commitments with nothing keeping
  them) and shows the gaps as `WOKE_BY.must_answer`; an unanswered gap gets one `plan_check`
  wake and then an unmet record, keyed on the entry's `last_changed` and the plan's version. A
  decision that amends a plan past its entry's `until` wakes the same way.
