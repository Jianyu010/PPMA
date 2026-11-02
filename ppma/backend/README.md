# Linkie Backend

Proposed package location for the Linkie refactor. Runtime code has not moved here.
Extraction source in the legacy PPMA baseline: `src/ppma/api, src/ppma/runtime and src/ppma/bootstrap`. No implementation is present here.

- [Scope, boundaries, scenarios and task list](../../docs/linkie-roadmap.md#21-backend-separation).
- [Package documentation](docs/README.md).

Implement only accepted contract slices, with independent package tests and the shared
behavior/performance checks in the roadmap. Directory placement does not authorize a
new state writer or an unreviewed change to an accepted public contract.
