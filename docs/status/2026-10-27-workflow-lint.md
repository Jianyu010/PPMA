- 2026-10-27 — **A workflow file GitHub would reject fails `make check` (#1546)**: `make lint` now
  runs `make workflow-lint` (`scripts/ci_workflow_lint.py`), which checks every
  `.github/workflows/*.yml` offline for broken YAML, invalid `${{ }}` expressions (arithmetic,
  unknown contexts or functions) and `inputs.X` undeclared on a `workflow_dispatch` or
  `workflow_call` trigger, the defects that made 519 silent zero-job Nightly runs. It also runs
  `actionlint` when that is on PATH (config `.github/actionlint.yaml` lists the self-hosted labels).
