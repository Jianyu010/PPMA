# PR #230: convergence on ADR-0021 Amendment 3

This note records what can safely land from the original layered-CI work after
the repository moved to the accepted 2026-10-17 CI design. It does **not**
declare a runner, merge rule, external model, or contract release deployed.

## Current CI authority

[ADR-0021](../adr/0021-layered-ci-pr-gate-ready-label-scenarios-nightly.md)
Amendments 2 and 3 govern the actual architecture: a dedicated, trusted CI
machine; the existing `check` and `hygiene` signals; a human `ready` path;
a separately reviewed OpenCode-driven automatic path; a future merge queue,
nightly live-model soak and automatic contract releases. The implementation
and acceptance of those latter features belong to #440–#443 and #342.
`ppma-health-suite` must adopt any changed shared script deliberately.

## Changes retained here

- `make check` now runs `security-suppressions`, a deterministic **offline**
  check that rejects unqualified Bandit `# nosec` directives across the root
  Python package and all configured uv workspace packages, including new connectors.
- The scanner matches Bandit's actual `COMMENT`-token semantics, rather than
  flagging prose mentions of `nosec` or inert Python string literals. Roots
  are derived from `pyproject.toml` instead of a stale hardcoded allowlist.
  Unreadable files, absent members or missing production roots fail closed.
- Negative regression tests show that bare suppressions fail and reviewed,
  explicit Bandit rule IDs pass. The target runs with `uv run` to use the same
  locked Python interpreter as the rest of the CI. This is a narrow guard
  **against hiding findings**, not a replacement for a full Bandit scan.
- Existing `make check`, scenario/soak decisions, status/label semantics,
  runner assignments, lockfile and published contracts are otherwise
  unchanged. No privileged workflow or unreviewed network dependency lands.

## Superseded old-branch implementations

The original PR contained workflows and scripts tied to the **removed fixture
S1/S2 scenario gate**, an inactive `ci-integrity` status, an unaccepted
automatic admission path, a duplicate external LLM review workflow, and a
Ruleset template that cannot be enforced on the current private Free-plan
repository. They are intentionally **not transplanted** to the modern branch.
The pre-convergence branch is preserved at
`backup/pr230-pre-adr3-convergence-20261017`.

The last review correctly found risks that must not be declared resolved by
merely dropping old code:

- **#440 / #458:** verified PR-head checks and OpenCode-review provenance,
  actual HEAD updater allowlist if partner source is used, edits after hygiene,
  sensitive rename source paths, and environment-mutation regression guards.
- **#441 / #458:** merge-gate source authentication and a gate that checks an
  up-to-date head at merge time. No direct status spoofing should grant merge.
- **#458:** module-specific UT attribution must use each module's own tests
  (or coverage contexts), rather than a single suite-wide coverage report.
  Do not re-enable the old module quality ratchets as though isolated.
- **#342 / #163:** actual runner and Ruleset enforcement, red/green acceptance
  and platform permissions remain separate operational prerequisites.

## Validation and merge policy

Run `uv run --locked pytest -q tests/ci/test_ci_suppression_gate.py`, then
`make check` on the **final PR head**. Hosted `check`, `hygiene` and
`merge-gate` must refer to that head and be genuinely green; a past local
receipt or an earlier PR SHA does not qualify. Merge only after the current
branch includes `main`, unresolved blocking review findings have been
resolved or explicitly transferred to their owning accepted-architecture
issues, and the live required checks admit the merge. Do not bypass a red
gate to close #230 or #458.
