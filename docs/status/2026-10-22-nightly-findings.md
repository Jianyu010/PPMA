- 2026-10-22 — **The nightly files its own findings, and they never gate (#594)**: after the
  report, an opt-in step (`FINDINGS_NIGHTLY=true`, off by default) makes one model call over the
  night's published soak report, `soak.log` and `live.log` (with the live tests' `explain` texts)
  and files what looks wrong although every check passed. Each finding is a `source/nightly` issue
  with a severity, its evidence and a fingerprint: at most 5 new issues a night, and a fingerprint
  seen again comments on its open issue instead. `critical`/`high` need a concrete symptom or are
  lowered to `medium`; a finding a test could catch says which assertion to add. A finding never
  changes whether the night is green or the commit a release candidate: only a job failure does
  (ADR-0021 Amendment 4), and the whole step fails soft as a warning. That warning is public, so
  a model answer or gateway error inside it is flattened to one line and rendered as literal
  prose (no link, image, HTML or ping), and a failure to extract JSON never echoes the answer.
  The findings script is fetched into its own step whose failure removes the file, and the
  findings step only runs a script that is present and non-empty: a truncated body never reaches
  `python3`.
