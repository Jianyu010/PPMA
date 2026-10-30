- 2026-10-30 — **A red night now names its culprit merge (#2063)**: after `scripts/ci_nightly.py`
  files or updates the night's `source/nightly` issue, `scripts/ci_bisect.py` runs in the report
  job and comments once with the first bad commit. A failure is replayable when it can be decided
  without a model: the failing pytest nodes of a red `check` (`ut-junit-<run>-<attempt>`), the
  failing fake-backend missions case (`missions-<run>-<attempt>-fake`, replayed with
  `PPMA_MISSIONS=on`), or the failing soak check replayed from the night's synthetic cassette
  (`python -m tests.soak --inference replay`). A live failure, a soak night that published no
  synthetic cassette, a cancelled duplicate-guard night, a night with no earlier green and a case
  that does not reproduce at the red commit are `not_bisectable` with the reason, and the reason is
  commented on the issue too; the bisect never guesses. The range is the first-parent chain from
  the last green nightly to the red commit; each probe fetches the tarball through the contents API
  (no git), installs from `uv.lock` and runs only the failing case under a wall timeout with
  `PPMA_LLM_API_KEY`, `PPMA_LLM_BASE_URL` and `PPMA_LLM_MODEL` unset. At most eight probes run,
  each capped by the smaller of its own timeout and the budget left; when the budget runs out the
  comment says `budget_exhausted`. Commenting is idempotent per (run, attempt, red SHA), every
  comment is redacted, and the step is `continue-on-error`, so a bisect failure is a warning that
  never changes the night's verdict. `scripts/ci_nightly.py` records
  `<!-- nightly-red: sha=<sha> run=<id> -->` on the red night so the bisect finds the right issue.
