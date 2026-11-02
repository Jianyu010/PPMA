# PPMA rules to retain, revise and enforce

Discussion evidence for the [proposed Linkie AGENTS.md](../../AGENTS.md).
Reviewed 2026-10-31 against local PPMA commit
`29c39f742eefe21dcbe0ba451b3b49f4d03add21`.
This is a scoped architecture review, not a full correctness or security audit.
No PPMA implementation or accepted ADR was changed.

## What was actually verified

`uv run lint-imports` completed successfully: **16 contracts kept, 0 broken**,
622 files and 4,932 dependencies analyzed. The write-port contract has one
explicit allowed import for `core.commit`. This is the intended authority edge,
not evidence of a bypass. No full test suite was run for this documentation task.

PPMA already has cross-distribution rules: contracts cannot import PPMA,
conformance is black-box, Bridge cannot import PPMA, PPMA cannot import Bridge
or provider implementations, and connectors cannot import each other. Therefore
“all current boundaries are only within components” is not accurate.

Evidence: [import configuration](https://github.com/Jianyu010/PPMA/blob/29c39f742eefe21dcbe0ba451b3b49f4d03add21/pyproject.toml#L152),
[architecture target](https://github.com/Jianyu010/PPMA/blob/29c39f742eefe21dcbe0ba451b3b49f4d03add21/docs/adr/0023-package-layout-follows-the-component-map.md).

## Keep: rules with a clear purpose

| Existing principle | Why it remains useful | Linkie treatment |
|---|---|---|
| Contracts independent of implementations | Consumers can share a protocol without installing its server | Retain and check clean installation of each contract/client artifact |
| Typed ports and injected adapters | Model/storage providers can change without domain changes | Retain; public cross-package interfaces become versioned |
| Pure memory rules | Deterministic mutation rules can be tested without model or database I/O | Retain inside memory; test side-effect freedom as well as imports |
| Apps report observations; authorized logic decides | An input is not permission to perform an effect | Retain at the product ingress and command-admission boundaries |
| Provenance, sensitivity, pinned policy and calibration | Refactoring must not discard the basis for decisions or authority | Carry explicit metadata through each new contract |
| Prompts owned by the asking capability | Provider adapters must not become another policy engine | Memory, Proactivity or Missions owns its own framing; HyperAgent handles execution mechanics |
| One bounded retry level per operation | Nested retries multiply cost and can duplicate effects | Specify inference, transport and workflow retry ownership separately |
| Black-box conformance and fake adapters | Consumers can validate compatibility without importing implementation or spending model tokens | Retain; add standalone consumer and distribution checks |
| Source layout follows responsibilities | Placement is easier to explain and review | Retain, without equating every directory to a release artifact or daemon |

Sources: [ADR-0008](https://github.com/Jianyu010/PPMA/blob/29c39f742eefe21dcbe0ba451b3b49f4d03add21/docs/adr/0008-engine-independence-ports-and-adapters.md) and
[ADR-0028](https://github.com/Jianyu010/PPMA/blob/29c39f742eefe21dcbe0ba451b3b49f4d03add21/docs/adr/0028-hyperagent-scope-ports-and-failures.md).

## Gaps: green checks do not establish the desired isolation

### 1. The layer graph treats the whole Core as one unit

`pyproject.toml:247` permits the whole `ppma.core` layer above storage and
HyperAgent. It does not isolate Ingestor from Commander. Concretely,
`core/ingestor/runner.py:25` imports Commander's `answer_sources` and `load_work`.
That dependency is legal under today's rules, but extracting memory would expose
Commander's work representation unless replaced by an explicit context contract.

This is a coverage gap relative to the new goal, not a current lint violation.
A public facade re-exporting the same private objects would not fix it.

### 2. A generic read port leaks schema knowledge

The storage read-port module advertises access to Core and Runtime. Ingestor
reads manifests, filter state and work records using that port. A `Protocol`
type alone does not make this semantically decoupled: callers still know another
owner's keys and record shapes. Replace cross-owner reads with scoped capability
queries. Keep generic repositories private to the state owner.

### 3. The current proposal is a monolith-internal transaction description

`core/ingestor/proposal.py` constructs entry, scheduler, skeleton and wake deltas.
Its replay description includes a Python callable. This is useful inside the
current facade transaction, but unsuitable as a public network protocol or a
portable memory result. Public outputs need semantic, serializable operations
and committed change records, without PPMA storage paths or callbacks.

Sources: [Runner](https://github.com/Jianyu010/PPMA/blob/29c39f742eefe21dcbe0ba451b3b49f4d03add21/src/ppma/core/ingestor/runner.py),
[Proposal](https://github.com/Jianyu010/PPMA/blob/29c39f742eefe21dcbe0ba451b3b49f4d03add21/src/ppma/core/ingestor/proposal.py),
[read ports](https://github.com/Jianyu010/PPMA/blob/29c39f742eefe21dcbe0ba451b3b49f4d03add21/src/ppma/storage/ports/read.py).

### 4. Several contract titles promise more than their lists encode

The rule titled “Skeleton and plug-ins import only ...” is a forbidden-module
list with `allow_indirect_imports = true`; it is not a complete allowlist of
permitted dependencies. Similarly, SDK bans enumerate known vendor names.
A newly introduced package/provider is not automatically prohibited merely
because its conceptual category appears in the title.

Use explicit package-edge allowlists and automatically classified first-party
modules, with tests demonstrating forbidden edges fail. Keep accurate rule names.
The proposed #152 independence/star scheme is still described as planned in
ADR-0023 and ARCHITECTURE.md; it is not the currently configured layer contract.
This review does not claim anything about #152's current GitHub issue status.

### 5. Import restrictions are not runtime authority enforcement

Banning write-port imports does not prove that code cannot open a database or
filesystem directly, nor that an allowed call cannot violate a scope or lifecycle.
The current lint pass proves its configured import graph, not those properties.
Add state-ownership tests and operation-level authorization tests. OS/process
isolation is a separate guarantee; in-process components are not hostile-code sandboxes.

### 6. The small-module guideline is not delivering uniformly small modules

In this checkout `core/facade/events.py` has 1,903 lines and `wake.py` has 1,537.
The repo's roughly-300-line guidance is advisory. Size alone proves no defect,
but these central coordinators are concrete review targets for accumulated
responsibilities. A line-count gate or splitting into arbitrary helper files
would not establish cohesion. Prefer bounded use cases and explicit dependencies.

## Supersede for Linkie: valid monolith rules that no longer fit

- **Only Core commits all state.** The new design needs one validated commit
  authority per owner, not a second service secretly writing Core's database.
  This is an intentional architectural change requiring an accepted ADR.
- **Missions can own no authoritative state.** Preserve “Missions cannot commit
  beliefs, grant itself permission or certify an act's success”; permit it to
  own its execution attempts/checkpoints. ADR-0044 currently says Core owns
  task state and Missions keeps caches. Migration must separate control grants
  from execution records rather than copy authority into both stores.
- **Exactly one global reasoning entry point.** Preserve one declared path per
  use case and model-port use, but independently reusable memory and proactivity
  need their own interfaces. Routing every operation through Linkie backend
  would reintroduce the dependency DM is trying to avoid.
- **Only one global composition root.** Each installable capability needs a local
  root/factory; the product host composes public factories. Global bootstrap must
  not know every private adapter constructor in every package.
- **All task names belong to HyperAgent's Core-specific registry.** Keep validated
  task identities but let capabilities provide namespaced task descriptors.
  Otherwise every new DM task needs a HyperAgent source change. HyperAgent owns
  generic execution requirements and validates configured task descriptors.

Source: [ADR-0044](https://github.com/Jianyu010/PPMA/blob/29c39f742eefe21dcbe0ba451b3b49f4d03add21/docs/adr/0044-missions-scoped-routes-and-confirmed-lifecycle.md).
These revisions are proposals; current PPMA invariants remain in force.

## Rules we should not adopt as universal remedies

**A strict star for every module** can create a facade that knows everything and
forwards every trivial call. Prefer a small explicit interface at a real
component boundary and an acyclic dependency graph inside it. A facade is useful
when it presents a coherent capability, not just when it reduces import arrows.

**Moving every shared type into common** converts local changes into coordinated
releases. Put consumer-owned ports with their consumer, shared wire values with
the relevant protocol, and only demonstrably domain-neutral values in common.

**A process for every package** does not improve code cohesion. It adds network
failure, deployment and recovery obligations. Keep the agreed three-process
baseline, with HyperAgent as a library.

**Every directory deserves an implementation** is wrong. The earlier expansion
created roughly a thousand directories as requested for a comprehensive showcase.
That is not evidence of clean architecture. Many leaves are better represented
by a file, and some will prove unnecessary. Approve responsibilities and boundaries,
not a mandate to populate every leaf. This draft does not delete the showcase.

## Remaining decisions, not hidden implementation assumptions

1. Exact distribution/import names and whether contract clients ship separately
   from definitions. Service implementations must never become client dependencies.
2. Backend/UI API binding ownership. The draft requires a documented product API;
   the showcase has no dedicated contract artifact for it yet.
3. Versioned capability operations and event envelopes, consistency/read-set
   semantics, retention/cursor expiry and upgrade policy.
4. Field-by-field state migration, recovery, revocation and backup coordination.
5. Concrete architecture checks and CI commands. Linkie has no executable gates
   today; the successful PPMA lint run must not be presented as Linkie enforcement.

The next acceptance step is to review [package dependencies](../protocols/package-dependencies.md)
and [data ownership](../protocols/data-ownership.md). Nothing in this document authorizes implementation.
