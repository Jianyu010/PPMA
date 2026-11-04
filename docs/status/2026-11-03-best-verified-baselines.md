- 2026-11-03 — **Best-verified historical baselines prevent cumulative drift (#2053)**:
  `scripts/ci_regression_metrics.py` now enforces non-drifting best-verified historical acceptance
  baselines: latest-five medians stay diagnostic trends, reference bootstraps from 5+1 green cohorts
  with conservative pair reduction (`max` for lower-is-better, `min` for accuracy), improvements
  require independent confirmation, and accepted fluctuations never relax the bar. Strata bridges
  carry inherited performance envelopes across model/environment changes, regressing bridges or
  resets require explicit owner approval with quantified bounds, and zero/signed RSS metrics enforce
  calibrated limits; performance remains report-only pending physical evidence (#2052, #2061).
