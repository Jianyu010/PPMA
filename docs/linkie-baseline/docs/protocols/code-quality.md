# Code quality and contract discipline

**Status: proposed architecture, not accepted or implemented.** No migration or implementation is authorized by this document.

Prefer cohesive functions/modules and explicit types to inheritance frameworks,
service locators, global mutable state and generic “manager” objects. Name the
operation and owner. Inject configuration, clients, clocks, IDs and cancellation.
Async paths must not block on I/O. UTC-aware timestamps; stable typed identifiers.
Validate untrusted boundaries with explicit schemas; use ordinary typed values
inside. Separate wire DTOs from persistence schemas. No broad catch-and-ignore;
translate failures at the owning boundary and retain useful cause/provenance.

The large empty directory scaffold is provisional, not a requirement to create
one class or service per folder. Collapse unnecessary levels when implementation
shows a cohesive module is enough. Roughly 300 lines is a review signal, not a
mechanical limit; split by responsibility, not into numbered fragments or mixins.

Published Python APIs, wire schemas and storage schemas have distinct compatibility
rules. Additive defaults and tolerant readers help, but unknown action kinds must
never execute. Breaking changes require versioning, migration and consumer tests.
Generated bindings/schemas are regenerated, not hand-edited. DM's clean installation
must work without an editable PPMA checkout or undeclared transitive dependencies.

## Cohesion, reuse and replacement

Keep one authoritative implementation of each business invariant. Extract shared
code when it represents the same stable concept with an explicit owner, not just
similar syntax. Small duplication is preferable to a shared abstraction that
couples unrelated domains or forces coordinated changes. Consumers of memory
rules call memory's API; they do not relocate those rules into a common tool.

Keep interfaces narrow and use-case oriented. No generic update-any-record API,
boolean-mode service with unrelated duties, or facade that simply re-exports
private implementation objects. Split responsibilities when their reasons to
change differ; avoid speculative extension frameworks and one-class-per-folder
implementation of the showcase.

A replacement must preserve supported behavior, authorization, consistency,
ordering, lifecycle, errors and resource/deadline guarantees, not just signatures.
Specify those guarantees and prove them with consumer/conformance tests. Transport
choice must not change the meaning of the same supported operation. Persistence
migration remains an explicit additional obligation when replacing a state owner.
