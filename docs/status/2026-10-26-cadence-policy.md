- 2026-10-26 — **The three-cadence policy is in the ADR, with a promotion matrix (#1283)**: the
  owner's D1–D11 decisions of 2026-10-26 are now recorded in ADR-0021 Amendment 16 and in
  `docs/specs/regression-scenarios.md` §13.1 adds the auditable matrix mapping each cadence's
  PASS/FAIL/BLOCKED/STALE evidence on one exact SHA to the tag or action it allows: nightly
  `X.Y.(Z+1)`, weekly `weekly-YYYY-MM-DD`, and the biweekly's checkpoint plus a release only
  through the existing release PR and `merge-gate`. Amendment 16 also states what the policy
  changes in Amendment 4:
  the release-week candidate is the Tuesday freeze rather than the newest green merge, a required
  Windows sign-off is added for the manual rows, checkpoints and freeze records never repoint,
  and a post-cutoff fix is a new SHA with a fresh proof. AGENTS.md §11 names the policy. No
  weekly or biweekly workflow, gate, checkpoint or tag exists yet; #1284 builds the state machine
  and the report-only slice still authorizes nothing. The offline negatives are the existing
  cadence, runner and vote tests; judge-vote and performance cases arrive with #1286 and #1287.
