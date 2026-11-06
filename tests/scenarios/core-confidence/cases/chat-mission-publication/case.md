---
id: chat-mission-publication
title: Publish a completed mission from chat after concrete owner confirmation
tier: manual
status: probation
differs_by: state
platforms: [windows, macos]
backends: [openai-compat]
estimate_minutes: 15
---

## Goal

Verify that a chat request selects an existing completed code mission, shows its concrete
publication preview, and returns a real draft PR URL after owner approval (#1952).

## Setup

Use a disposable test repository and a completed repository-bound mission with persisted
mission.patch and mission-base.txt. Record the candidate SHA. Configure the owner's publication
token in the backend environment; do not record it. The base commit must exist on GitHub.

## Steps

1. Ask PPMA to publish that mission. Check the task id, target repository, title/body, base and
   patch hash shown in the Feed; download and inspect the patch. There must be no new PR yet.
2. Cancel. Check that no branch or PR was created and PPMA learns the rejected outcome.
3. Ask again, approve the new concrete card, and repeat the same confirmation request. Check
   that one draft PR exists, its diff matches the preview, and the Feed URL opens that PR.
4. Restart PPMA. Ask about publication; it must discover the recorded URL without republishing.
5. Repeat on another completed task with the token missing. Check that the real token error is
   shown and no successful publication is claimed. Restore the token and request a new preview.
6. With a pending card, change its digest or let it expire. Confirmation must not publish.
7. Retain the originating Commander command id and decision id in the delivery record. Compare
   with a direct owner-API publication: it must say `owner_api`, not claim autonomous causation.
8. Ask PPMA to run review/CI on the draft. Inspect and approve the separate ready-for-review
   action bound to its current SHA. Verify actual required check runs and commit statuses,
   including this repository's `merge-gate`; skipped/absent/pending evidence must not pass.
9. In the disposable repository, arrange a genuine failing check and request a repair on that
   PR. The approved code-enabled mission must receive the current PR head, not main. Inspect
   the new patch, confirm `update_of`, and verify the original PR gains a normal fast-forward
   commit. A competing head change must refuse the stale repair. Check the new head's gates.

## Expected evidence

Candidate SHA, redacted conversation and confirmation card, patch hash, cancellation outcome,
actual PR URL/diff, one-PR count after retry/restart, and the missing-token failure. Fake automated
coverage is in tests/api/test_inbox_delivery.py and test_feed_gui_interactions.py; this live case
requires an owner-controlled disposable repository and is not claimed by offline tests.
The added progression paths have offline coverage in `test_pr_progression.py`,
`test_publication_updates.py`, and `test_repair_checkout.py`; the latter uses real local Git
against a temporary bare remote. They still do not establish a real autonomous model trace.

## Pass when

- [ ] The exact confirmed result produces one draft PR and the Feed reports its actual URL.
- [ ] Cancellation, stale or expired confirmation and missing credentials never appear as a
      successful publication.
- [ ] After a restart, PPMA discovers the recorded URL without republishing.

## Fail when

A model proposal publishes without owner approval, the diff/repository differs from the preview,
a duplicate PR appears, or PPMA claims success while the target returned an error.
