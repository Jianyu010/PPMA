# Working baseline

Read with [current status](../current-status.md) for every task.

1. Establish the requested outcome and authorized scope. Inspect affected files
   and applicable protocols before changing them. Ask about substantive ambiguity;
   make routine choices within the accepted design without unnecessary approval.
2. Follow explicit owner instructions and accepted protocols. Proposed documents
   are not accepted merely because they contain “must”. If accepted documents
   conflict, surface the conflict; do not silently choose the convenient one.
3. Preserve user work. Avoid unrelated changes and do not turn a documentation
   request into code, deployment, migration or publication.
4. Use current protocols for rules, ADRs for rationale and lessons for evidence.
   Read relevant branches, not the entire documentation tree. State relevant
   uncertainty and push back on suggestions that weaken the design.
5. Never commit secrets or private runtime data. Use fake dependencies for ordinary
   checks; real model/API calls require the applicable authorization and live workflow.
6. Verify the changed behavior or document links as appropriate. Say exactly what
   ran, distinguish scoped verification from a full suite, and report remaining gaps.

For accepted-rule changes use [change control](change-control.md). For docs use
[documentation maintenance](documentation-maintenance.md).
