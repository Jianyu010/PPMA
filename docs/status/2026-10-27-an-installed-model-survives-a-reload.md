- 2026-10-27 — **An installed model is still offered after a reload (#773)**: A job that ends at
  `ready_unprofiled` leaves the poll on purpose — `watchedInstall` keeps only a walking or paused
  job, because a failure from last week is not today's state. But "downloaded" is not "in use", so
  that job still owes the owner one press, and until now nothing pinned the path that offers it:
  the card reaches a finished record through the chooser, which matches the record to a candidate
  by model *and* digest and falls back to `selected.job` when no job is being watched. A new test
  reopens the page with no job, one finished record and a different current model, and asserts the
  three things that would each silently remove the step: the option reads `Installed` (so the
  digest match held), the row is drawn at all, and exactly one `Use this model` button is offered
  with no second download beside it. Dropping the digest match fails it on the label; dropping the
  `selected.job` fallback fails it on the row. `tests/api/test_gui_preference.py`: 31 passed.
