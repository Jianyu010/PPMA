- 2026-11-02 — **Failure notice on failed outcome wakes (#1101)**: When the Commander's decide ask
  fails on an outcome wake (such as timeout or output budget exhausted), Core still assembles and
  delivers the guaranteed Rule 18 failure notice for any failed user-chosen command rather than
  losing it when the wake is consumed.
