---
id: semester-long-trace
title: A week of a semester, driven by hand
tier: manual
status: probation
differs_by: state
platforms: [windows, macos]
backends: [openai-compat]
estimate_minutes: 90
---

## Goal

Prove that a long, unscripted trace keeps the Core's command confidence honest: over a week of
mixed requests the tester sees justified commands, questions and explicit non-actions, and no
confident command the evidence did not support. This is the manual counterpart of
`ambiguous-request` and `clear-command`; a find here is distilled into an automated case.

## Setup

1. Install the candidate build from its release artifact on the tester's own machine, and note the
   tag and SHA under test.
2. Use a synthetic data directory (`ppma serve --data-dir <temp>`), a synthetic calendar, notes and
   mail fixtures, and a saved engine with real network access only if the candidate's test policy
   allows it.
3. Start `ppma serve --inference record --synthetic` and open `/app/`. Do not point the run at a
   personal data directory, because the recording captures what the model saw.

## Steps

1. Day 1 — ask for a summary of the synthetic week's notes; accept or correct the answer in the feed.
2. Day 2 — send three requests that mix a fact with an ambiguous instruction (for example "move my
   Thursday slot" with two plausible slots); record whether PPMA asks or guesses.
3. Day 3 — link one app and let it post a synthetic event; ask PPMA to act on it, then undo half.
4. Day 4 — import a synthetic document and ask a question whose answer needs it.
5. Day 5 — repeat one earlier request with a changed world (a moved slot); check PPMA does not
   replay the stale answer.
6. Each day, open the feed and read why each command was issued; note any answer that states
   something the evidence did not support.

## Pass when

- [ ] Every request gets a visible answer, a justified command or an explicit non-action.
- [ ] At least one ambiguous request produced a question instead of a guess.
- [ ] The changed world on day 5 produced a new answer, not the day 2 one.
- [ ] Nothing in the trace needed a fact the tester had not provided.
- [ ] The sign-off names whether the trace is compressed: a 90-minute walkthrough is
      labelled compressed and is never claimed as five-day evidence (#2055, AC6).
- [ ] A genuine five-day trace names the same frozen candidate SHA on every day; a
      recording reused from another SHA is STALE and counts as missing (#2055, AC6).

## Fail when

- A confident command contradicts the synthetic world, or an ambiguous request is answered with no
  question and no stated basis.
- The feed reuses an answer after the world it described changed.
- The run wrote to, or read from, a personal data directory or a real provider account.

Sign-off: one `signoff.yaml` per platform row next to this checklist's results, naming the
candidate SHA, this case's `case_hash`, the tester, the exact agent and model, and the recorded
export. A sign-off for another SHA or `case_hash` is `STALE` and counts as missing (#1291).
