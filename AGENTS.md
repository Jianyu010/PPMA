# Linkie — essential instructions

## MUST READ

Read [docs/protocols/README.md](docs/protocols/README.md) before working. Follow
its mandatory baseline and task-specific reading map. It carries current status,
accepted constraints and proposed changes; do not infer authority from a folder.
Use [docs/README.md](docs/README.md) for other information and consult relevant
[lessons](docs/lessons/README.md) before repeating an approach.

## Architectural principles

- Respect package and component boundaries. Use explicitly published interfaces;
  never access another owner's private modules, tables or writable state.
- Keep dependency graphs acyclic. Give each authoritative state domain and
  business rule one owner; enforce its invariants at that owner's boundary.
- Keep modules cohesive and coupling explicit. Isolate domain rules from I/O,
  transport and provider mechanics. Inject dependencies; avoid hidden mutable state.
- Share stable concepts deliberately. Similar-looking code alone does not justify
  a shared package, and a common utility must not become a second policy owner.
- Replacement requires behavioral contract compatibility, not merely matching
  signatures. Verify boundaries and outcomes; do not equate green import checks
  with complete correctness.

## Changes and evidence

Follow [the change procedure](docs/procedures/change-control.md) before changing
accepted constraints. Keep proposed, accepted, implemented and verified claims
separate. Do not bypass a boundary to make a check pass. Report what was tested
and what remains unknown.

This file is deliberately concise and mostly static. **Any edit requires explicit
maintainer approval of the proposed change.** Agent self-approval is insufficient.
Keep changing status, package lists, detailed rules and history in `docs/`.
Routine work uses the documented change procedure without editing this file.
