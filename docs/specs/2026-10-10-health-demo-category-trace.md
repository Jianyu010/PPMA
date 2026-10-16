# Memory categories: beat-by-beat trace of the health demo

> **Historical.** Written for the memory kernel of ADR-0016/0017 (items, identity keys, policies),
> removed with #278 S2. The categories themselves carry over as data the model reads
> (`epistemic-core-v0.md` §7.3).

Date: 2026-10-10. Scope: proposed ADR-0016–0018 against every beat of the
[Route A health demo](../plans/2026-10-09-route-a-health-demo.md) (§4 history import, §6 S1 beats
1–13, §7 S2 beats 1–6) and every §5 manifest event and tool.

This goes one level below the [category walkthrough](2026-10-10-memory-category-validation.md).
That walkthrough tests the abstraction across two domains. This trace runs **each inbound message**
through the pipeline exactly as the ADRs are written: router → interpret → memory ops → surface ops
→ decide. It asks whether the demo's "Shows" claims still follow. It is a paper check, not an
executed demo.

Method: three parallel traces (history + S1 beats 1–7, S1 beats 8–13, S2 + manifest coverage)
produced one block per inbound message with concrete identity keys, then typed findings. Every
finding below was checked against the cited ADR and demo-plan lines. Where a trace was wrong, the
finding is restated or dropped (§5).

## 1. Verdict

**The nine categories hold for the health demo.** No beat needs a new category, and no beat needs
health code in PPMA. Every §5 event either admits a category or is legitimately bookkeeping. Seven
of nine categories are exercised cleanly. `preference` appears only as the disputed meetings rule
(F4). `concept` is unused, as expected in health.

**The demo does not run "exactly as written".** There are 18 confirmed findings, in five groups:

| Group | Findings | Where the fix lives |
|---|---|---|
| A. Intentions have no clear home | F1, F2, F3 | **decision for maintainers** (§3) |
| B. Belief support → command confidence | F5, F6 | ADR clarification |
| C. Evidence that apps must emit | F7, F8, F9, F10, F11 | app events / manifests |
| D. Storyboard overstates | F4, F12, F13, F14, F15 | demo plan wording |
| E. Admission rules need one sentence | F16, F17, F18 | ADR-0017 §3a / spec |

Group A is the only real design question. Everything else is a wording or app-event fix.

## 2. Coverage

| Category | Admitted in the demo as | Example identity key |
|---|---|---|
| `fact` | weight goal (pinned), current weight, measurements, dispatch-inferred vitals | `(user, target_weight, by-2026-12-31)` |
| `preference` | only "meetings outrank workouts", unsourced (F4) | `(user, meeting-vs-workout, scheduling)` |
| `pattern` | morning runs (Mon–Sat, start-time spread), tennis-partner frequency | `(user, run, weekday-morning)` |
| `relation` | tennis partners Alex, Sam, Priya; read for "try Sam or Priya" | `(user, plays_tennis_with, Sam)` |
| `commitment` | meetings from mail, accepted tennis matches | `(user, tennis, sat-1400-alex)` |
| `episode` | sessions, meals, walks, the anomaly episode, replies | `<source occurrence id>` |
| `decision` | user picks Saturday and invitees (S1.10) | `(user, tennis-invite, sat)` |
| `procedure` | guide-seeded playbook (meal → queries; anomaly → ask) | `(diet.meal_logged, consider diet.energy_balance, suite)` |
| `concept` | — | — |

Manifest coverage: every §5 event type feeds a category. Every tool outcome is bookkeeping.
`ui.ask` answers additionally feed `decision`, `preference` or `fact` by their content. No §5
event lands in "none".

## 3. Group A: intentions (decision needed)

The nine categories describe the world and the user: what is, what recurs, what is owed, what was
chosen. Three findings concern **intentions**, meaning a plan someone holds for the future. None of
the three has a stated home:

- **F1 · The user's imported plan** (§4: daily kcal target, run Mon–Sat, strength twice a week).
  The plan is not an episode. It is not a single-id commitment. It is not a preference, and it
  overlaps the observed run pattern. It fits only as pinned `fact`s, and only if it is user-asserted.
  The storyboard never says where it comes from. Beat 3 shows only the goal, so the plan is invisible.
- **F2 · PPMA's own proposals** (tentative evening runs, tennis options; deleted in beat 8).
  They are not a `commitment`: no one owes anything yet. They are not a `decision`: that category
  records the user's choice. ADR-0016 has no delete, but the demo deletes them. The traces agree on
  the clean reading, which no ADR states: **PPMA's proposals are command and surface state, never
  memory items.** `delete_block` acts on app state. The hub tracks the open command ids
  (ADR-0018 §2).
