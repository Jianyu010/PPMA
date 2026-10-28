# Dashboard CI pytest counts (#1837)

Status: implementation proposed for PR review on 2026-10-28; live verification remains pending
until the first post-merge CI artifact is observed.

- The existing Tier-1 `make test` step now emits a pytest/JUnit XML artifact per Actions run and
  attempt, with an upload that also runs after a failed test step and *last* in the job. The report
  path is per run and attempt (`ppma-pytest-<run_id>-<attempt>.xml`) and travels as
  `PYTEST_JUNIT_XML` (added to `make test`) rather than inside `PYTEST_ADDOPTS`, so the check
  job's addopts stay the pinned tee-sys capture. The upload is not advisory: tier-1 may not carry a
  step allowed to fail silently, so an upload error is red like any other dependency failure, and
  running it after every other gate means that red never skips a check that would have run.
- A read-only collector picks the exact newest default-branch CI push, newest PR CI run and
  canonical latest Nightly; totals, failures, skips, SHA, attempt and source links appear on
  Overview, CI and Tests, with the three scopes kept distinct.
- Missing, stale/expired and malformed reports remain unknown, while zero actual executions do
  not become a 100% pass rate. Nightly E2E classes keep their own distinct evidence policy.
- This first slice covers pytest only, not all `make check` commands. No gate, permission,
  schedule or public-hosting changes.

Offline regression suite: `dashboard/tests/test_ci_pytest.py`; full dashboard tests and exact
PR-head Tier-1 checks are the verification steps before the issue can be considered done.
