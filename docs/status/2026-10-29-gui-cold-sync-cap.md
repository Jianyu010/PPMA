- 2026-10-29 — **A cold GUI install gets 30 minutes, not 15 (#1921)**: the lane's uv cache is per
  runner, so the first run of `gui-report.yml` on each of the six CN runners downloads the whole
  locked workspace — dispatch `40806366483` on the cold `actions-runner-02` was still fetching
  wheels (pygments, then ast-serialize) when the install step's 15-minute cap fired, and the lane
  ended on the `not-run.json` receipt it now writes for a blocked install. The install step's cap
  is 30 minutes and the job's outer cap 130, recomputed from the step sum (99) plus its 31-minute
  headroom for receipts and the upload. The blocked path itself behaved as designed in that run:
  `execute`, `validate`, `canonical` and `verify` were skipped and the artifact still carried
  `not-run.json` naming `install=failure`.