- **F3 · PPMA's recurring duties** (S2 beat 4: "analysis dispatch every 12 sim-hours"; also any
  PPMA-driven pre-workout check). This matches none of the three ADR-0017 §1 timer routes. It is
  not a `procedure`, which is event-triggered. Nothing persists it.

Options:

| | Recommendation | Alternative |
|---|---|---|
| F1 user plans and goals | Keep goals and plan targets as pinned `fact`s. The storyboard imports the plan as a user assertion and shows it in `about_me`. | Add a `goal` category (target, plan). It passes the two-suite test (weight goal; course grade goal). This is a real candidate because goals are what management serves. |
| F2 PPMA proposals | One ADR-0017 §3a sentence: PPMA's own proposals are command and surface state, not memory. | Admit them as `commitment{owner: ppma}`. Rejected: it gives memory a delete-like path and blurs whose obligation it is. |
| F3 recurring duties | Add a fourth timer route, **hub-scheduled action**. A hub may hold a committed recurring or one-shot action intent. When it fires, it enters at decide and recomputes the hub's open work. For the demo, drive pre-workout notices from `calendar.reminder_fired` instead (F10). | Drop the 12 h recurrence from the demo and let `health.set_monitoring{until}` carry the cadence. |

## 4. Groups B–E: confirmed findings

**B. Belief support → command confidence**

- **F5 · ADR-SILENT.** S1 beat 2 uses the run pattern's support (0.62 → 0.91) as the
  `calendar.add_block` confidence, against the 0.7 threshold. ADR-0016 §5 says item confidence is
  belief support, not P(command correct), and ADR-0006 requires calibration. No ADR says how
  support becomes a command's raw score. Demo §3 says the calibrator is fixed.
  *Fix:* ADR-0016 §5 adds one sentence. Decide may use the supporting items' confidence as the raw
  score of a command; the calibration layer maps it, and the identity map is allowed until labels
  exist. The demo copy then reads "confidence 0.62 → suggested" honestly.
- **F6 · RULE-CONFLICT, restated.** The trace said beat 2 has no surface change to ride on.
  It does: an active item with no hub can spawn one (ADR-0018 §4), and new runs are new relevant
  evidence that can bump it. The real defect is in the example spawn formula:
  "salience × confidence × **links to pinned goals**" is zero for a routine unrelated to any goal.
  The morning-run pattern forms before the goal is imported (beat 3), so it could never surface.
  *Fix:* ADR-0018 §4: goal links raise spawn priority but are not a required factor.

**C. Evidence that apps must emit (ADR-0013: apps compute, PPMA connects)**

- **F7 · DOMAIN-LEAK.** S1 beat 5 claims "3rd over-budget meal this week". `diet.meal_logged` carries
  `{meal, items[], kcal_est, photo}` and no budget verdict. The per-meal budget (lunch ≈ 650) is
  world data, not a manifest field. PPMA may count over-budget episodes, but it may not decide that
  a meal is over budget. *Fix:* the diet app adds `over_target: bool` (or `target_kcal`) to
  `diet.meal_logged`.
- **F8 · DOMAIN-LEAK.** S2 beat 6's "All clear" and `set_monitoring{normal}` rest on five quiet days.
  Absence of events is not evidence, and ADR-0018 §5 forbids resolving memory by decay.
  *Fix:* the health app emits a clearing fact (e.g. `health.monitoring_completed{episodes: 0}` when
  its `until` window ends). PPMA's attention retires on its own; PPMA relays the app's conclusion.
- **F9 · ADR-SILENT.** S2 beat 1 holds the notification "until wake time (07:00)". No source for
  wake time exists: §5 carries sleep vitals but no wake time. *Fix:* the storyboard names the
  source. Prefer a `pattern` mined from `health.vitals_recorded{kind: sleep}`, which §4 already
  supplies. The hold itself is a valid attention-only timer.
- **F10 · TIMER.** S2 beat 5's pre-workout notices (block start − 30 min) are a fourth timer kind if
  PPMA owns them (demo §8.2 lists "pre-workout checks"). *Fix:* PPMA sets `reminders[]` on its
  blocks, and the calendar app emits `calendar.reminder_fired`, which already exists in §5. That is
  an ordinary event, so no new route is needed.
- **F11 · ADR-SILENT.** S2's "severity decays" is the hub band projected onto a command, but the
  surface is internal (ADR-0018 §10). *Fix:* adopt the optional additive `ui.notify.severity`
  (demo §5) and state the mapping band high/medium/low → warning/info/info. "Critical" stays
  reserved for the app's own anomaly severity.

