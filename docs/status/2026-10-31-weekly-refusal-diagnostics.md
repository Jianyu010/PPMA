- 2026-10-31 — **Weekly refusal diagnostics name probation failures and durations (#1284, #1922)**: a
  no-active-pass proof now identifies failing probation cases and marks hard-invariant failures
  even when a case passes 2/3 repeats, without changing its BLOCKED verdict;
  the Weekly summary reports bounded wall/CPU seconds for each failed scenario, not raw installer logs.
  Environmental timeout classification remains an owner decision; no checkpoint or release gate changed.
