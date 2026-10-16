# ADR-0025: Optional LLM reviewer as an advisory PR signal

- Status: Proposed (#275)
- Date: 2026-10-15
- Related: ADR-0012, ADR-0021 §Decision 9, ADR-0024, #163, #230

## Context

Deterministic tier-1 checks and reviewed S1+S2 scenario gates catch repeatable failures.
They cannot reliably flag semantic regressions such as a changed idempotency assumption,
an error path without compensation, a new implicit cross-repository coupling, or an
incomplete negative test. A model can surface hypotheses about these failures, but
probabilistic output cannot prove correctness and may hallucinate.

## Decision (proposed; opt-in implementation only)

1. **Never make the model a Required Check.** Keep \`check\`, \`hygiene\`,
   \`ci-integrity\` and the human-reviewed \`merge-gate\` authoritative. AI cannot
   apply \`ready\`, approve, update rulesets, or merge a PR.
2. **Trusted code, untrusted data.** A \`pull_request_target\` job checks out only
   the default-branch script. PR patch data comes through authenticated GitHub API
   calls and is never run/imported. Secrets are not available to candidate code.
   The model receives no credentials or tools and is told to ignore instructions
   embedded in the diff.
3. **Explicit external-data consent.** The administrator must configure repository
   variable \`AI_REVIEW_ENABLED=true\` and secret \`AI_REVIEW_API_KEY\`, after
   reviewing provider data retention, code privacy and costs. Without both,
   no source code is sent to a provider. Simple redaction is defense in depth,
   not proof that source contains no sensitive information.
4. **Bounded, evidence-oriented analysis.** Limit each request to 40 files / 45,000 characters (up to six batches),
   without silent partial-review success. Require JSON findings with supported paths,
   evidence, severity and confidence. Show only confidence >= 0.7.
   This threshold filters noise; it is not a calibrated accuracy guarantee.
5. **Idempotent PR commentary.** The job updates its own marker comment when
   possible, labels the reviewed commit SHA and clearly states the advisory role.
   If the PR head changes before publication, discard the stale report.
6. **Failures are not passes.** Provider outages, invalid JSON, empty credentials
   and oversized diffs must never emit a model-approved status. Advisory failures
   must not block PR merge; human review remains responsible.
7. **Governance and audit.** Distinguish model claims from tested CI evidence.
   The maintainer checks important findings and may request new deterministic
   tests. Measure false-positive rate, usage, review cost and useful defects found.
   Treat model review text as external input requiring human verification.

## Future blocking option — not authorized by this ADR

A future required AI check would need a separate accepted ADR, documented quality
benchmarks, reproducible model/versioning policy, outage fallback, spending limits,
privacy approval, a trusted operator/maintainer override and demonstrated red/green
merge-denial tests. It cannot be activated by only adding an Action context to a
Ruleset.

## Rollout

Merge the advisory implementation to main only after review. Enable the variable
and secret only after the repository's owner approves external model use. Confirm:
a PR gets one advisory comment; a new SHA replaces it; changed PR code is never
executed with the model credential; a model outage cannot publish \`merge-gate\`
success or make the PR appear compliant.

The existing ADR-0021 human review process is unchanged.

## PR #230 implementation refinement

The external reviewer enumerates and partitions text patches, failing incomplete on
binary files, oversized work, invalid model JSON or unsupported added-line references.
An incomplete review never claims successful coverage. Excess findings are disclosed.

OpenCode Review on the existing private self-hosted runner remains the recommended
primary internal provider. The external API reviewer is an explicitly opt-in second
opinion; never expose private diffs before the owner's data-disclosure approval.

The non-authoritative offline admission evaluator is documented separately. It cannot
set statuses, add ready, approve or merge and is NOT a replacement for the owner
decision in ADR-0021 / #277. Actual human-less admission needs a revised owner
decision, coordinated changes in both repositories, and hosted red/green proof.
