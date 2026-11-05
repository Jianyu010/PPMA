---
id: education-cross-app-week
title: A week of changed deadlines, notes and reviews lands a conflict-free plan
tier: manual
status: probation
differs_by: state
platforms: [windows, macos]
backends: [openai-compat]
estimate_minutes: 120
---

## Goal

Prove that a week of realistic education churn across linked synthetic apps — a moved
deadline in the calendar, new lecture notes, a review comment on an assignment — ends in one
confirmed, conflict-free plan (#2055, `education-cross-app-week`, method M + R). The week's
changes arrive as real app events on disposable accounts where a connector supports them;
where a real provider round trip is not yet wired, the tester records the event by hand and
the receipt stays BLOCKED rather than PASS. Compressed runs are labelled compressed (AC6).

## Setup

1. Install the candidate build from its release artifact and note the tag and SHA under
   test; a synthetic data directory (`ppma serve --data-dir <temp>`) and a pinned
   `openai-compat` model, so nothing touches a personal profile.
2. Link three synthetic apps: a calendar, a notes store and a code/review store, each with
   its disposable fixture account. Note for each whether its events arrived over a real
   provider round trip (method R) or were recorded by hand (the receipt stays BLOCKED).
3. Seed one course week: three deadlines, two note sets and one assignment under review.

## Steps

1. Day 1 — confirm the seeded week renders as one plan; each step names its source app.
2. Day 2 — move one deadline in the calendar app itself. Confirm PPMA sees the move, names
   the conflict it creates with the original plan, and proposes a resolution.
3. Day 3 — add lecture notes covering the moved deadline. Confirm the next plan cites the
   new notes and keeps the moved deadline, not the stale one.
4. Day 4 — land a review comment on the assignment. Confirm PPMA asks before acting on it,
   and a confirmed action produces one effect with one visible outcome.
5. Day 5 — accept the final plan. Confirm it is conflict-free against every changed fact,
   and that each accepted effect happened exactly once across the week's retries.
6. Each day, correct one PPMA inference out loud; the correction must govern the next day's
   answers. Record every bug found, and distil each into an automated case before sign-off.

## Pass when

- [ ] Every day's change is visible the same day, and each plan step names its source app.
- [ ] The moved deadline produced a named conflict and a resolution, never a silent stale plan.
- [ ] The review comment was asked about before acting, and its confirmed effect happened exactly once.
- [ ] The accepted final plan is conflict-free against all five days' changed facts.
- [ ] Each correction governed the next day's answers, and every bug found is distilled into an automated case.

## Fail when

- A change was missed, a stale fact survived into the final plan, or an effect fired twice.
- PPMA acted on the review comment without asking, or asked again after a dismissal.
- A bug found in the week was not recorded and distilled before sign-off.

Sign-off: one `signoff.yaml` per platform row next to this checklist's results, naming the
candidate SHA, this case's `case_hash`, the tester, the OS build, the exact agent and model,
and the recorded export. The sign-off must state which events arrived over a real provider
round trip and which were recorded by hand, and whether the week was compressed; a hand-
recorded event or a compressed run is labelled as such, never claimed as provider evidence
or elapsed-day evidence (#2055, AC6). A sign-off for another SHA or `case_hash` is `STALE`
and counts as missing.
