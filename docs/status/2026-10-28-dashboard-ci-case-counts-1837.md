# Dashboard CI pytest counts (#1837)

Status: implementation proposed for PR review on 2026-10-28; live verification remains pending
until the first post-merge CI artifact is observed.

- The existing Tier-1 `make test` step writes a run/attempt-scoped JUnit XML file
  using `PYTEST_JUNIT_XML`, keeping the pinned `PYTEST_ADDOPTS` untouched. A local
  aggregation step exposes validated counts through a job output, and a separate,
  **non-required** `pytest-report` job uploads a bounded `dashboard-summary.json`
  artifact. Upload failures cannot fail the required `check` or skip other checks;
  missing or malformed XML emits no counts.
- A read-only collector picks the exact newest default-branch CI push, newest PR CI run and
  canonical latest Nightly; totals, failures, skips, SHA, attempt and source links appear on
  Overview, CI and Tests, with the three scopes kept distinct.
- Missing, stale/expired and malformed reports remain unknown; step/report contradictions\n  show inconsistent, PR evidence is labelled self-reported, and zero actual executions do
  not become a 100% pass rate. Nightly E2E classes keep their own distinct evidence policy.
- This first slice covers pytest only, not all `make check` commands. No gate, permission,
  schedule or public-hosting changes.

Offline regression suites: `dashboard/tests/test_ci_pytest.py` and `tests/ci/test_ci_junit_summary.py`; full dashboard tests and exact
PR-head Tier-1 checks are the verification steps before the issue can be considered done.
