---
name: design-boundaries-and-contracts
description: "Use when collaboratively designing reusable package boundaries or service/API contracts, extracting a subsystem for another product, or reconciling architecture reviews before accepting a design. Not for routine implementation of an already accepted spec."
---

# Design Boundaries and Contracts

Turn a broad architectural intention into a bounded, implementable agreement
through evidence and dialogue. The human chooses material trade-offs; the agent
does the analysis, proposes concrete defaults, and preserves the decisions.
Long discussions and elaborate documents are not themselves quality evidence.

## Establish the decision, not just the diagram

Read applicable repo instructions, current specs/ADRs and the relevant code.
Separate **observed behavior, owner requirements, proposals, accepted decisions,
implementation and verification**. Record evidence scope; do not infer implementation
from folders or correctness from import checks.

State the actual consumer and one real workflow. If none is supplied, label any
illustrative scenario as an assumption; do not turn it into new product requirements
or extra endpoints. Distinguish code reuse from shared
deployment/data, packages from processes, and authoritative state from read projections.
Ask for missing information only when it changes the decision. Prefer one consequential
question at a time, with a recommendation and its cost; continue independent investigation.

## Work one scenario at a time

For each material choice, establish **need → alternatives → counterexample → decision
→ consequence → record**. Compare only plausible alternatives, not a generic checklist.
Explain what would fail under the attractive alternative. Disagree with unsupported
premises; do not silently replace the user's goals with a preferred framework.

Before choosing endpoint names, identify the caller's operation and promise. For
each field, identify producer, meaning, scope, optionality and responsibility for
preserving it. Distinguish identities, clocks, revisions, permissions and confidence.
Use [the worksheet](references/decision-worksheet.md) while developing a contract;
skip questions outside the selected scenario.

Exercise a normal path and relevant failure timelines: before/after durable acceptance,
lost reply, concurrent attempts, stale reads or changed authority. State exactly
when a guarantee holds. A sequence of checks is not automatically an atomic operation.

Classify concerns as **current public contract, internal mechanism, deployment
coordination or later scenario**. Implementation location alone does not decide this:
internal receipt expiry, for example, changes an external retry guarantee. Conversely,
an internal retry algorithm need not become an API endpoint. Defer without losing
the dependency; reopen only when new evidence changes a current guarantee.

## Challenge reviews and close decisions

Use [review and acceptance](references/review-and-acceptance.md) for reviewer findings,
conflicting proposals or freeze decisions. Verify cited evidence, reproduce the claimed
failure sequence, and assess the proposed fix independently. Review consensus on an
agenda is not agreement on a solution, and neither is owner acceptance.

Do not prescribe arbitrary review-round counts or manufacture disagreement. Seek
specific counterexamples until remaining disagreement is resolved or explicitly
assigned to the owner. Use independent agents only when authorized; this skill
does not itself authorize delegation or external communication.

## Persist and hand off

Follow the repository's documentation conventions. Keep current normative behavior
in one spec, rationale/alternatives in a decision record, reusable failures in lessons,
and navigation/status/history consistent. Retain history but label superseded choices.
Avoid extra folders, universal common packages and scaffolding without a responsibility.

Freeze only the scope actually accepted. Choosing defaults on the user's behalf may
produce a proposal; it is not permission to label it accepted. A partial acceptance
must name its remaining decisions. Once accepted, do not casually reopen it or add
hidden behavior as an implementation detail. Verify current links, examples and
contradictory status labels; future conformance cases are not executed tests.

End with: accepted scope; concrete open/deferred items; canonical files; verification
performed; next useful scenario. Design acceptance does not authorize implementation.

## Supporting material

- [Decision worksheet](references/decision-worksheet.md): field ownership, scenario
  traces, alternatives and responsibility allocation; adapt rather than fill blindly.
- [Review and acceptance](references/review-and-acceptance.md): critical review,
  documentation closure and evidence standards.
- [Worked session](references/worked-session.md): the Linkie/DM discussion and
  reversals that produced this method. Read for examples, not project defaults.
- [Evaluation cases](references/evaluation-cases.md): for maintainers testing this
  skill; not required during an ordinary design conversation.
