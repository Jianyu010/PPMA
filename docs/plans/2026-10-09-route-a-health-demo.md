# Route A health demo: plan (draft for discussion)

Status: **draft**, 2026-10-09, revised for ADR-0012–0014. Deliverable: an end-to-end demo video by **Fri 2026-10-16**.
Context: management backed the PPMA concept and the "memory-based proactive workflow instead of
session-based prompting" framing, and asked for a **health bundle** (not education) as the first
Route A demo. The committee can test it on themselves.

## 1. What the video must prove

Three claims. Every beat should support at least one, and the cut list (§9) drops beats that don't.

1. **No sessions.** Nobody prompts PPMA. Each PPMA action traces to an *event* (an app reported
   something) or a *timer* (PPMA's own clock). The only things the user types are an answer in a
   PPMA-initiated card and a few names.
2. **Memory, not context windows.** Decisions cite things PPMA *learned* from history ("you run
   Mon–Sat 07:00", "3rd over-budget meal this week", "you play tennis with Alex"). Every card has a
   **Why?** that opens `explain` (already in the contract) and shows the basis.
3. **One core, many apps, consent where it matters.** Five apps act as sensors and actuators. PPMA
   coordinates across them. Reversible actions on PPMA's own blocks run automatically; anything that
   leaves the user's world (sending a message) waits for an explicit tap (execution policy,
   ADR-0006).

Honesty line (on screen at the start): *"Devices and inboxes are simulated. Every decision you see
is made live by PPMA."* The director (§3) only plays the world. It never tells PPMA what to do
(invariant 1).

## 2. Architecture of the demo

```
 MacBook (recording)                                   HP laptop (server)
 ┌──────────────────────────────┐                      ┌──────────────────────────────────┐
 │ Mega-entrance (unified UI)   │                      │ ppma serve --profile demo        │
 │  └ megaentrance app          │◄── SSE /stream ──────│  API → Runtime → Epistemic Core  │
 │     renders ui.notify/ask/   │─── POST /messages ──►│   Deliberation + playbook memory │
 │     deliver_brief, Why?      │                      │  adapters: deepseek, qwen-vl,    │
 │ Health suite web app         │                      │   replay cassettes, claude-code  │
 │  calendar · diet · workout · │◄── SSE ─────────────│   harness, demo clock            │
 │  health · mail  (5 app ids)  │─── POST ───────────►│  /_demo/* (clock, reset, ledger) │
 │ PPMA Live panel (right half) │◄── /_demo/ledger ────│                                  │
 └──────────────────────────────┘                      │ director (scenario runner, CLI)  │
                                                       └──────────────────────────────────┘
```

- **PPMA** (this repo) runs a new `demo` profile: real Runtime, Core, commit, lanes, silence and
  explain, plus real model adapters and a controllable clock.
- **Apps** (new suite repo `ppma-health-suite`, per ADR-0012) are *five separate contract clients*:
  `calendar`, `diet`, `workout`, `health`, `mail`. Each one registers a manifest, emits events,
  applies execution policy and reports `command.outcome`. Apps are the domain specialists: they
  compute kcal, pace, projections and free slots (ADR-0013). One web project can host all five UIs.
- **Mega-entrance** (in the suite) is the optional unified UI: a **shell** (`shell/`, not an app)
  that places each app's own card, plus the **`megaentrance` app**, which renders PPMA's `ui.*`
  commands from its own stream as notification, question and brief cards with **Why?** (suite
  ARCHITECTURE.md §10). No app knows another exists (ADR-0012); every app also works standalone.
  The shell is not connected to PPMA; which app PPMA targets is its own playbook decision.
  Orbit integration is postponed until after the demo.
- **Director** replays mock history, fires scripted world events (photo upload, emails, replies,
  heart readings) and advances the **demo clock** on a keypress, so the presenter controls pacing.
- **PPMA Live panel** shows events flowing in and decisions and commands going out, with confidence
  and auto/asked, plus the `about_me` memory view. It's the right half of the video. It makes the
  architecture visible: *events in, commands out, memory in the middle*.

### Why our own apps, not bridges to commercial ones

Bridging real apps (薄荷健康, Apple Health/Activity, a real calendar and mailbox) is not a one-week
job. Most consumer apps have no write API. HealthKit is reachable only from a native iOS app with
entitlements. Every bridge brings its own auth, rate limits and review processes. Rudimentary apps
we own are faster, and they are also the start of the planned app suite:

- **Web apps, not native.** One small web project (React + a thin Python or Node backend) runs in a
  browser, sized like a phone. No App Store, no Xcode, no devices.
- **Each app is small**: a page of state (a list of meals, a week grid, a chart), a manifest, an
  SSE listener that executes commands, and a POST for events. That's a few hundred lines each, the
  kind of code coding agents write well from a clear spec. The human work is reviewing UX and
  copy, not writing React.
- **Real devices later, same contract.** When a watch or phone integration exists, it emits the
  same `workout.session_recorded` / `health.vitals_recorded` events. PPMA doesn't change. That's
  the claim the video makes.

## 3. Who decides what (ADR-0013)

Apps compute domain quantities and PPMA manages. Numbers on screen come from apps, either as facts
in events or as query tools (`effect: none`, answer in `command.outcome.result`). In the demo these
are simple arithmetic mocks inside the apps.

| Concern | Owner | How |
|---|---|---|
| Meal photo → items + kcal | diet | `diet.meal_logged{kcal_est, photo}`; Qwen-VL or a canned estimate |
| kcal burned, pace, HR of a session | workout | facts in `workout.session_recorded` |
| "≈3 h of running at your pace" | workout | `workout.estimate_duration` |
| Intake vs target | diet | `diet.energy_balance` |
| Weight projection | health | `health.project_weight` |
| Free slots, conflicts | calendar | `calendar.find_free_slots` |
| Heart-rhythm anomaly | health | `health.anomaly_detected{severity}` |
| Running pattern, tennis partners, meeting > workout rule | PPMA | beliefs in memory, confidence from evidence |
| Which app to poke, when | PPMA | playbook memory, seeded from the suite guide |
| Importance, decay, when to notify | PPMA | attention (§7) |
| Meeting time and reply intent from mail text | PPMA | `extract` (DeepSeek, JSON) |
| Notification copy, the "Why?" sentence | PPMA | `generate` (DeepSeek) |
| What the photo shows beyond kcal (optional) | PPMA | lazy `perceive` (Qwen-VL) |
| Invite drafts in the user's voice | dispatch | `Harness` |
| Deep vitals analysis (S2) | dispatch | `Harness`, Claude Code on a stronger model |

Every model call goes through a **record/replay wrapper** (cassettes). We rehearse live, then
record final takes in replay mode, so a flaky API call can't ruin take 7.

Confidence comes from evidence in memory: pattern support (runs on 34 of 36 mornings gives a Beta
posterior ≈ 0.92) and outcome history. Each candidate command is scored by `decide` over its
supporting items; the calibration layer maps that score to the command's confidence. The demo uses
identity calibration (the score passes through unchanged). Model self-reports are `calibrated=False`.
The Calibrator is fixed; learning it needs many outcome labels, which a demo doesn't have. Say so
if asked.

## 4. Persona and mock data (the "world")

- **User:** 80.0 kg on Sep 1. Today is 78.4 kg, behind trend. Lunch ≈ 650 kcal.
- **Goals** (reported by the apps that own the domain, held in PPMA): `health.goal_set` → **70 kg
  by Dec 31**; `diet.target_set` → 1,900 kcal/day; `workout.plan_set` → run Mon–Sat, strength twice
  a week.
- **Preferences:** during import the user states *"meetings outrank workouts"* (a pinned preference).
- **Workout history, 6 weeks:** runs Mon–Sat starting 07:00–07:08 for 45–55 min, about 10 km/h,
  **never on Sunday**. Five tennis singles sessions (with Alex ×3, Sam ×1, Priya ×1). Daily steps.
- **Diet history:** 3–4 logs a day, mostly on plan. Two over-budget meals earlier *this* week.
- **Vitals:** daily weight, resting HR 60–66, sleep, HR samples.
- **Calendar:** workday meetings 09:00–18:00. The user has **never** entered the runs.
- **Mail:** a few past messages the user wrote to friends (tone samples for drafting).
- **Contacts:** Alex, Jordan, Sam, Priya (tennis), plus colleagues.

One generator script (seeded) writes all of this as contract `Message`s, so "import history" is the
same `POST /messages` path as live traffic.

## 5. Manifests (app-namespaced, no contract change needed)

Query tools are `effect: none` (always auto-executed).

| App | Emits (events) | Tools (commands) — effect / default threshold |
|---|---|---|
| `workout` | `workout.session_recorded {kind, start, end, distance?, pace?, avg_hr?, kcal_burned, partner?}`, `workout.plan_set {sessions[]}` | `workout.estimate_duration {kcal, kind} → {minutes}` none |
| `diet` | `diet.meal_logged {meal, items[], kcal_est, over_target, photo}` (resource `diet://photo/{id}`), `diet.target_set {kcal_per_day}` | `diet.energy_balance {from, to} → {intake, target, gap}` none · `diet.annotate_meal` update / 0.6 |
| `health` | `health.vitals_recorded {kind, values[]}`, `health.weight_recorded`, `health.anomaly_detected {kind, severity, episodes[]}`, `health.monitoring_completed {kind, from, to, episodes}`, `health.goal_set {goal_id, measure, target, by}` | `health.project_weight {goal_kg, by} → {eta}` none · `health.set_monitoring {level, until}` update / 0.7 |
| `calendar` | `calendar.event_added/updated/removed`, `calendar.reminder_fired` | `calendar.find_free_slots {from, to, min_minutes} → {slots[]}` none · `calendar.add_block` create / 0.7 · `calendar.update_block` update / 0.7 · `calendar.delete_block` delete / 0.8 (PPMA-owned blocks only) |
| `mail` | `mail.received {from, subject, body, thread_id, invite?}`, `mail.sent` | `mail.send` external / **requires_confirmation** |
| `megaentrance` | — | standard `ui.notify`, `ui.ask`, `ui.deliver_brief` |

Recurring blocks and reminders are fields of `calendar.add_block` (`rrule`, `reminders[]`,
`status: tentative|confirmed`, `tags[]`, `owner: ppma`).

**One additive contract change (optional):** `ui.notify.severity: info|warning|critical = info`.
Scenario 2 needs visibly decreasing severity. PPMA maps its attention bands: high → `warning`,
medium/low → `info`; `critical` is reserved for the app's own anomaly severity. The change is
non-breaking (§6 rules). It needs a CHANGELOG entry, a `docs/contract.md` update and
`make contracts`. Without it, severity goes into an app tool (`health.warn`), which is worse because
every app would want it.

## 6. Scenario 1: one photo starts a chain

Sim clock on screen. *Italics* are on-screen copy drafts; the final wording is a UI task.

| # | World (director) | PPMA (decision → commands) | Shows |
|---|---|---|---|
| 1 | Import 6 weeks of history, replayed fast (about 30 s) | Memory statements appear live: *runs Mon–Sat ~07:00 (inferred)*, *plays tennis, usually with Alex* | memory forms from events |
| 2 | (same replay) | After 2 weeks of history the pattern's support feeds `decide`; the resulting command confidence is 0.62, below the 0.7 threshold, so the calendar shows **"Suggested: Morning run"** (asked). After 4 weeks it's 0.91, so the block is **auto-added**: Mon–Sat 07:00–08:00, reminder 06:45 (lead time from your usual start-time spread); **no Sunday** is part of the pattern | calibration and execution policy in action |
| 3 | Apps report the goals: `health.goal_set` 70 kg by Dec 31, `diet.target_set` 1,900 kcal/day, `workout.plan_set` run Mon–Sat + strength 2×/week | `about_me`: *70 kg by Dec 31 · 1,900 kcal/day · run Mon–Sat, strength 2×/week (from the apps)* | goals held in PPMA |
| 4 | Tue 07:35 `workout.session_recorded` walk 30 min; `health.weight_recorded` 78.4 kg | UPDATE_STATE only, no command | most events are quiet |
| 5 | Tue 12:40 user snaps lunch in **diet**: double burger, fries, shake | Diet app estimates ≈ 1,650 kcal (`kcal_est`, `over_target`, photo ref). PPMA counts over-target meals: this is the 3rd this week; asks `diet.energy_balance`, `workout.estimate_duration`, `health.project_weight` → gap ≈ 2,300 kcal ≈ 3 h running, 70 kg in mid-Feb instead of Dec 31 | the trigger is a photo, not a prompt; apps compute, PPMA connects |
| 6 | — | `calendar.add_block` ×3 tentative runs Tue/Wed/Thu 19:00–20:00 + reminders (auto) · `ui.notify` → mega-entrance: *"This week is drifting. Today's lunch is your 3rd over-budget meal; you're ~2,300 kcal behind, about 3 h of running. I pencilled in 3 evening runs."* [View calendar] [Why?] | the chain across 3 apps |
| 7 | Presenter opens calendar | Tentative evening runs, tagged "added by PPMA" | — |
| 8 | Tue 15:10 two `mail.received`: "Q4 planning Wed 18:30–20:00" (ics) and "Client dinner confirmed, Thu 19:00" (plain text) | the ics is parsed deterministically; `extract` reads the plain text → `calendar.add_block` meetings · `calendar.delete_block` Wed/Thu runs (own, reversible, auto) · re-plan: gap still about 1,550 kcal; `calendar.find_free_slots` → only the weekend is free | your rule: meetings outrank workouts |
| 9 | — | `calendar.add_block` 2 tentative tennis options (Sat 14:00–17:00, Sun 15:00–18:00 *"your usual rest day"*) · `ui.ask`: *"Evenings are filling up. Swap the lost runs for 3 h of tennis singles? Pick a slot and who to invite."* (suggested: Alex, Sam) | memory of tennis partners |
| 10 | User picks Sat, types "Alex, Jordan", taps **Invite** | `command.outcome{executed, asked, result}` → DISPATCH "draft invites in the user's voice" (tone samples as context, scope: these two contacts, these slots) → Gate checks recipients ⊆ named, slot matches → `mail.send` ×2 (`requires_confirmation`) | agents propose; consent before anything external |
| 11 | The mail app shows both drafts as confirmations; user taps **Send** | outcomes executed/asked | — |
| 12 | Replies: Alex "2pm works!", Jordan "can't this weekend" | `extract` intents → `calendar.update_block` 14:00–15:30 confirmed with Alex · `ui.notify` *"Sat 14:00 confirmed with Alex"* · `ui.ask` *"Jordan can't make 15:30. Try Sam or Priya? (both played you this autumn)"* | correlation across a thread of events |
| 13 | User taps Sam → draft → Send → Sam accepts | confirmed: *"Saturday's set: Alex 14:00, Sam 15:30"* | loop closes |

The 3 h block is two 90-minute singles matches (first-named opponent at 14:00, second at 15:30).
That makes "confirmed with X / declined, try Y" natural.

## 7. Scenario 2: no explicit input at all

| # | World | PPMA | Shows |
|---|---|---|---|
| 1 | Thu 02:14 `health.anomaly_detected`: the health app flags irregular-rhythm episodes during sleep | importance := 1.0 · memory: *watching an unusual heart-rhythm signal since Thu* · **holds the notification until 07:00**, the user's usual wake time (a sleep pattern mined from `health.vitals_recorded{kind: sleep}`), because it isn't critical enough to wake the user | judgement about *when* |
| 2 | 07:00 | `ui.notify` severity warning + `ui.ask` *"Feeling OK? [I'm fine] [Log symptoms] [Talk to a doctor]"*, expires 10:00 · `calendar.update_block` all upcoming training tagged **⚠ watch** (not cancelled) | risk carried in memory |
| 3 | User ignores it | 10:00 outcome `expired/asked` = **ignored** (ADR-0011): PPMA can't confirm the user is fine, so importance goes up | silence is a signal |
| 4 | — | `health.set_monitoring{high, 72h}` (auto) · a hub action timer (ADR-0019) fires every 12 sim-hours → DISPATCH analysis on Claude Code with the stronger model → `ui.deliver_brief` to health: *"6 h of high-res data: no further episodes; resting HR 63."* | stronger agents bounded and scheduled |
| 5 | PPMA set `reminders[]` on its blocks; `calendar.reminder_fired` at block start − 30 min | Fri 06:30 run: *warning*, "consider an easy run". Sat 13:30 tennis: *info*, "rally pace; stop if dizzy". Mon 06:30: *info*, "rhythm normal 4 days, watching quietly" | severity decays with time without anomaly |
| 6 | Wed: the health app reports `health.monitoring_completed{episodes: 0}` for the 5 days since the anomaly | the app's fact resolves the anomaly item (evidence, not decay); the hub, already below the attention floor, retires (all kept in the ledger) · `health.set_monitoring{normal}` · ⚠ tags removed · `ui.notify` *"All clear. Monitoring back to normal."* | the all-clear comes from app evidence; decay only quiets attention |

Importance model: decays with a 36 sim-hour half-life, +0.3 on a new episode, +0.2 on an ignored
ask. Bands: high ≥ 0.7, medium ≥ 0.4, low ≥ 0.15, resolve < 0.15. Medical copy always offers
"talk to a doctor" and never diagnoses.

## 8. Build list

### PPMA (this repo)

0. **Rename job → dispatch** (ADR-0014). Lands first, before the first contracts release.
1. **Demo clock + virtual sleep.** Every component already takes `clock`. Add a shared `DemoClock`
   with a `sleep` that wakes when sim time passes, so expiry and scheduled timers follow the sim.
   Controlled via `/_demo/clock` (demo profile only, outside the contract).
2. **Scheduler.** A general `TimerTrigger` scheduling (wake-time delivery, threshold crossings, hub
   action timers) next to the existing command-expiry timers.
3. **Memory and playbook** (ADR-0013, ADR-0016–0019). Memory items and hubs, categories (including
   the new `goal` category), the surface, and the intake/action split. Load the suite guide from
   config into learnable beliefs with provenance; scan manifests for apps the guide doesn't cover.
   Pattern beliefs with evidence-based confidence. Importance and decay (§7). Record missing
   evidence. No domain code.
4. **Adapters** (optional extras, invariant 5): `models/deepseek.py` (generate + extract, JSON
   mode, OpenAI-compatible API), `models/qwen_vl.py` (`perceive`, lazy, optional),
   `models/replay.py` (record/replay cassettes), `harnesses/claude_code.py` (runs `claude -p`
   headless in the dispatch workspace).
5. **`demo` profile** in `bootstrap`, plus `/_demo/reset`, `/_demo/ledger` (tail for the Live
   panel) and `/_demo/clock`.
6. Optional: `ui.notify.severity` (§5).

All of it has fake-adapter tests. `make check` stays green, and live calls are marked
`@pytest.mark.live`.

### `ppma-health-suite` repo (new)

1. Five contract clients plus app state, manifests, execution policy and outcome reporting.
   Each app owns its domain computation and query tools (simple mocks; diet photo via Qwen-VL or
   canned).
2. UI: calendar (week view with PPMA-tentative styling), diet (photo log plus the day's kcal ring),
   workout (activity rings), health (HR/weight charts), mail (inbox/outbox).
3. Mega-entrance: the shell (`shell/`) placing app cards from `shell/suite.json`, and the
   `megaentrance` app's feed of notification, question and brief cards (options and free text),
   **Why?** → `explain`. The invite drafts with **Send** are the mail app's confirmations.
4. Director: scenario YAML (`beats: [{at, emit[], advance_clock}]`), keypress stepping, reset.
5. Mock-data generator (§4), seeded.
6. PPMA Live panel.
7. `guide/`: the suite guide (data), describing how the five apps relate. It seeds PPMA's playbook.

## 9. Schedule and cut list

| Day | PPMA | suite repo | Gate at end of day |
|---|---|---|---|
| Fri 10-09 / weekend | answer §10; freeze manifests (§5) and copy | data generator; UI skeleton | storyboard agreed |
| Mon 10-12 | clock, scheduler, demo profile, DeepSeek + replay adapters | 5 clients connected over SSE; director skeleton | S1 beats 1–2 end to end (runs appear in calendar) |
| Tue 10-13 | playbook + guide loading, pattern beliefs | diet photo flow, query tools, guide; mega-entrance feed | S1 beats 5–7 |
| Wed 10-14 | mail extract, re-plan, drafting dispatch, reply handling | mail UI, draft/send card, Live panel | S1 complete |
| Thu 10-15 | importance, silence path, analysis dispatch | health charts, severity styling | S2 complete; dry runs; record takes in replay mode |
| Fri 10-16 | buffer | — | edit, voice-over, deliver |

Four workstreams (PPMA core, adapters, apps UI, director/data) map well onto separate agents
(Claude Code / Codex / opencode), each with a human owner. Freezing the manifests and the scenario
YAML on day 0 is what lets them run in parallel.

**Cut order if late** (last cut first): weekly digest/extras → S2 beat 4 analysis dispatch (keep the
monitoring command) → S1 beats 12–13 (end on "invites sent") → calibration progression in S1 beat 2
(auto-add straight away). **Never cut:** S1 beats 5–7, S2 beats 1–3, 5–6, and **Why?**

## 10. Open questions (need answers before Monday)

1. ~~Orbit's extension surface~~ **Answered (2026-10-10):** Orbit has no external push surface
   without changes on its side; integration is postponed until after the demo. The demo uses the
   suite's mega-entrance.
2. ~~Vision model~~ **Answered:** the csi gateway's Qwen3.8-Max, Qwen3.8-Flash and Qwen3.7-Plus
   accept images (test image, 2026-10-09). Confirm on the demo meal photos. Used by the diet app
   for its estimate, and optionally by PPMA's lazy `perceive`.
3. ~~Domain module location~~ **Answered:** no domain modules in PPMA (ADR-0013).
4. ~~Language~~ **Answered:** English first. UI strings live in per-language label catalogs written
   natively, so Chinese is a catalog swap, not a translation pass (suite ARCHITECTURE.md §10).
5. **Contract change:** accept `ui.notify.severity` (additive) for this demo?
