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

## Implementation candidate: owner-controlled automatic routine admission

The PPMA PR #230 follow-up adds a new path in the shared ci_gate.py, with the
same source copied to the Health Suite integration branch. On eligible PR events,
the trusted base-branch guard checks author permission, same-repository origin,
main base, exact HEAD SHA, mergeability, exclusive HEAD ownership and allowed
paths; it waits for the required GitHub Actions checks on that SHA and demands
the github-actions source. A title/body edit also demands freshly started
hygiene before proceeding. The guarded scenario and independent verification
then run and finish revalidates tier-1, SHA and admission eligibility.

Low-risk allowlisted paths: src/, tests/, examples/, general docs/ and README.md.
Protected paths include workflows, CI scripts, contracts, dependency manifests,
Makefile, ADRs and operations policy. Forks and authors without write access
never take the automatic route. Those cases keep the maintainer-ready path.

Both gate workflows now isolate the cross-repository read-only deploy key:
the credential-bearing source job reads the pinned SHA as data, checks out
the partner repo, and exports a Git bundle; a separate secrets-free scenarios
job downloads that bundle and runs the untrusted PR with a read-only token.
The bundle preserves the actual Git commit identity needed by evidence checks
without copying Git credential configuration. No source file from the PR is
executed in the credential-bearing job.

Activation is explicit: repository owner sets AUTO_ADMISSION_ENABLED=true
as an Actions variable **only after** ADR-0026 approval, paired PR review,
runtime/test verification and CI recovery. The variable is not set by this PR.
With the variable unset, all previous ready semantics remain in effect.
Model findings remain advisory; no automatic merge is enabled.

Adoption checklist:

1. Confirm owner approval of ADR-0026 (amending #277).
2. Merge reviewed PPMA change, then merge matching Health Suite change,
   respecting its main-to-main plan sync check. Keep the flag disabled
   until both repositories are aligned.
3. Restore hosted Actions, verify the source bundle is valid, S1/S2 pass,
   and no secret appears in execution Job environments.
4. Execute red/green tests: low-risk green auto-passes; red CI, stale SHA,
   high-risk path, fork, changed title and broken evidence cannot pass.
5. Enable separately per repository and observe audit logs and resource cost.

Local no-provider tests:

    uv run --locked pytest -q tests/ci/test_ci_gate.py tests/ci/test_ci_auto_gate.py tests/ci/test_ci_integrity_gate.py

Until the paired deployment and validations complete, auto admission is
implemented but not established as an effective hosted merge policy.

## Cross-repository source disclosure safeguard

AUTO_ADMISSION_ALLOWED_AUTHORS must be set to an explicit comma-separated
allowlist of authors whom the owners have approved to run code with access
to BOTH private repositories. Repository write permission alone is not
sufficient. Missing/empty allowlist fails closed even if auto admission is
enabled. The default is no automatically admitted authors.

Source bundles uploaded as short-retention artifacts can be visible to
users who can access Actions artifacts in the executing repository. Because
they can contain private partner source (and its Git history), both owners
must explicitly approve the artifact access audience, retention, and any
cross-repository source-sharing implications before enabling this path.
A future reduced-snapshot transfer is preferable to a full-history bundle.
Do not enable automation if the partner source must not be exposed to
the candidate execution environment or its artifact readers.
