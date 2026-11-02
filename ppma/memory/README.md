# Linkie Memory

Proposed package location for the Linkie refactor. Runtime code has not moved here.
The current implementation remains in `src/ppma/core/ingestor and memory-owned surface/skeleton/commit/storage responsibilities`.

- [Scope, boundaries, scenarios and task list](../../docs/linkie-roadmap.md#1-detailed-memory-refactor).
- [Package documentation](docs/README.md).

Implement only accepted contract slices, with independent package tests and the shared
behavior/performance checks in the roadmap. Directory placement does not authorize a
new state writer or a change to the current public contract.
