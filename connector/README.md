# Linkie Bridge and Connectors

Proposed package location for the Linkie refactor. Runtime code has not moved here.
Extraction source in the legacy PPMA baseline: `bridge and connectors`. No implementation is present here.

- [Scope, boundaries, scenarios and task list](../docs/linkie-roadmap.md#26-bridge--connectors-separation).
- [Package documentation](docs/README.md).

Implement only accepted contract slices, with independent package tests and the shared
behavior/performance checks in the roadmap. Directory placement does not authorize a
new state writer or an unreviewed change to an accepted public contract.
