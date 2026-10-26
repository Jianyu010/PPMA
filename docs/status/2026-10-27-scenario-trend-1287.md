- 2026-10-27 — **What is now true (#1287)**: `scripts/ci_regression_metrics.py compare
  --scenario` reports every case of one scenario from one candidate run together, while each case
  is still judged only against its own five earlier runs, so a release review reads a scenario
  trend instead of one case at a time. The report names the candidate SHA, each fixture hash and
  cost-model revision, and derives the scenario state as `CRITICAL` > `WARN` > `NOISY`, else `OK`,
  with `INCOMPLETE`/`NO_BASELINE` when cases lack their history; the Markdown trend lists only
  flagged deltas plus a `Not judged:` line, and repeats that the policy is advisory until #1283
  decides otherwise. `--case` and `--scenario` are mutually exclusive, a run without the named
  scenario is an evidence error rather than an empty pass, and `reset` still acts on one case with
  an audited actor and reason.
