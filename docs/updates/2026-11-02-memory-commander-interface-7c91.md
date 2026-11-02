### 2026-11-02 — Draft the Memory–Commander interfaces and diagrams

Aligned the [interface draft](specs/memory/commander-interface.md) with the
`codex/linkie-transition` baseline `25badfa6e487f6f9de96cd9cd9e4ec5c0620e7f4`.
It gives concrete menu/details, revalidation, change replay, action-status and
Host handoff proposals, with boundary, sequence, race and lifecycle diagrams.
The purpose is interface review alongside the existing submission path; submission v1 is unchanged.

Recorded the owner's bounded consistency choice in
[events and authority](protocols/events-and-authority.md): use committed memory,
recheck before dispatch, and accept changes after that check. This does not accept
all proposed wire fields or mechanisms. Updated [current status](current-status.md),
the [roadmap](linkie-roadmap.md), [spec navigation](specs/memory/README.md), boundary
links and the [action-surface rationale](architecture/proactivity-surface-interaction.md).
No ADR prerequisite, runtime implementation, conformance result or remote publication is implied.

Documentation validation: 10 JSON examples parsed; 112 local links checked;
four Mermaid diagrams rendered with CLI 12.0.0 and visually inspected;
Markdown structure and diff whitespace checked. AGENTS and submission v1 remain byte-identical.
