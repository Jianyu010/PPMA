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

## Expected evidence

Candidate SHA, redacted conversation and confirmation card, patch hash, cancellation outcome,
actual PR URL/diff, one-PR count after retry/restart, and the missing-token failure. Fake automated
coverage is in tests/api/test_inbox_delivery.py and test_feed_gui_interactions.py; this live case
requires an owner-controlled disposable repository and is not claimed by offline tests.

## Pass when

The exact confirmed result produces one draft PR, the Feed reports its actual URL, and cancellation,
stale/expired confirmation and missing credentials never appear as successful publication.

## Fail when

A model proposal publishes without owner approval, the diff/repository differs from the preview,
a duplicate PR appears, or PPMA claims success while the target returned an error.
