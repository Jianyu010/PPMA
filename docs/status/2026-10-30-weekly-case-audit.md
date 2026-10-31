- 2026-10-30 — **A weekly audit now checks that each merged bug fix actually produced a regression
  case, reading the merged record instead of the merge-time declaration (#2104)**:
  `scripts/ci_case_audit.py` (the `case-audit` job of `cadence-evidence.yml`) lists every
  `type/bug` issue from `source/user` or `source/nightly` that closed in the last seven days and
  the merged PR that fixed it, parses that PR's `Use cases:` line with the gate's own
  `ci_hygiene` grammar, and compares it with the PR's scenario-tree diff. Each bug is classified
  `added`, `updated`, `waiver`, `missing` or `not-yet-merged`; docs-only fixes, dependency bumps and
  reverts are recorded exclusions. A `missing` entry older than 14 days files one `source/weekly`
  issue with `status/needs-info`, and the week's report is one idempotent comment on the pinned
  index (#1370), which the audit reopens if closed and never closes. It changes no labels, blocks
  no merge and spends no model call; an API failure reports `BLOCKED` rather than an empty week.
  The nightly lane stays unwired until the #1286 migration lands, so this PR activates no cadence
  gate and no paid run.
