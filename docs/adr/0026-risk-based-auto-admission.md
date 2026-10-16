# ADR-0026: Risk-based automated PR admission (proposal)

- Status: Proposed; owner approval required
- Related: ADR-0021, ADR-0025, #230, #277, #163
- Date: 2026-10-16

## Problem

Maintainer-applied ready is a serial dependency for every PR, including
routine well-tested changes. In agent-assisted development this delays
feedback more than deterministic CI and S1/S2 execution.

## Proposed amendment to ADR-0021

For a conservative class of PRs, permit the trusted default-branch gate
to authorize S1/S2 and produce merge-gate success **without adding ready**.
Eligible PRs must be non-draft, conflict-free, same-repository, authored
by a contributor with repository write permission, targeted at main, with
one exclusive current Head SHA and fully passing current-SHA required checks.
Changes are strictly scoped to allowlisted product/test/general doc paths.

Workflows, scripts, contracts, CI evidence and policy, dependencies, golden
fixtures, ownership rules and other sensitive files always escalate to
the original maintainer-ready path. Failures, unknown facts, cancelled checks,
stale hygiene after metadata changes, and duplicate heads fail closed.
All S1/S2 evidence remains mandatory and SHA-bound. A later red Tier-1 run
must revoke prior eligibility exactly as in the existing policy.

Review-provider output is a hypothesis, not proof: retain OpenCode and the
optional external model as advisory. Neither may create a ready label,
set merge-gate success, change branch protection or merge a PR.

## Trust isolation

The privileged pull_request_target guard always checks out policy from
main and never executes candidate code. Scenario execution runs in a separate
job without cross-repository deploy keys. A credential-bearing job only fetches
pinned source and exports a Git bundle containing no Git secret config.
Falling back to downloading candidate scripts and executing them with
secrets is prohibited.

## Rollout and rollback

Default OFF (AUTO_ADMISSION_ENABLED variable absent). The owner must explicitly
approve this amendment, both repositories must adopt byte-identical shared
ci_gate.py and synchronized gate workflow protection, and hosted tests must
demonstrate blocked merges on failed checks and successful repair.
Gradually enable ordinary PRs only; disabling the variable restores the
maintainer-ready requirement on subsequent evaluations. Existing green
statuses must be invalidated or revalidated during rollback before relying
on the old policy. Auto-merge remains a separate decision.

## Non-goals

No human-free release, contract breaking change approval, AI-reviewed security
exception, write access to external apps, or bypass of a branch Ruleset.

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
