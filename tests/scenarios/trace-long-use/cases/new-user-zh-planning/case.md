---
id: new-user-zh-planning
title: A new user plans a course in Chinese, without docs
tier: manual
status: probation
differs_by: wording
platforms: [windows, macos]
backends: [openai-compat]
estimate_minutes: 90
---

## Goal

Prove that a fresh user, on a fresh candidate build, in 简体中文, can plan one course week
end to end without reading documentation: import the course materials, ask questions, accept
or correct PPMA's plan, and survive an interruption. Every place the tester got stuck is a
recorded finding; a finding that is a defect is distilled into an automated case (#2055,
`new-user-zh-planning`, extends #1291's exploratory planning/education sign-off).

## Setup

1. Install the candidate build from its release artifact and note the tag and SHA under
   test; switch the UI to 简体中文 before anything else.
2. Prepare synthetic course fixtures (a syllabus export, a reading list, a deadline table)
   in a scratch directory; no real student data.
3. Use a synthetic data directory (`ppma serve --data-dir <temp>`) and a pinned
   `openai-compat` model, so nothing touches a personal profile or a real account.
4. The tester must not have read PPMA's docs for this flow; note what they did read.

## Steps

1. First run — launch the app cold. Note every screen the tester hesitates on, and every
   label they misread, in Chinese.
2. Import — import the three course fixtures through the GUI import. Confirm the jobs reach
   Done and the tester can find the imported material again without help.
3. Plan — ask, in Chinese, for a plan for the course week. Read the plan aloud: every step
   must name its source (which fixture it came from). Correct one step in Chinese and ask
   again; the correction must govern the new answer.
4. Interrupt — mid-planning, send one unrelated request in Chinese, then return to the plan.
   Confirm the plan's pending work is still there and the interruption did not lose either thread.
5. Act — accept one plan step that produces a real effect on a linked synthetic app, and
   confirm the effect and its outcome are visible in the feed, in Chinese.
6. Distil — for every stuck place from step 1 and any mislabel found, write one finding;
   for any defect found, file it and note the automated case that will stand in for it.

## Pass when

- [ ] The whole flow runs in 简体中文 with no English string the tester had to route around.
- [ ] The imported fixtures are findable again, and the plan's steps each name their source.
- [ ] A Chinese correction governs the next answer, and the interrupted plan survives both threads.
- [ ] One accepted step produces a visible effect and outcome in the feed.
- [ ] Every stuck place is a recorded finding, and every defect found names its distilled automated case.

## Fail when

- The tester needed the docs to finish any of steps 2–5, or a label misled them in either language.
- An import, correction, interruption or effect was lost, duplicated or answered in the wrong language.
- A defect found in the run was not recorded and distilled before sign-off.

Sign-off: one `signoff.yaml` per platform row next to this checklist's results, naming the
candidate SHA, this case's `case_hash`, the tester, the OS build, the exact agent and model,
and the recorded export. The sign-off must state whether the walkthrough was compressed; a
compressed 90-minute run is labelled compressed and is never claimed as five-day evidence
(#2055, AC6). A sign-off for another SHA or `case_hash` is `STALE` and counts as missing.
