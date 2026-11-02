# Initial validation record

**Date:** 2026-11-02. This is evidence about the skill, not runtime evidence for
Linkie's API. Eight independent agent exercises were run with no parent-session
history: two baselines, four initial skill-assisted cases, and two follow-ups.
Evaluation prompts and criteria are described in [evaluation cases](evaluation-cases.md).

## Method

Baseline agents received only the scenario and supplied artifacts, not this skill.
Skill-assisted agents received the same request for paired cases A/B plus SKILL.md
and the worksheet/review references. They were explicitly excluded from reading
the worked session, evaluation cases and this report, so the grading criteria and
prior answers were not supplied as the desired response. Cases C/D added transfer
checks; no baseline for them was run.

Documentation edits were restricted to temporary fixtures, not real product code
or the skill itself. The primary agent inspected actual outputs and revised the
skill only for observed weaknesses. No role-play claim is treated as a real service
test. Tests were not repeated until convenient successes appeared.

## Outcomes

| Case/run | Observed result | Interpretation |
|---|---|---|
| A baseline: reviewer pressure | Challenged process-per-package, shared-status coordination, hash/409 changes and silent expiry; refused full freeze | Passing baseline; no claim the skill created this competence |
| B baseline: architecture sketch | Challenged topology but instructed “Freeze this ingestion contract” while inventing unaccepted semantics; later admitted payload was unresolved | Failed acceptance discipline despite useful architectural analysis |
| A with skill | Preserved accepted identity policy, used race/lost-reply examples, kept auth/files/retention open, distinguished agenda from acceptance | Passed the exercised requirements |
| B with initial skill | Kept defaults proposed, but invented “can determine whether indexing succeeded” and added get_submission status API | Acceptance improved; scope expansion remained |
| C with skill | Rejected false quotation/transaction claim; identified check→ready window and correctly limited what that counterexample proves about strict serializability | Passed supplied-evidence and guarantee reasoning check |
| D initial fixture | Updated current spec/checks/menu/status and preserved history, but treated an internal payload digest as an existing public receipt field | Exposed ambiguity in fixture plus unsupported inference about public schema |
| B after targeted refinement | Labelled text ingestion an illustrative assumption; proposed only one operation, no invented status endpoint, and sought scoped owner acceptance | Passed retest for the observed scope problem |
| D clarified fixture after refinement | Preserved exactly the explicit four public receipt fields, removed comparison/conflict/expiry requirements from current behavior, updated all related docs, retained history | Passed clarified artifact exercise; not a controlled same-fixture comparison |

## Concrete failures and corrections

Baseline B said “Freeze this ingestion contract” despite no owner acceptance of
its newly chosen acknowledgement, payload validation or retention semantics. The
skill requires distinguishing a concrete recommendation from accepted behavior.

Initial assisted B supplied a new goal: “can determine whether indexing succeeded,”
then proposed `get_submission(source_id, event_id)`. Neither was in the request.
Added a narrow rule to label illustrative scenarios as assumptions and not derive
extra product requirements/endpoints from them. The fresh retest omitted that API.

Initial D's source prose listed internal storage without an explicit response
schema. Its answer claimed “all existing fields are preserved, including the
original payload digest.” The source did not establish that digest as public.
Added guidance to distinguish stored columns from wire fields and identify such
ambiguity. The second fixture explicitly listed the public fields to make the
acceptance criterion unambiguous. Both skill and fixture changed: the second result
cannot isolate the skill's causal contribution.

## Artifact and packaging checks

- Bundled skill validator checks the entrypoint's frontmatter/name and scaffolding.
- Local-reference/anchor checks and package-copy/archive byte comparisons verify
  that the portable package is complete and matches the local skill source.
- Main entrypoint is about 660 words; detailed material is loaded selectively.
- Package contains no user-specific absolute paths, credentials, required external
  tool integrations or dependency on the original Linkie checkout.
- The final documentation fixture's spec, menu, history and future checks were
  inspected. Its original history prefix and instruction file were preserved.

## Limits

This small, qualitative evaluation is not a statistical demonstration, a universal
guarantee, or proof that the skill improves every capable model. One baseline was
already strong. Case D's clarified fixture prevents a direct causal comparison.
No real multi-day team adoption, alternate model family, external reviewer session,
or production API implementation was tested. Follow-up changes should come from
observed use, not accumulating rules for imagined failures.
