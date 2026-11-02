# Linkie

[Documentation updates](docs/UPDATES.md) · [Current status](docs/current-status.md)

Linkie is the new product name for PPMA. This branch is the **documentation and package
structure starting point** for its refactor. It contains **no application implementation,
PPMA Core logic, executable tests, build system or CI workflows**.

Start with the **[Linkie refactor roadmap](docs/linkie-roadmap.md)**. It contains:

1. Detailed Memory boundaries and the five guiding scenarios from the extraction discussion.
   Backend → Memory submission v1 is design-complete; the other boundaries remain tracked.
2. Separation plans for Backend, Memory, Proactivity, Missions, HyperAgent and Bridge/Connectors.
3. Parallel Memory extraction, menu/exact-ID retrieval and Commander development, with shared
   interface checkpoints, performance-preserving comparisons and migration/rollback criteria.

## How this branch is used

Refactor work branches from and merges into `codex/linkie-transition`, building the new
implementation from zero. Normal PPMA development continues on `main`. After the refactor,
main's new developments are adapted into Linkie's packages; once parity, performance and
migration are verified, the Linkie product replaces main.

See the [branching and cutover procedure](docs/procedures/branching-and-cutover.md) and
[main convergence ledger](docs/migration/main-convergence.md). This branch is not an early
replacement PR, and main must not be merged wholesale to restore the old structure.

## Intended package structure

| Package | Purpose |
|---|---|
| [Backend](ppma/backend/README.md) | Product composition, ingress, admission, routing and delivery |
| [Memory](ppma/memory/README.md) | Standalone memory engine and data layer, shared as packages with Digital Mate |
| [Proactivity](ppma/proactivity/README.md) | Commander reasoning and act management |
| [Missions](ppma/missions/README.md) | Scoped execution and supervision |
| [HyperAgent](hyperagent/README.md) | Reusable inference and harness library |
| [Bridge/Connectors](connector/README.md) | App integration host, independent SDK and providers |

[Contracts](contracts/README.md), desktop and dashboard documentation describe supporting
boundaries. Package folders are documentation locations, not installable artifacts. The
[full showcase directory inventory](docs/linkie-scaffold.txt) is a provisional responsibility
map; empty speculative leaves are not implementation obligations.

## Design and development references

- [Documentation menu](docs/README.md): current protocols, specs, decisions and lessons.
- [Repository guidance](AGENTS.md): concise architectural principles and required reading.
- [Accepted submission v1](docs/specs/memory/observation-submission.md): the completed design.
- [Legacy PPMA baseline](docs/legacy-baseline.md): source and behavior to extract and preserve.
- [Original Linkie design snapshot](docs/linkie-baseline/README.md): immutable discussion evidence.

The existing PPMA implementation remains on the original branches and in Git history. It is
not embedded in this tree. No runtime or performance success is claimed for this scaffold;
verification here checks documentation, source integrity and absence of implementation code.
