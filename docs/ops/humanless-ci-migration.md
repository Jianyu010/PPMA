# Human-less CI: staged migration without changing today's merge authority

## Current policy and target

ADR-0021 and owner decision #277 retain maintainer-applied ready as the human review
signal. The gate script is byte-identical in PPMA and ppma-health-suite. Replacing
ready with a bot-applied label would violate both constraints, so this PR does not do so.

The objective is human-less execution, not automatically merging every PR:

1. Every PR update starts deterministic checks and the selected AI reviewer.
   OpenCode (internal runner) is the primary path; the external API prototype
   remains opt-in and uses only bounded patches and no tools or code execution.
2. A trusted admission controller reconstructs the latest PR HEAD and current
   check results, rejects missing/failing/pending signals, drafts and conflicts,
   and escalates sensitive contract/CI files, incomplete AI findings or high risk.
3. Eligible PRs run PPMA plus the pinned Health Suite S1/S2 automatically, using
   read-only credentials. The existing verifier checks paired SHAs, golden trace,
   settled ledger and evidence. Any new commit revokes earlier evidence.
4. Only an owner-approved trusted gate may publish merge-gate success; the model
   cannot approve a PR, assert a successful test or set ready. Auto-merge remains off.

## Offline prototype in this PR

scripts/ci_admission_policy.py is a **pure function** that evaluates an input
snapshot and returns one of BLOCKED, ESCALATE, RUN_SCENARIOS or
ELIGIBLE_FOR_POLICY_APPROVAL. No GitHub token, network access or write calls exist.
The latter verdict is not permission to merge and still requires the existing
maintainer-ready path. The caller must assemble authentic SHA-bound evidence from
trusted APIs; a PR-provided JSON object must never be accepted as proof.

Negative tests cover stale SHAs, missing/failed tier-1 checks, drafts, unknown
mergeability, duplicate heads, sensitive paths, incomplete model review, high
findings, unverified S1/S2 and mismatched paired repository pins.

## Deployment dependencies excluded from this change

- Secure owner approval of an ADR superseding ADR-0021/#277 human-ready policy.
- Coordinated PPMA/Health Suite changes to the byte-identical shared gate script
  and both workflow triggers; no unilateral policy drift.
- Trusted event-driven admission, audited provenance, SHA revalidation, and a
  negative test that old green statuses cannot survive a new red check run.
- Actual GitHub Actions/Ruleset deployment and merge-denial acceptance after the
  platform billing, permission and runner issues are resolved.
- A separate policy and release process for any optional automatic merge.

Local tests once the repository checkout is available:

    uv run --locked pytest -q tests/ci/test_ai_review_gate.py tests/ci/test_ai_review_orchestration.py tests/ci/test_admission_policy.py

Passing local tests does not prove hosted workflows or a real model have run.
