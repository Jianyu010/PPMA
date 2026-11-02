# Documentation maintenance

Owner-approved convention, 2026-10-31. Architecture details remain separately proposed.

## Navigation and scope

- AGENTS.md contains only stable essential principles and entry links. Its edits
  require maintainer approval under [change control](change-control.md).
- README.md is the menu. Put a link to docs/UPDATES.md near its top, then explain
  what each document covers and when to read it. Do not add a separate menu.md.
- Add a local README where substantive content needs navigation. Empty showcase
  branches need no menus. Package docs may identify missing content honestly.
- Keep protocols and lessons flat until a coherent group becomes hard to scan or
  needs separate ownership. Add at most one useful category level at a time.
- Keep one canonical home per rule. Protocols define architectural constraints;
  procedures explain work; ADRs record decisions; lessons preserve evidence.
- Update affected README links when a topic moves. Proposed, accepted, implemented
  and verified are distinct statuses. History is not normative current guidance.

## History without a shared-file conflict on every PR

A PR that changes documentation meaning adds one uniquely named Markdown entry to
`docs/updates/`, normally `YYYY-MM-DD-short-topic-unique-id.md`. Pure formatting
and typo fixes need no entry. Product-only changes belong in release/product
history unless they also alter documented meaning. Do not append routine PRs
straight to UPDATES.md and do not update the updates-directory README per entry.

Each entry states the date, what changed, why, affected documents and related
PR/commit/decision when available. Use links relative to docs/UPDATES.md, its final
home; the fragment is intended for consolidation. No invented PR identifiers.

A single maintainer-controlled consolidation appends entries to the **bottom** of
`docs/UPDATES.md` in date/filename order. Preserve each entry verbatim with its
source filename as a stable marker; skip already recorded filenames. Remove
consumed fragments only in the same reviewed change that appends them. Verify
that the prior UPDATES bytes remain an exact prefix. Pending fragments are part
of the readable history until folded. This procedure is currently manual;
no scheduled job or consolidation script is implemented.

Do not rewrite or reorder old entries. Corrections/reversals append a new entry
identifying the earlier claim. Keep secrets out; necessary privacy/security
redaction is an explicit exception, with a sanitized correction when appropriate.
This log summarizes meaningful documentation changes; Git remains detailed history.
Stable prefixes may help caching but do not guarantee hits. Selective reading
is the main context-saving mechanism.

## Lessons

Record context/date, attempt, observed result, evidence, limitations and practical
implication. Distinguish facts from hypotheses and untested recommendations.
Update an existing topic rather than clone it. Contradictory evidence should
revise the lesson and create a history entry. A lesson does not override a protocol.

## Checks

Check local links, required reading routes, status labels and stale references.
When moving material preserve substantive content and provenance. Archive historical
navigation once during this transition; do not continue the old local-log convention.
