# Change control

## Routine work

Work within accepted boundaries does not require an ADR or an AGENTS edit.
Use ordinary review and the checks appropriate to the change. Documentation
clarifications may update topic files and menus without changing the constitution.

## Architectural changes

Propose an ADR when changing a package dependency, state authority, externally
observable contract semantics, a security guarantee or a deployment guarantee.
Include the problem, alternatives, decision, compatibility/migration consequences,
validation and rollback/recovery considerations. Keep its status Proposed until
an authorized maintainer explicitly accepts it; an agent cannot accept its own ADR.

Upon acceptance, update the canonical current protocol and its reading map in the
same reviewed change. Reference the ADR as rationale and identify superseded
rules. Do not require readers to replay all ADRs to discover the current rule.
Minor API additions within an already approved extension policy may follow that
policy without a new ADR; breaking semantics still require the decision process.

An urgent exception needs explicit maintainer authorization, bounded scope,
expiry/removal conditions and verification. Do not hide exceptions in lint ignores,
dynamic imports, wrappers or undocumented flags.

## AGENTS.md protection

Any edit, including wording or link changes, requires explicit maintainer approval
of that proposed diff. A request merely to implement an unrelated feature is not
approval to edit AGENTS.md. Approval must be recorded in the eventual PR or an
explicit owner instruction covering the change. This documentation reorganization
was authorized in the current conversation on 2026-10-31.

Keep package lists, status and detailed approval mechanics out of AGENTS.md so
normal evolution does not require constitutional edits. Do not add nested AGENTS
files to evade this requirement; prefer package-local protocol documents.

Before real collaboration starts, maintainers must configure CODEOWNERS with real
maintainer identities and required reviews/branch protection, including dismissal
of stale approvals. Protect the governance mechanisms as well as AGENTS.md.
These repository controls are **not configured** in this showcase. CODEOWNERS
alone does not enforce approval; do not claim protection without the required
server-side settings. No placeholder identities or fake enforcement files are added.
