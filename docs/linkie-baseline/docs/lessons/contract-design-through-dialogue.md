# Designing a contract through dialogue

**Context:** PPMA extraction and Linkie/DM Memory submission discussion, through
2026-11-02. The result is an accepted design, not an implemented service.

The owner requested a reusable skill so a teammate could do similarly careful
design work. The portable [skill package](../../exports/design-boundaries-and-contracts/SKILL.md)
contains a [worked reconstruction](../../exports/design-boundaries-and-contracts/references/worked-session.md)
of the discussion, including rejected alternatives and corrections. Its examples
are a dated teaching snapshot; they do not supersede the canonical specification.

## What worked

For each consequential choice, connect consumer need, responsibility, alternatives,
a concrete failure sequence, the owner's decision, and the written consequence.
Examples from this session include delivery identity surviving a lost reply;
source/observer/caller time attribution; multipart versus upload-first attachments;
and the final decision to make payload consistency the caller's responsibility.

Keep distinct package/process/database boundaries, operational authority versus
retrievable status, and design acceptance versus runtime verification. Work through
one consumer operation while naming dependencies on later scenarios.

## What needed correction

- The exhaustive directory scaffold made unsettled guesses appear authoritative.
- Broad review findings were initially treated as blockers to the submission API,
  even where they concerned internal mechanics or later interactions.
- A review quoted a paraphrase as if it were current normative text; checking the
  actual specification changed the conclusion.
- Revalidation followed by release was not a demonstrated atomic guarantee.
- Agreement on an amendment agenda was overstated as final design agreement.
- Payload-fingerprint/409 rules had to be removed when the owner chose identity-only
  dedup; appending a new sentence without updating examples/tests would be insufficient.

The method is not to copy the final API's process count, limits or policies. It is
to preserve a trace from the actual requirement to its accepted trade-off.

## Evidence and limits

Current behavior is defined by the [submission specification](../specs/memory/observation-submission.md)
and [ADR-0001](../adr/0001-memory-submission-v1.md). The
[rationale](../architecture/memory-submission-design.md) and
[action-surface note](../architecture/proactivity-surface-interaction.md) preserve
important reasons and deferred work. Existing import/scaffold lessons provide
additional scoped evidence.

The skill was exercised with isolated agent scenarios; its
[validation record](../../exports/design-boundaries-and-contracts/references/validation.md)
distinguishes observed failures, passing baselines, assisted runs and limitations.
This does not establish production API correctness or guaranteed agent behavior.
