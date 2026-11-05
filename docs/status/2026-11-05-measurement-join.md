# Status 2026-11-05 — trusted per-task measurement join (#2052)

- 2026-11-05 — **Measurement join and durable benchmark history (#2052)**:
  new `scripts/ci_regression_measurement.py` joins trusted per-scenario
  reports into the per-task measurement payload `assess_complete_cadence`
  (#2054) verifies, authenticating run/attempt, candidate SHA, case/fixture,
  backend, model, environment, measurement-source and price/rubric identities
  before publishing. Per-case physical ledgers account every attempt —
  retries, failures and repairs — with exact totals; judge/CI overhead stays
  separate from product cost; cache subsets are never added to input totals;
  only complete quality-qualified cohorts yield metrics or #2053 reference
  input, and missing/truncated/mismatched evidence is BLOCKED, never zero.
  `export-archive`/`restore-archive` retain digest-sealed authenticated
  history beyond 30-day artifacts with idempotent, tamper-refusing
  cross-runner restore; `ci_regression_evidence --restored-history` consumes
  it as ARCHIVE_VERIFIED. The scenario runner measures `queue_seconds`;
  `vote.Attempt`/reports carry nullable cache and provider-latency fields;
  the producer's `--measurement-out` writes the ledger even when the green
  envelope refuses, and publish stages a validated `measurement.json`.
  Mechanism only (M4): no new scenario cases, no coverage.yaml rows (M6
  #2061 registers benchmark workloads), no gate enabled.
