# ADR-0051: Reviewed mission repairs advance the same PR with current-head evidence

- Status: Proposed
- Date: 2026-10-29
- Issue: #2003
- Extends: ADR-0049; retains ADR-0029's credential-free mission boundary

## Decision

Keep the existing Commander → inbox publication proposal → explicit owner confirmation →
OutboundDelivery path. Missions neither publish nor receive publication credentials. Publication
records retain the originating command and decision for Feed confirmations; direct owner API calls
are marked separately. Old records have unknown origin, never retrospectively autonomous origin.
GitHub repository-case aliases adopt an existing receipt, including historical mixed-case owner
API targets. This preserves discovery/retry idempotence without changing case-sensitive base refs.
An unqualified inbox target inherits a unique base-qualified receipt; explicit different bases and
ambiguous matches are refused. Discovery reuses one delivery-history snapshot across previews.

A later completed dispatch may name `update_of`, the id of a successful delivery in the same space
and repository. The old receipt fixes the PR URL, branch and expected head; no arbitrary branch or
URL can be selected by the model. The repair's recorded base must equal that head. The immutable
preview includes the patch digest, prior receipt, URL and expected head. Reconfirmation is required
for each later patch. Records remain immutable per dispatch, including retries after a lost result.

For code-enabled work bound to `code://github/<owner>/<repo>/pulls/<number>`, an approved repository
may be prepared at the current same-repository PPMA PR head. The Runtime's preparation callback reads
that head and fetches its exact SHA before the agent runs. The checkout has no remote or credentials;
it is shallow so the existing collector records that SHA as the patch base. A resumed workspace is
preserved. The URL, repository, branch and SHA must match a successful delivery recorded in the same
space, including on resume; a branch prefix alone grants no trust. Preparation refuses inaccessible,
closed or foreign PRs and unsafe paths before execution.

The GitHub target verifies the open PR, same-repository head, PPMA branch and current remote SHA,
then makes a normal fast-forward push. It never force-pushes, changes a foreign branch or opens a
replacement PR for a repair. A lost receipt may adopt its own deterministic already-pushed commit.
Concurrent changes to the branch refuse publication and require a new repair against the new head.

Publication continues to create a draft. A separate `code.ready_for_review` command always needs
owner confirmation and binds to `expected_head`; it reads back GitHub's state and does not merge.
GitHub's promotion mutation has no atomic expected-SHA parameter: a concurrent head change may
promote the PR, but is reported as an error on readback, never as verified success on the old head.

`code.pr_status` accepts caller-specified `required_checks` and reports their raw check-run and
commit-status evidence on the observed head. Reruns supersede older checks only within the same
identified suite, app and name; commit-status context values also supersede older values. Distinct
suites or missing identities retain every observation. Empty policy, incomplete pagination,
skipped/unknown conclusions, missing checks, a draft
or a head change never establish `gate.passed`. This is evidence for the named checks, not an
inferred branch-protection policy or permission to merge.
Check evidence is read once. Two PR snapshots bracket evidence and review reads to detect head changes.

## Verification boundary

Fake-model assembled tests prove command → Feed confirmation → recorded publication causation.
A local bare Git remote proves checkout and fast-forward repair mechanics. Neither proves that a
real Commander/model autonomously selects all these actions. Real user request → issue/claim →
mission → publication → required CI is now recorded as a live, SHA-bound trace: issue #2106 →
mission `01M68EXB4ESBMQTM4387J0QNXF` → the owner's Feed confirmation → delivery
`01M68EXB4EKJG30CXXJW60Y4NR` publishing PR #2188 at `844c2a8b` → the owner-confirmed
`code.ready_for_review` (`path: "asked"`) bound to that head → `check`/`hygiene` on it
(`docs/status/2026-11-01-live-mission-publication-trace.md`). The PR was merged by the Tier 4
merger (`gate-queue.yml` `merge`, `scripts/ci_merge.py`) as repository actor `Jianyu010`, outside
PPMA's own runtime.
The trace exposed one gap that stays open (#2237): the mission wrote a PR body with no issue
link, so `hygiene` failed until the owner edited the body, because no connector tool edits a PR's
title or body. That correction is outside the reviewed repair loop. An external agent calling the
owner API is explicitly not such a trace. No PR CI model calls, automatic merges or changes to
existing workflow gates are introduced.
