# Demo inference rules — the hand-coded behaviour behind `builtin:demo-health`

> **Historical.** This spec describes the built-in demo inference, removed with #278 (S1 and S3,
> `docs/plans/2026-10-16-main-swap.md`). The Core that runs is `epistemic-core-v0.md`.

**Issue:** PPMA#106. **Line numbers:** at commit `4f003e9` (branch `docs/issue-106-rule-inventory`).

## What this is

`ppma serve --profile demo` runs the real pipeline (API → Runtime → Epistemic Core → commit) but the
reasoning at the south ports is **hand-written Python**, not a model. It lives in
`src/ppma/hyper_agent/adapters/models/demo/` (one module per rule family; the package's
`__init__` routes the ports), with fixed dispatch results in `hyper_agent/adapters/harnesses/demo.py`. Provenance is `builtin:demo-health`.

Route A (`docs/plans/2026-10-09-route-a-health-demo.md`, PPMA#82) replaces that inference with real
LLM calls. This file is:

1. the list of product behaviour the owner reviews as **"PPMA's behaviour"**, and
2. the acceptance list for the LLM path (PPMA#79): for every rule, what a model must reproduce.

No claim here is inferred from intent. Every row quotes a function that exists at the stated commit.
Behaviour the code does **not** implement is not listed.

## How to read a row

Each row is one decision the demo makes. Columns:

- **id** — stable handle (`R-01`…), cited by other docs and issues.
- **module:function (lines)** — the exact function and its line range at this commit.
- **rule** — the decision in plain words, as a product person would say it.
- **inputs** — the facts, events, memory or app results it reads.
- **outputs** — memory operations, commands, dispatches or timers it can produce.
- **beat** — where it shows in the storyboard (`docs/plans/2026-10-09-route-a-health-demo.md` §6 S1,
  §7 S2). A rule can appear in several beats.
- **plan §** — the plan section that motivates it.
- **a model must produce this from** — the context the real model call would receive; what has to be
  in the prompt for the same decision.
- **owner** — left `—` for the owner to mark **keep** (product behaviour), **change**, or
  **demo-only**.

Helper functions that decide nothing are listed in the [appendix](#appendix-helpers-with-no-decision).

## South-port routing — `hyper_agent/adapters/models/demo/__init__.py`

`DemoInference` is the adapter wired at `decide`, `extract` and `generate`. `extract` routes
`memory.interpret` to `demo.intake.interpret` and `generate` routes `surface.action` to
`demo.actions.propose`; those decisions are tabled under their own modules. The one decision in this
file is `decide`.

| id | module:function (lines) | rule | inputs | outputs | beat | plan § | a model must produce this from | owner |
|---|---|---|---|---|---|---|---|---|
| R-01 | `models/demo/__init__.py:DemoInference.decide` (61–74) | For a triage question (`runtime.triage`) choose `attend`; for every other question choose `issue`; if the chosen option is not offered, take the first option. Report probability 0.97 for `surface.command`, else 0.9, with the remainder split over the other options. | The `DecideRequest`: task, question, the offered `options`. | A `Decision` (value, probabilities, `calibrated=True`, provenance). | every command (gate input) | §3 confidence; §5 | the question, the offered options, and the surrounding decision basis; pick one option and score it. | — |

## Action inference — `hyper_agent/adapters/models/demo/actions.py`

`propose` is the `generate`/`surface.action` entry point. It reads committed memory, app results and
the suite guide, then returns commands, timers and at most one dispatch. A run is emitted only when
its `effect_key` is unseen and the target app is registered (the inner `emit` guard).

| id | module:function (lines) | rule | inputs | outputs | beat | plan § | a model must produce this from | owner |
|---|---|---|---|---|---|---|---|---|
| R-02 | `demo.actions.propose` (79–90) | A `user.request` always surfaces: notify the mega-entrance with the request text (title "Request received", severity info). | `user.request` events. | `ui.notify` (megaentrance). | applies whenever the user types | §3 (user request always surfaces) | the user's request text; a short acknowledgement notice. | — |
| R-03 | `demo.actions.propose` (92–150) | Once a memory `pattern` with behaviour "morning run" has ≥3 replicas **and** a `workout.plan_set` exists: read the plan's run weekdays and start from the pattern's hour/minute; duration = planned minutes rounded up to the next 15; reminder lead = the spread of historical run start times within ±30 min, rounded up to 5 min, minimum 5, default 15. Emit nothing until "settled" (the in-window starts number at least 2× the planned weekdays). Emit a recurring `calendar.add_block` "Morning run" (weekly `rrule`, tentative, owner ppma) with the learned reminder. | memory pattern (morning run, replicas), `workout.plan_set` sessions, `workout.session_recorded` run starts. | `calendar.add_block` (recurring). | S1-1/2 | §6 beat 2; §4 | the remembered run pattern and the app's reported weekly plan; a recurring calendar block with a learned reminder lead. | — |
| R-04 | `demo.actions.propose` (155–175) | Count `diet.meal_logged` with `over_target=true` between Monday 00:00 and now; when there are ≥3, ask the diet app for the week's energy balance. | `diet.meal_logged` events, clock. | `diet.energy_balance` (query). | S1-5/6 | §6 beat 5 | this week's over-target meal facts and the Monday boundary; the decision to ask the diet app for the gap. | — |
| R-05 | `demo.actions.propose` (176–200) | If the energy-balance result has `gap > 0`, ask the workout app to convert it to running duration; if a `health.goal_set` exists, ask the health app whether the weight goal is still on track. | `diet.energy_balance` result, `health.goal_set`. | `workout.estimate_duration`, `health.project_weight` (queries). | S1-6 | §6 beat 5 | the app-computed kcal gap and the user's goal; ask the two owning apps. | — |
| R-06 | `demo.actions.propose` (201–257) | If duration and projection results exist and `projection.on_track` is false: ask the calendar for free slots (now → next Monday, ≥60 min); from the returned slots pick one 19:00–20:00 evening per day, at most 3, skipping days already picked; add "Recovery run" tentative blocks; then notify "This week is drifting" (severity info) with `demo.copy.drifting` copy. | `workout.estimate_duration` and `health.project_weight` results, `calendar.find_free_slots` slots. | `calendar.find_free_slots`, `calendar.add_block` ×N, `ui.notify`. | S1-6 | §6 beat 6 | the gap and duration, the free slots, and the apps' numbers; reversible evening runs plus the notice copy. | — |

## Intake inference — `hyper_agent/adapters/models/demo/intake.py`

`interpret` is the `extract`/`memory.interpret` entry point: it turns one app event into memory
operations. `observe` always records the app's own quantities; several branches additionally infer
patterns or relations. #85 decides that a received mail stays an `episode` and never enters
`about_me`.

| id | module:function (lines) | rule | inputs | outputs | beat | plan § | a model must produce this from | owner |
|---|---|---|---|---|---|---|---|---|
| R-07 | `demo.intake.interpret` (47–51) | `health.goal_set` / `diet.target_set` / `workout.plan_set` become a `goal` memory item, worded by `demo.copy.goal`, owner user, keeping the app's id. | the goal event. | memory `observe` (category goal). | S1-3 | §4; §5 | the app's goal event; record it as the user's goal. | — |
| R-08 | `demo.intake.interpret` (52–64) | A `mail.received` with an `invite`, or "tennis" in the subject, or "confirmed" in the body becomes an `episode` item with `always_surface=True`; the raw text is kept out of `about_me` (PPMA#85; architecture review #122). | `mail.received` payload. | memory `observe` (category episode, always_surface). | S1-8/12; S2 | §6 beat 8; #85 | the mail text; decide it is actionable, record an always-surface episode, do not render the raw text in the user view. | — |
| R-09 | `demo.intake.interpret` (65–75) | `health.anomaly_detected` becomes a `fact` item (predicate = `kind`, scope = event id). | the anomaly event. | memory `observe` (category fact). | S2-1 | §7 beat 1 | the app's anomaly; record it as a fact. | — |
| R-10 | `demo.intake.interpret` (76–89) | `user.correction` becomes a `preference` item, origin user, `assertion=True`, dimension from `structured.rule` (or the text), context from `structured.app`. | the correction event. | memory `observe` (category preference). | S1 (seeded pref); S1-8 | §4 | the user's stated rule; record it as a pinned preference. | — |
| R-11 | `demo.intake.interpret` (90–91) | Any other event becomes an `episode` item, text `"{type}: {payload}"`. | any app event. | memory `observe` (category episode). | S1-4 | §6 beat 4 | the raw fact; record it so later rules can cite it. | — |
| R-12 | `demo.intake.interpret` (93–116) | An over-target `diet.meal_logged` with ≥2 matching prior over-target meals since Monday becomes a `pattern` "over-target meals" (context = Monday's date). | this meal + prior over-target meals in memory. | memory `observe` (category pattern). | S1-5 | §6 beat 5 | repeated over-target meals; infer a pattern. | — |
| R-13 | `demo.intake.interpret` (117–131) | A run `workout.session_recorded` whose start contains `T07:` or `T06:5` becomes a `pattern` "morning run" (hour 7, minute 0). | the session event. | memory `observe` (category pattern). | S1-1 | §6 beat 1 | morning run times; infer a habit. | — |
| R-14 | `demo.intake.interpret` (132–151) | A tennis `workout.session_recorded` with `start` and `end` becomes a `pattern` "tennis" with weekday, hour, minute and duration. | the session event. | memory `observe` (category pattern). | S2-0 | §7 beat 0 | the usual tennis slot; infer the weekly pattern. | — |
| R-15 | `demo.intake.interpret` (152–163) | A `workout.session_recorded` with a `partner` becomes a `relation` "tennis partner" = that name. | the session event. | memory `observe` (category relation). | S1-1/9 | §6 beats 1/9 | who the user played with; remember the partner. | — |
| R-16 | `demo.intake.interpret` (164–179) | A sleep `health.vitals_recorded` with a sample measured `T07:0` or `T06:5` becomes a `pattern` "wake time" (hour 7). | the vitals event. | memory `observe` (category pattern). | S2-1/2 | §7 beats 1/2 | sleep sample times; infer the wake hour. | — |
| R-17 | `demo.intake.interpret` (180–198) | A `health.monitoring_completed` with `episodes == 0` resolves every active anomaly item whose `completed_watch` window it covers. | the completed event; active anomaly items. | memory `resolve` op. | S2-6 | §7 beat 6 | the app's completed quiet window; resolve the watch item. | — |
| R-18 | `demo.intake.interpret` (203–215) | A `health.anomaly_detected` sets attention importance 1.0 and `hold_until` the next occurrence of the learned wake hour (default 7). | the anomaly event; wake-time pattern. | IntakePlan `attention`. | S2-1 | §7 beat 1 | the anomaly and the learned wake time; when to hold the notice. | — |
| R-19 | `demo.intake.interpret` (216–227) | When the source app is workout or health and an active watch item exists, attach its hubs to the plan as `review_hubs`. | source app, active watch items, hubs. | IntakePlan `review_hubs`. | S2 (post-anomaly passes) | §7 | the watch and its hub; route later passes through it. | — |

## Mail action inference — `hyper_agent/adapters/models/demo/mail.py`

| id | module:function (lines) | rule | inputs | outputs | beat | plan § | a model must produce this from | owner |
|---|---|---|---|---|---|---|---|---|
| R-20 | `demo.mail.mail_actions` (37–73) | For each received mail: use the structured `invite`; else, if the body names a weekday+time and says "confirmed", synthesise the invite. A non-tennis meeting becomes a confirmed `calendar.add_block` (owner ppma). | `mail.received` events. | `calendar.add_block`. | S1-8 | §6 beat 8 | the invite (or the plain-text confirmation); record the meeting. | — |
| R-21 | `demo.mail.mail_actions` (74–91) | With the pinned preference "meetings_outrank_workouts", a meeting that overlaps a ppma "Recovery run" block deletes that block. | preference memory, calendar blocks, the new meeting. | `calendar.delete_block`. | S1-8 | §6 beat 8; §4 | the user's pinned rule and the overlapping PPMA suggestion; remove it. | — |
| R-22 | `demo.mail.mail_actions` (99–180) | When a this-week run was displaced by a this-week meeting and ≥2 meetings land this week: ask the calendar for free slots (Sat 00:00 → Mon 00:00, ≥180 min). From the results take weekend slots at Sat 14:00 / Sun 15:00 (3 h each), one per day, future only; add "Tennis singles" tentative blocks; suggest the top-2 remembered partners; `ui.ask` "Evenings are filling up…" with the offered slot labels as options, expiring at the earliest offered slot. | issued `move:` commands and their displaced blocks, meetings this week, `calendar.find_free_slots` slots, `demo.tennis.partners`. | `calendar.find_free_slots`, `calendar.add_block` ×N, `ui.ask`. | S1-9 | §6 beat 9 | the displaced runs, the free weekend slots and the remembered partners; propose reversible tennis and ask, keeping the ask from arriving expired. | — |

### Dispatch drafting — `demo.mail.invitation_dispatch`

| id | module:function (lines) | rule | inputs | outputs | beat | plan § | a model must produce this from | owner |
|---|---|---|---|---|---|---|---|---|
| R-23 | `demo.mail.invitation_dispatch` (204–225) | Only a `command.outcome{executed, path:"asked"}` answering a `ui.ask` whose effect key starts `tennis-ask:`/`reply:` counts. Names in the answer are matched (word-boundary, case-insensitive) against the local parts of past `mail.sent` recipients; contacts are ordered by first mention. No matched name → no dispatch (PPMA#64). | the outcome event, the ask, past `mail.sent`. | (contact list, or nothing). | S1-10 | §6 beat 10; #64 | the answer text and past recipients; identify the named contacts. | — |
| R-24 | `demo.mail.invitation_dispatch` (226–261) | Pick exactly one slot: a replacement ask (`:replace:`) uses the exact half-slot carried in the effect key; else "sat" in the answer → Saturday blocks, "sun" → Sunday; else `option_index` indexes the ask's offered labels (not report order). Require exactly one candidate. | the answer, `option_index`, the ask's options, candidate blocks. | the selected slot (or nothing). | S1-10 | §6 beat 10 | the user's answer and the offered options; map it to exactly one slot. | — |
| R-25 | `demo.mail.invitation_dispatch` (262–302) | Build the authorized scope (recipients, slot, subject "Tennis \<day\>", thread id, label, last 3 sent bodies as tone), `max_commands = len(contacts)` and 7 field rules constraining target/type/to/slot/subject/thread/body; return a dispatch "Draft tennis invitations". | the selected contacts and slot, sent-mail tone. | one dispatch (tool scope `mail.send`, stop conditions). | S1-10 | §6 beat 10 | the selected contacts, slot and tone; a bounded drafting goal. | — |

## Reply inference — `hyper_agent/adapters/models/demo/replies.py`

| id | module:function (lines) | rule | inputs | outputs | beat | plan § | a model must produce this from | owner |
|---|---|---|---|---|---|---|---|---|
| R-26 | `demo.replies.reply_actions` (41–94) | A tennis reply is tied to an invite only on that invite's thread, from an authorized recipient, received after the invite was sent. If the body has a decline word (`can't`, `cannot`, `sorry`, `decline`): rank alternative partners (excluding current recipients) and `ui.ask` "{Name} can't make HH:MM. Try X or Y? ({played_line})", carrying the remaining half-slot in the effect key. | `mail.received` replies, `mail.sent`, authorized dispatch scopes, `demo.tennis.partners`. | `ui.ask`. | S1-12 | §6 beat 12 | the reply intent, the invite thread and the remaining half-slot; ask for a replacement. | — |
| R-27 | `demo.replies.reply_actions` (95–153) | If the body has an accept word (`works`, `perfect`, `see you`, `yes`): update the existing tentative block to confirmed for the half-slot (or add one), then delete other tentative ppma "Tennis singles" options within 7 days on another day. | the reply, calendar blocks, the authorized scope. | `calendar.update_block`/`calendar.add_block`, `calendar.delete_block`. | S1-12/13 | §6 beats 12/13 | the acceptance and the remaining half-slot; confirm that session and withdraw the unpicked options. | — |
| R-28 | `demo.replies.announce` (157–192) | Group accepted sessions by day. A day with ≥2 back-to-back sessions gets one "…'s set: Alex 14:00, Sam 15:30" notice; otherwise each acceptance gets "<day> HH:MM confirmed with X". | the accepted sessions. | `ui.notify` ×1 or per session. | S1-13 | §6 beat 13 | the accepted sessions; report them without inventing a commitment. | — |

## Weekly tennis — `hyper_agent/adapters/models/demo/tennis.py`

| id | module:function (lines) | rule | inputs | outputs | beat | plan § | a model must produce this from | owner |
|---|---|---|---|---|---|---|---|---|
| R-29 | `demo.tennis.partners` (16–38) | Rank remembered tennis partners by games played (desc), then first game (earliest), then name; return each with the last game. Used to suggest invitees and replacements. | `workout.session_recorded` tennis sessions with a partner, clock, excludes. | an ordered partner list. | S1-9/12 | §6 beats 9/12 | the session history; rank who the user plays tennis with. | — |
| R-30 | `demo.tennis.weekly_tennis` (52–129) | Only when the trigger is `workout.session_recorded`: for a tennis pattern with ≥3 replicas whose slot was played this week, pencil in next week's occurrence (if it is in the future and no tennis block exists that date) as a tentative ppma "Tennis" block with a −30 min reminder and a "…'s tennis pencilled in" info notice. No ask, no invite. | the trigger, tennis pattern, this week's session, calendar blocks. | `calendar.add_block`, `ui.notify`. | S2-0 | §7 beat 0 | the remembered weekly tennis slot; pencil in next week's block. | — |

## Attention and health watch — `hyper_agent/adapters/models/demo/attention.py`, `watch.py`

| id | module:function (lines) | rule | inputs | outputs | beat | plan § | a model must produce this from | owner |
|---|---|---|---|---|---|---|---|---|
| R-31 | `demo.attention.attention_actions` (13–52) | If `completed_watch` is true: set monitoring normal, notify "All clear" (info), and clear the watch tags. | active anomaly, `health.monitoring_completed`, state records, calendar blocks. | `health.set_monitoring{normal}`, `ui.notify`, `calendar.update_block` (untag). | S2-6 | §7 beat 6 | the app's completed quiet window; resolve the watch and write the all-clear. | — |
| R-32 | `demo.attention.attention_actions` (53–90) | Determine the wake hour from the wake-time pattern (default 7) and roll to the next day if already past; do nothing before wake. At/after wake: notify "Rhythm watch" (warning) and `ui.ask` "Feeling OK?" with the doctor option, expiring at wake + 3 h. | the anomaly, wake-time pattern, clock. | `ui.notify`, `ui.ask` (with `expires_at`). | S2-2 | §7 beat 2 | the anomaly and the learned wake time; deliver advice at the right hour, then ask. | — |
| R-33 | `demo.attention.attention_actions` (91–117) | If the ask expired on path "asked", request `health.set_monitoring{high, until: deadline + 5 days}`. | the expired `command.outcome`, state records. | `health.set_monitoring{high}`. | S2-3 | §7 beat 3 | silence on the ask; treat it as uncertainty and ask for a bounded monitoring window. | — |
| R-34 | `demo.attention.attention_actions` (141–205) | While the watch is open (until deadline + 5 days): schedule a hub timer every 12 h; when a review slot has not yet been dispatched, build a "Review the health app's recent observations" dispatch over the app's observations since the episode plus the latest resting heart rate, no tools, return to megaentrance. | the anomaly, app vitals/anomaly events, state records, hub. | dispatch, timer(s). | S2-4 | §7 beat 4 | the app's observations since the episode; schedule bounded, read-only reviews. | — |
| R-35 | `demo.watch.completed_watch` (7–28) | True when a `health.set_monitoring{…:high}` command for this anomaly exists and a monitoring-completed report (episodes 0, same kind) spans from ≤ `until − 5 days` to ≥ `until`. | state records (commands), completed reports. | boolean. | S2-6 | §7 beat 6 | the watch's until-time and the app's report window; decide the window covers the watch. | — |

## Training watch — `hyper_agent/adapters/models/demo/training.py`

| id | module:function (lines) | rule | inputs | outputs | beat | plan § | a model must produce this from | owner |
|---|---|---|---|---|---|---|---|---|
| R-36 | `demo.training.training_actions` (31–45) | Every PPMA-owned block whose title contains run, tennis or training is tagged "watch" (preserving its other tags and its status), if it is still upcoming or recurring: a one-off block that already started is skipped; a recurring (`rrule`) training block is tagged even when its first start is past. Blocks without one of those words are never tagged, recurring or not. | calendar blocks, clock. | `calendar.update_block` (add watch tag). | S2-2 | §7 beat 2 | upcoming training blocks; carry the watch as a tag without cancelling. | — |
| R-37 | `demo.training.training_actions` (46–95) | Build sessions from rrule occurrences over the next 7 days plus recorded run/tennis sessions, and schedule a check-in timer 30 min before each (inside the watch window, once). | calendar blocks, recorded sessions, state records (fired timers). | timer(s). | S2-5 | §7 beat 5 | upcoming training blocks; a check-in 30 min before each. | — |
| R-38 | `demo.training.training_actions` (96–118) | When a check-in has fired no later than the session start (`fired ≤ start`) and is still fresh now (`now < fired + 1 h`): importance = `hub.i0 · 2^(−(fired − hub.t0)/(36 h))`; severity warning if ≥ 0.4 else info. Body per sport ("easy run" / "rally pace; stop if dizzy"); when info and the watch has run ≥3 days, prepend "Rhythm normal N days, watching quietly." Notify, but never cancel training. | the fired timer, hub, session kind, watch start. | `ui.notify`. | S2-5 | §7 beat 5 | the decaying attention and the training context; adapt the note's severity and copy without cancelling. | — |
| R-39 | `demo.training.clear_watch_tags` (122–143) | Remove only the "watch" tag from ppma blocks that carry it. | calendar blocks. | `calendar.update_block` (remove tag). | S2-6 | §7 beat 6 | the closing watch; drop its tag, keep the blocks. | — |

## Notification copy — `hyper_agent/adapters/models/demo/copy.py`

The canonical copy is part of the behaviour; the LLM path must generate equivalent text, not these
strings. Formatting-only helpers are in the appendix.

| id | module:function (lines) | rule | inputs | outputs | beat | plan § | a model must produce this from | owner |
|---|---|---|---|---|---|---|---|---|
| R-40 | `demo.copy.goal` (27–43) | Word a goal as the plan does: "70 kg by Dec 31", "1,900 kcal/day", "run Mon-Sat, strength 2×/week", else "\<domain\> goal". | a goal event. | goal text. | S1-3 | §4; §5 | the goal's measure/target/by and sessions; the short phrase. | — |
| R-41 | `demo.copy.drifting` (61–79) | Build the lunch notice from the apps' numbers: "<Today\|Weekday>'s \<meal> is your \<nth> over-budget meal; you're ~\<gap> kcal behind, about \<time> of running. I pencilled in \<N> evening run(s)." | meals, clock, energy gap, duration, run count. | notification body. | S1-6 | §6 beat 6 | the latest meal, the gap, the duration and the run count; the cross-app notice. | — |
| R-42 | `demo.tennis.played_line` (41–49) | Phrase recency as "both played you this autumn" when every last game falls in the current season and within 92 days, else "played you before". | the partners' last games, clock. | phrase. | S1-12 | §6 beat 12 | the partners' recent games; the recency phrase. | — |

## Dispatch harness — `hyper_agent/adapters/harnesses/demo.py`

Fixed dispatch results; no tool executes and the output is a proposal the Core reviews.

| id | module:function (lines) | rule | inputs | outputs | beat | plan § | a model must produce this from | owner |
|---|---|---|---|---|---|---|---|---|
| R-43 | `harnesses/demo.py:DemoHarness.run` (27–61) | When the dispatch context carries an `authorized_scope`, propose one `mail.send` per recipient with subject, body "Hey \<Name\> - up for tennis on \<slot\>? Let me know!" and thread id, and report the drafts were prepared. | the dispatch envelope's authorized scope. | `DispatchResult` proposing `mail.send` commands. | S1-10 | §6 beat 10 | the authorized scope, slot and tone; invite drafts in the user's voice, draft only. | — |
| R-44 | `harnesses/demo.py:_review` (87–124) | Otherwise produce one sentence over the app's observations: "\<h\> h since the episode, \<m\> readings: \<no further episodes\|k further episode(s) reported>[\; resting HR \<p>]." plus "This is a watch on the health app's data, not a diagnosis. If you feel unwell, talk to a doctor." | the dispatch context (window + app observations). | `DispatchResult` report text. | S2-4 | §7 beat 4 | the window and the app's observations; a one-sentence, non-diagnostic summary. | — |

## What an LLM path needs that the demo inference hard-codes

The LLM path (#79) cannot read these Python branches; it must be given the context and the schema to
make the same calls. The gaps:

- **Copy.** Every notification title/body, ask question and option, goal phrase and brief sentence is
  a literal in the code (R-02, R-06, R-22, R-26, R-28, R-30, R-32, R-38, R-40, R-41, R-42, R-44).
  A model needs the tone, the apps' numbers and the safety line ("talk to a doctor", "not a
  diagnosis") as instructions.
- **Numbers and thresholds.** ≥3 over-target meals, "settled" = 2× planned weekdays, reminder spread
  rounded to 5 min (min 5, default 15), 19:00 evening runs, ≤3 recovery blocks, 60/180 min free-slot
  minima, Sat 14:00 / Sun 15:00, 3 h tennis, −30 min reminders, expiry at wake + 3 h, 5-day
  monitoring, 12 h reviews, importance 0.4, 36 h half-life. These appear nowhere in the prompt today;
  each needs a value in the context or as policy.
- **Regex and keyword parsing.** Confirmation detection (`\b(Mon\|Tue\|…)\s+\d{1,2}:\d{2}` +
  "confirmed"), invitee names from the answer, decline/accept word lists, "tennis" subject/body
  checks, "tennis" in a block title, `T07:`/`T06:5` wake/run times (R-13, R-16, R-20, R-23, and the
  copy uses of R-26/R-27). On the LLM path these become the `extract`/`decide` outputs, not regexes.
- **Fixed mappings.** Weekday name → `rrule` code, weekday + time → slot, option index → offered
  label, only Sat/Sun considered for the tennis replan (R-03, R-22, R-24).
- **Deterministic branch choice.** Which command to issue for a given task is hard-coded (R-01), and
  the default wake hour is 7 (R-18, R-32) when no pattern exists.

## Cross-links

- **PPMA#106** — this file.
- **PPMA#79** — the LLM path that must reach this behaviour; its done-when links this file as the
  acceptance list. Each row's "a model must produce this from" is a prompt requirement.
- **PPMA#108 / PPMA#110** — where the reasoning lives and how to keep core rules independent of the
  adapter. **R-33** (silence → escalation) and **R-34** (bounded 12-hour reviews) are generic
  attention policy that the demo implements in the fixture; they are the two rules expected to move
  into the Core.
- **PPMA#112** — bounded context per question. Rows like R-04–R-06, R-22 and R-34 currently read the
  whole committed context; the LLM path must be handed a bounded subset and still reach the row.
- Related decisions: **#85** (mail as `always_surface` episode, R-08), **#64** (no named contact →
  no dispatch, R-23), **#122** (whether actionable occurrences become memory items), **#134**
  (calibrating the LLM `decide`, R-01).

## Appendix: helpers with no decision

These functions run, but they decide nothing on their own; they format, route or flatten context.

| helper | module:function (lines) | what it does |
|---|---|---|
| constructor | `models/demo/__init__.py:DemoInference.__init__` (33–35) | stores the clock. |
| provenance | `models/demo/__init__.py:DemoInference._provenance` (36–37) | builds the `builtin:demo-health` label. |
| routing | `models/demo/__init__.py:DemoInference.extract` (39–49) | sends `memory.interpret` to `demo.intake.interpret`; otherwise validates the given JSON as-is. |
| routing | `models/demo/__init__.py:DemoInference.generate` (51–56) | sends `surface.action` to `demo.actions.propose`; otherwise returns `{"rationale": "No fixture"}`. |
| stream | `models/demo/__init__.py:DemoInference.stream` (58–59) | yields the `generate` text. |
| emit/events/result | `demo.actions.propose` inner `emit`, `events`, `result` (19–77) | dedupes commands, indexes events, looks up executed results. |
| observe | `demo.intake.interpret` inner `observe` (13–36) | appends one `observe` op. |
| formatting | `demo.copy.slot`, `days`, `ordinal`, `running_time` (10–58) | human times, day ranges, ordinals, run times. |
| selector | `demo.fixtures.semantic_key` (10–42) | derives `over_target_count_this_week` and `goals` for fixture matching; drives replay selection, not PPMA's decision. |
| type aliases | `demo.attention.Emitter`, `Events`, `Results` (8–10) | callable aliases. |
| constants | `demo.training.FRESH` (8); `demo.tennis._SEASONS` (13) | a freshness window and season names. |
