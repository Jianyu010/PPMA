# Verification and change rules (proposed gates, not implemented)

**Current branch:** documentation and structure only. Verify local links/anchors, accepted versus
proposed status, source digests and that the tracked tree contains no application code, tests,
workflows or build/dependency configuration. Do not run or claim a legacy `make check` here.

**Future executable gates below are proposed, not implemented.** No migration or capability
implementation is authorized by this document.

Package-local tests cover rules, adapters and state transitions. Root tests cover
cross-package scenarios. Protocol conformance is black-box. Use fake clocks,
models, storage and transports by default; real calls require an explicit live
suite and authorization, never ordinary PR checks. Fixes begin with a reproducer.

Before accepting this architecture, establish executable checks for:
1. Package dependency allowlists, no cycles, no private imports and no workspace-path hacks.
2. Within-package layers, restricted write ports and adapter boundaries.
3. Contract compatibility and serialization; clients cannot pull in service implementations.
4. Clean wheel installs/builds, memory-only DM use and supported version combinations.
5. Unauthorized reads/writes, duplicate events, stale evidence, restart, cancellation
   and uncertain effects, plus at least one successful authorized end-to-end path.

Import checks alone cannot prove state ownership or behavioral correctness.
Pair them with negative tests and package-install tests. Do not weaken a rule with
an import ignore, dynamic import or wrapper that merely conceals the forbidden edge.
Plugin discovery is the explicit exception for registered provider factories, not
permission for arbitrary cross-package imports.

Use [change control](change-control.md) for architectural decisions and AGENTS.md
protection. Package-local protocols may specialize, not contradict, global rules.
Until acceptance and implementation, describe proposed gates as proposed and run
only checks that actually exist. Do not report a working package from an empty tree.
