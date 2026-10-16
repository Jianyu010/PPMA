# Module UT and Issue lifecycle dashboard

PR #230 adds a reproducible dashboard to the repository, rather than maintaining numbers in a
presentation. Reproduce the deterministic part with `make module-ut`; open
`.data/ci/dashboard.html` or read `.data/ci/dashboard.md`. `make quality-dashboard` additionally
fetches GitHub Issues using `gh`'s authenticated read access. No Issue/comment/label is changed.

## CI architecture and authority

```mermaid
flowchart TD
    PR[Candidate PR HEAD] --> Offline[check: static, security, contracts, integration, performance]
    PR --> UT[module-ut: isolated catalogue, complete source denominators, module ratchets]
    Policy[Trusted default-branch integrity policy] --> Wiring[Validate workflow, recipes, refs and permissions]
    Offline --> Evidence[Artifacts bound to tested source]
    UT --> Evidence
    Wiring --> Human[Maintainer ready on current HEAD]
    Evidence --> Human
    Human --> Scenario[Pinned Suite S1/S2: ledger, trace, golden and invariants]
    Scenario --> Merge[Same-HEAD merge-gate plus deployed Ruleset]
    Main[Reviewed default branch] --> Observation[Read-only Issue cohorts and dashboard]
    Main --> Live[Protected live model and external-service acceptance]
    Observation --> Dashboard[HTML, Markdown and JSON evidence]
    UT --> Dashboard
```

The dashboard observes evidence; it never sets `ready`, approves or merges a PR. Issue API
availability and issue age are not merge predicates. Real models remain outside `make check`.
`quality-metrics.yml` runs only on the default branch, manually or daily, with read-only contents
and issues permission. Its artifact is the dashboard plus sanitized metric/test files, not raw
Issue bodies. It is a workflow implementation, not proof that hosted execution or Rulesets work.

## UT measurement and per-module ratchets

`ci/quality-modules.toml` owns every Python source in `src`, `contracts/src`, `conformance/src`
and `scripts`, exactly once. It explicitly lists isolated UT files. The runner executes their
union in a fresh coverage invocation. Module coverage uses **all executable lines/branches in
that module**, including unimported files. Core and its Memory kernel are disjoint. API route
round-trips, real SQLite tests, complete runtime/Core orchestration, scenario takes and live tests
remain in other test layers. Their execution cannot inflate this UT report. Test-catalogue changes
require human review: a filename alone cannot prove isolation. The catalogue is intentionally
conservative and is not a claim that excluded tests are unimportant or defective.
The #266 diagnostics sync separates its existing pure bounds/truncation test into
`tests/core/test_dispatch_diagnostics_unit.py`; worker/Core/store projection tests stay
in `tests/core/test_dispatch_diagnostics.py` and remain outside the isolated catalogue.

Each module has a measured line and branch floor, rounded down to 0.1 percentage points. The
runner blocks any module below its own floor, even if aggregate coverage improves. Current floors
reflect the selected UT catalogue and substantial coverage debt; they are **not** a claim that
every module already meets the 90% line / 85% branch target. Raise floors when coverage improves,
and review source/counter changes before lowering one. A newly introduced source without an owner,
missing source coverage, invalid counts, pytest failure or changed source during a run fails.
`common` currently contains no executable statements, so its values are N/A. The conformance
distribution includes HTTP acceptance-suite code; its isolated helper tests do not execute those
scenarios, so its UT denominator deliberately exposes that gap.

No-source and no-branch denominators are N/A, not 100%. Missing evidence is an error, not N/A.
`module-ut.json` includes source SHA, dirty flag, source digest, counters, explicit test files,
floors and target gaps. The renderer refuses UT receipts from a different source tree. Reports
erase stale successful output before a run. Generated data remains ignored under `.data/ci`.
The pre-existing `coverage` target still measures the **whole offline unit+integration** suite
with its aggregate 90/85 budget. The two reports answer different questions.

## Issue lifecycle definitions

The collector reads **every page** of the repository's Issues API and excludes pull requests.
Attribution uses explicit `module:<id>` labels or reviewed legacy entries in
`ci/issue-module-map.toml`. It does not guess owners from titles. Unassigned issues are counted
visibly; modules with no attributed samples show N/A duration. Multi-module Issues can appear in
multiple rows, so per-module counts must not be added to obtain a unique repository count.

For the rolling 30-day **closed cohort**, include Issues whose latest `closed_at` falls inside
the window, which remain closed with `state_reason=completed`. Cycle time is calendar hours
from `created_at` to that latest closure, including waiting and reopen periods. `not_planned`
and unknown reasons are reported as excluded closures. Current open/reopened Issues contribute
only open count and age (`snapshot time - created_at`). P50/P90 use nearest rank; an empty cohort
has no percentile. Do not interpret a tiny sample or fast administrative closure as a delivery SLO.
Issue closure is a GitHub lifecycle fact, not proof that linked code passed acceptance.

`make issue-metrics` records the snapshot time, cohort window, unique count, per-module sample
counts and P50/P90. It removes stale output before collection. Failure stays red in the
observational workflow, while the offline PR dashboard explicitly shows Issue data unavailable.
No severity SLA or time-based PR blocking is silently introduced.

## Operating steps

1. `make check`: reproducible offline gates including UT ratchets and offline dashboard.
2. `make quality-dashboard`: local read-only Issue collection and a complete dashboard.
3. On the reviewed default branch, run **Module quality dashboard** to obtain the hosted artifact.
4. Review UT target gaps and oldest unassigned/open Issues; add targeted tests and ownership.
5. Raise module floors after verified improvement. Changes never auto-refresh a failed baseline.

GitHub Actions billing remains a separate administrator issue. No successful hosted report or
deployed dashboard hosting is claimed by adding this workflow. The HTML is standalone and can be
opened locally or downloaded from Actions artifacts without a server.
