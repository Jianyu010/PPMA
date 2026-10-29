- 2026-10-29 — **A manual Weekly receipt names its operator and the artifact names its channel
  (#1893)**: `scripts/weekly-manual.sh` records the signed-in `gh` account as `Operator:` and the
  local workspace as `Evidence:` in the SHA-bound receipt, so a tester's local run can be
  corroborated against the Issue comment the owner later attests. `scripts/ci_weekly_manual.py`
  writes `operator`, `manual_outcome` and `evidence_comment` into the redacted artifact and prints
  them, with a `MANUAL / OVERRULE` heading, in the run summary. Tests:
  `tests/ci/test_ci_weekly_manual.py` asserts the artifact fields, the summary channel and the
  receipt lines; the tag annotation and its `NOT AUTOMATED PASS` wording are unchanged.