**D. Storyboard overstates (change the demo plan, not the ADRs)**

- **F4 · RULE-CONFLICT.** Beat 8's "meetings outrank workouts (pinned rule)": ADR-0017 §3a makes it a
  `preference`, which is pinned only if the user asserted it. The §4 world contains no such
  assertion. *Fix:* import it as a user statement (then the pin is honest), or seed it from the
  guide as learnable and say "learned rule".
- **F12 · STORYBOARD.** Beat 8's "can we do client dinner Thu 7pm?" is a question, not an obligation.
  The demo adds it as a meeting and deletes the Thursday run in the same beat. *Fix:* make the mail
  a confirmation, or add the dinner as tentative and delete the run only once it is confirmed.
- **F13 · STORYBOARD.** S2 beat 1's "watching an unusual heart-rhythm *pattern*": one event is an
  `episode`, not a `pattern`. *Fix:* say "signal" or "episode".
- **F14 · STORYBOARD.** S2 beat 6's "statement resolved and removed from the active view": the
  resolve floor retires the *hub*. The episode item stays until its own TTL (ADR-0018 §5).
  *Fix:* say "attention retired; kept in memory and the ledger".
- **F15 · STORYBOARD.** §8.2 lists "decay ticks", but ADR-0018 §5 decay is lazy and only
  threshold crossings are scheduled. *Fix:* reword to "threshold crossings". Minor: beat 8 says
  `extract` for the ics invite, but ics is parsed deterministically (ADR-0017 §2).

**E. Admission rules need one sentence**

- **F16 · AMBIGUOUS.** An invitation is not relation evidence. The user types "Jordan", who has no
  session history. Nothing stops an implementer from creating `(user, plays_tennis_with, Jordan)`,
  which would inflate the "try Sam or Priya" basis. *Fix:* ADR-0017 §3a: a `relation` needs a
  recorded interaction or a user statement; a plan or invitation is not one.
- **F17 · AMBIGUOUS, found by comparing traces.** For a calendar meeting, one trace writes only a
  `commitment` (the time is its claim data). Another writes a scheduled-time `fact` plus a
  `commitment`. The walkthrough allows "distinct linked claims", but ADR-0017 §3a forbids "the
  same proposition" twice. The two traces read the same rule two ways, so the rule is unclear.
  *Fix:* state that when an event yields a commitment, its time is the commitment's claim data and
  no separate time `fact` is written. A `fact` is used only when no obligation exists (e.g. an
  exam date for someone not taking it).
- **F18 · ADR-SILENT, minor.** Importance can exceed 1.0: 1.0 decayed 8 h, then +0.2 for the ignored
  ask, gives ≈ 1.06. ADR-0018 §9 gives bumps but no range. *Fix:* clamp to [0, 1] in the policy.
  Also, the "+0.2 per ignored ask" bump requires the hubconnector to *report*
  `expired/asked` (ADR-0011 §3). If it stays silent, PPMA records `no_outcome`, which by §8 does not
  bump. The suite's outcome reporter already owes that outcome; the demo should exercise it.

## 5. Trace claims dropped or downgraded

- "No Sunday" and "reminder lead time learned from start-time spread" were filed as homeless. They
  are not. The weekday set and start-time spread are the `pattern`'s claim data. The 15-minute lead
  is ordinary arithmetic at decide time (ADR-0013 §1 allows it). Downgraded to wording: say "lead
  time from your usual start-time spread".
- "Who splits 3 h into two 90-minute matches" was filed as ADR-silent. This is ordinary scheduling
  arithmetic inside decide, or `calendar.find_free_slots` can return sub-slots. Either is fine.
  Not an architecture finding.
- One trace justified an auto `delete_block` by "the app only allows deleting PPMA-owned blocks".
  Auto-execution is decided by confidence against the tool threshold (ADR-0006), not by ownership.
  Reasoning corrected; the outcome stands.

## 6. Next steps

1. Maintainers decide group A: F1 (fact vs `goal`), F2 (one sentence), F3 (hub-scheduled action
   route vs dropping the recurrence).
2. One ADR-clarification PR for F2, F5, F6, F16, F17 and F18 (and F3 if a route is added). These are
   sentence-level, all Proposed ADRs. Then accept ADR-0016–0018.
3. Demo plan PR for F4, F7–F15: storyboard wording plus the two app-event additions
   (`over_target` on `diet.meal_logged`; a monitoring-completed fact from `health`), mirrored in
   `ppma-health-suite`'s manifests.
4. The implementing PR turns the S1 and S2 traces into fake-adapter tests (as required by the
   walkthrough's §"Result and implementation obligations").
