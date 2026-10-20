# ADR-0042: Recheck PR applicability after repository progress

- **Status:** Proposed (2026-10-20)
- **Issue:** #924
- **Decision owner:** Maintainers

## Context

ADR-0021 deliberately allows an old, green PR to merge even if `main` advanced.
Passing unit tests and an AI review of the PR's head does not prove that its
implementation is still appropriate when newer work or the linked Issue's scope
has changed. Automatically rebasing every PR is costly and does not solve
semantic conflicts.

## Decision

- Keep the existing `check`, `hygiene`, OpenCode review, `merge-gate`,
  `ready` human route, and `pr/hold` semantics.
- If **five PRs merged into main** since PR creation or the last **maintainer**
  `pr/still-relevant` attestation, an old PR needs a new applicability review.
  The count (not a fixed age) matches actual development velocity.
- After any substantive linked Issue event (edited, reopened, closed,
  labeled, unlabeled, assigned or milestone changed), require another review.
  Comments and cross-reference events alone do not change Issue status.
- A label addition alone is insufficient: the GitHub event must show an
  `admin` or `maintain` actor adding `pr/still-relevant` **after** the changes.
  To re-attest an existing label, remove and reapply it after review. Agents
  and CI must not self-approve.
- Read current evidence both when evaluating the automatic gate and immediately
  before the merge write. Unavailable evidence or an API failure is not a pass.
  Never trust CI or review evidence from a newer/older head in its place.
- Evaluate on merged PR and linked Issue events, with the 15-minute gate sweep
  as fallback. The final merge preflight blocks any gap between event delivery
  and gate recomputation.
- When opening a new Issue, the existing private model gateway may suggest
  prior Issues from an allowlisted candidate set. Suggestions are nonbinding:
  no automatic linking, closing, assignment or status changes.

## Consequences

More old PRs may wait for a maintainer after active development. This is
intentional: removing that review would allow an old solution to revert a newer
design. Existing branch conflicts, test failures and hold labels remain
independent reasons not to merge.

The old `pr/still-relevant` attestation can expire without its label
disappearing; the gate evaluates its GitHub event timestamp rather than
assuming any present label is fresh. As with every GitHub API-dependent gate,
an outage keeps the PR blocked rather than silently bypassing the review.
