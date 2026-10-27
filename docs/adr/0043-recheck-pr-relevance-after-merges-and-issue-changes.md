# ADR-0043: Recheck PR applicability after repository progress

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
- After a material linked Issue event (reopened, closed, a non-mechanical label,
  assignee or milestone change), require another review. Because REST timelines
  do not reliably expose Issue body edits, consult GraphQL `lastEditedAt` when
  the Issue was updated after the checkpoint; comments and bot-managed
  `status/*`, `agent/*`, `source/*` labels do not themselves invalidate sibling PRs.
- Follow only explicitly declared same-repository `Depends on: #N`,
  `Blocked by: #N` and `Parent: #N` relationships in linked Issue bodies.
  Ignore casual mentions and AI suggestions. Deduplicate visited Issues,
  bound traversal to five edges and 32 Issues, and block only the affected PR
  on broken, external or unverifiable dependency evidence.
- A label addition alone is insufficient: the GitHub event must show an
  `admin` or `maintain` actor adding `pr/still-relevant` **after** the changes.
  To re-attest an existing label, remove and reapply it after review. Agents
  and CI must not self-approve. Head commits after the attestation, including
  force pushes in the PR timeline, invalidate the attestation.
- Read current evidence both when evaluating the automatic gate and immediately
  before the merge write. Unavailable evidence or an API failure is not a pass.
  Never trust CI or review evidence from a newer/older head in its place.
- Re-evaluate through the existing 15-minute sweep and main CI merge wakeup;
  do not launch a full queue run for every Issue label, comment or sibling merge.
  Repeated identical verdicts do not repost commit statuses. Share a bounded
  closed-PR history snapshot during a single sweep/planning pass, but never in
  the final merge preflight, which always reads fresh evidence.
- Provision the human-only label using the existing `label-lint.yml` workflow
  on a manifest push (or a maintainer dispatch when a token merge suppresses
  push events), avoiding a new runner allowlist entry.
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

## Amendment 1 (2026-10-22, owner, #1027): the re-check is automated

The maintainer label became a speed bump: after five merges nearly every open PR waited for a
person, though the owner wants no human step on the automatic route. Changed:

- The merge threshold is **twenty** merged PRs, not five. Linked Issue changes still count.
- The applicability review is done by **main's OpenCode review**, not by a maintainer. Every
  review now also judges relevance: given the PRs merged since the checkpoint (titles and changed
  paths, overlaps marked) and the linked Issues' current text, is the PR still needed and
  consistent with newer work? It writes a `Relevance:` line and an
  `opencode-review:relevance=current|stale|unknown` marker under the verdict.
- When the sweep finds a PR blocked only by staleness, the gate posts an
  `opencode-relevance:request` comment and re-runs the head's `pull_request_target` review run
  (at most three times per head). A review of the **current head**, produced by main's review
  workflow, that says `current` is the new checkpoint. One that says `stale` **fails**
  `merge-gate` (not pending) with its reason, and the gate comments once per head with the next
  step: the PR was deemed not related to current main and does not merge until it is updated
  and pushed (the new head's review judges again) or closed. A red check is what a monitoring
  agent acts on; a pending one triggers nothing (#1063). Three re-checks without a verdict fail
  the gate the same way. Since every review judges relevance, a `stale` verdict on the current
  head fails the PR even below the merge threshold; a maintainer label newer than the verdict
  overrides it. A label without a maintainer's `labeled` event neither attests nor blocks.
  A verdict made on incomplete evidence (a read failed) is never `current`.
- The maintainer `pr/still-relevant` label stays as an optional override with the same rules; it
  is never required. "Agents and CI must not self-approve" still holds for PR authors: the
  attestation comes from main's review workflow, proved the same way as the review verdict, never
  from the PR's own agent.

## Amendment 2 (2026-10-27, #1671): a ticked box is not a changed requirement

The decision reads GraphQL `lastEditedAt` because REST timelines carry no Issue body edits. That
made every body edit material: a lane ticking a box on a tracker Issue invalidated the relevance
judgement of **every** PR that links it, so the PRs of all other lanes went back through the
review each time.

`userContentEdits` keeps the whole body after each edit, so the gate can tell the two apart. The
body the relevance judgement saw — the newest snapshot strictly before the checkpoint, so an edit
in the checkpoint's own second counts as one to compare — is compared with the body REST returns
now, after blanking each task-list box's state (`- [ ]`, `- [x]`, `- [X]`). GraphQL's newest
snapshot must equal that body, or the history says nothing about it. Every edit after that
snapshot is judged against the body it started from, not only the two endpoints: a requirement
change that a later edit reverts still changed a requirement. Only such a history is exempt: a
requirement that changed alongside a tick, a reordered list, or any unreadable evidence keeps the
refusal. That includes an Issue whose every edit came after the checkpoint, because no
snapshot then shows the body the judgement read. The process rule that follows from it is in
AGENTS.md: tick a tracker box only after the PRs it credits have merged.
