### 2026-11-02 — Align the Commander interface draft with the submission specification format

Rewrote [scenario 2](specs/memory/commander-interface.md) in English using the
structure of [scenario 1](specs/memory/observation-submission.md): a scenario title,
an opening Status line, numbered contract sections, field tables, request/response
examples, errors and retry obligations, acceptance scope and eventual conformance cases.
Translated all four diagrams and descriptive JSON values, and updated the
[Memory reading menu](specs/memory/README.md).

This is a presentation and language revision of the interface draft. Routes,
machine-readable fields, example identities, bounds and accepted consistency scope
are preserved; submission v1 is unchanged. The new interfaces remain proposed,
not implemented or runtime-verified.

Validation: all 10 JSON examples preserve their machine-readable data, excluding
translated descriptive text; 13 local links and Markdown structure checked;
four English Mermaid diagrams rendered with CLI 12.0.0 and visually inspected.
Submission v1 and AGENTS remain byte-identical to the reviewed branch baseline.
