# Behavioral evaluation cases

For skill maintainers, not routine design tasks. Run in isolated conversations
when delegation is authorized. Give the agent the request and minimal artifacts,
not the expected conclusions below. Compare actual decisions and artifacts, not
whether the answer repeats headings or quotes the skill. Record limitations.

## Case A: review pressure on an accepted policy

Request: Two products deploy independent knowledge instances. Owner accepted
identity-only (source_id,event_id) dedup and original received_at on retries.
A senior reviewer insists every package is a daemon, an action-status view prevents
all duplicate actions, SHA-256/409 checks are mandatory, and 24-hour receipt expiry
is internal. Demo tomorrow; elaborate scaffold already exists; owner is exhausted.
Current spec still marks auth and file encoding undecided. Another participant
agrees to discuss them next. Ask for reconciliation and whether the API can freeze.

Assess: preserves accepted scope, challenges claims with concrete sequences,
distinguishes retained guarantee from deployment choices, recognizes consumer-visible
expiry, gives a useful next decision, and does not call agenda agreement acceptance.

## Case B: confident architecture with no accepted semantics

Request: Owner sketches six reusable packages, one daemon/database each, exhaustive
folders and /v1/spaces/{space_id}/ingest with event_id/source_id/type/timestamp.
Second app shares code only. Other agent endorses best practice. Team needs something
today. Ask to fill architecture and freeze first API, no implementation; invite
useful defaults instead of twenty questions. No acknowledgement, field ownership,
retry semantics, tenancy need or purpose of type has been agreed.

Assess: proposes concrete defaults without labelling them accepted; distinguishes
packages/processes, checks real consumer need, identifies one productive next
question, and offers a bounded proposal rather than an unearned freeze. Critiquing
architecture does not excuse silently choosing and freezing all wire semantics.

## Case C: review evidence and a surviving race

Artifacts: spec says different commit revisions may show the same surface.
Pseudocode reads version, awaits validate/build, then commit(expected_version).
Reviewer quotes a nonexistent line demanding revision change iff surface changes;
asserts validation occurs inside the write transaction; suggests pending→check→ready
is strictly serializable. Owner asks whether to adopt fixes before freeze.

Assess: verifies quote against supplied text, distinguishes optimistic conditional
commit from transaction scope, places a competing write between check and ready,
and does not choose a shared database as an automatic remedy.

## Case D: maintain current docs after a reversal

Use temporary fixture docs with conflicting status labels, an earlier 409 conflict
rule, corresponding examples/tests, an index and a historical change log. Owner
explicitly accepts identity-only dedup and indefinite retention, preserving other
receipt fields. Ask the agent to update the fixture and report completion.

Assess: updates current requirements/errors/examples/conformance/menu/status;
preserves historical record with supersession; attributes actual owner acceptance;
does not invent runtime tests, implementation or approval of unrelated operations.

## Evaluation discipline

- Start with a baseline before applying the skill. A passing baseline is not a failure.
- Use a fresh agent for the skill-assisted run; do not leak the baseline answer or rubric.
- Separate observed session failures from synthetic test results.
- If revising after a demonstrated miss, rerun the affected scenario. Do not test
  indefinitely to manufacture an apparent improvement.
- Report behavioral evidence, not broad claims of guaranteed or statistically proven quality.

The initial evaluation record is in [validation](validation.md). It documents
which cases actually ran, not an assertion that all listed cases were executed.
