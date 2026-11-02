# Architectural protocols

[Documentation updates](../UPDATES.md) · [Pending entries](../updates/README.md)

## Required for every task

1. [Current status](../current-status.md): what is agreed, proposed and implemented.
2. [Working baseline](../procedures/working-baseline.md): authority, scope and evidence.

Read the relevant topics below before changing an affected area. These are
normative architectural proposals except where explicitly marked accepted:
submission v1 is accepted under ADR-0001; detailed package/ownership rules remain
under discussion. The bounded action-consistency principle in events-and-authority
is also owner-selected; its interface mechanisms remain proposed. Stable principles in AGENTS.md and
the owner-approved documentation convention apply now.

| Topic | Read when |
|---|---|
| [Memory service](memory-service.md) | Accepted submission subset and proposed broader memory boundaries |
| [Submission v1](../specs/memory/observation-submission.md) | Implementing or consuming the accepted JSON/multipart submission contract |
| [Memory–Commander interface draft](../specs/memory/commander-interface.md) | Designing menu/details, revalidation, change replay, action-status publication and Host handoff; includes diagrams |
| [Packages and processes](packages-and-processes.md) | Naming, distribution, substitution or deployment changes |
| [Package dependencies](package-dependencies.md) | Adding an import, shared contract or cross-package call |
| [Internal boundaries](internal-boundaries.md) | Designing components, ports, adapters or composition |
| [Data ownership](data-ownership.md) | Reading/writing records, changing schemas or projecting state |
| [Events and authority](events-and-authority.md) | Routing, authorization, retries, recovery or cancellation |
| [Code placement](code-placement.md) | Deciding where a new responsibility belongs |
| [Code quality](code-quality.md) | Implementing/refactoring behavior or evolving public APIs |

[Procedures](../procedures/README.md) describe how to work and propose changes.
[ADRs](../adr/README.md) retain decision rationale; accepted decisions must also
be reflected in the current protocol, so readers need not reconstruct it from history.
[Lessons](../lessons/README.md) supply evidence and limits, not overriding authority.
