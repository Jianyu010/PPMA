# Route A health demo: plan (draft for discussion)

Status: **draft**, 2026-10-09. Deliverable: an end-to-end demo video by **Fri 2026-10-16**.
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
 │ Orbit (hub)                  │                      │ ppma serve --profile demo        │
 │  └ orbit bridge  (app=orbit) │◄── SSE /stream ──────│  API → Runtime → Epistemic Core  │
 │     renders ui.notify/ask/   │─── POST /messages ──►│   Deliberation + health domain   │
 │     deliver_brief, Why?      │                      │  adapters: deepseek, vision,     │
 │ Health suite web app         │                      │   replay cassettes, claude-code  │
 │  calendar · diet · workout · │◄── SSE ─────────────│   harness, demo clock            │
 │  health · mail  (5 app ids)  │─── POST ───────────►│  /_demo/* (clock, reset, ledger) │
 │ PPMA Live panel (right half) │◄── /_demo/ledger ────│                                  │
 └──────────────────────────────┘                      │ director (scenario runner, CLI)  │
                                                       └──────────────────────────────────┘
```

- **PPMA** (this repo) runs a new `demo` profile: real Runtime, Core, commit, lanes, silence and
  explain, plus real model adapters and a controllable clock.
- **Apps** (new sibling repo `health`, per ADR-0001) are *five separate contract clients*:
  `calendar`, `diet`, `workout`, `health`, `mail`. Each one registers a manifest, emits events,
  applies execution policy and reports `command.outcome`. One web project can host all five UIs.
- **Orbit** is the hub. A small **orbit bridge** (app id `orbit`) receives the `ui.*` commands and
  shows them as Orbit notifications and cards. How the bridge attaches depends on Orbit's extension
  surface (open question §10). The fallback is our own hub shell styled like Orbit, so the rest
  of the work isn't blocked.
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
  browser or Orbit web view, sized like a phone. No App Store, no Xcode, no devices.
- **Each app is small**: a page of state (a list of meals, a week grid, a chart), a manifest, an
  SSE listener that executes commands, and a POST for events. That's a few hundred lines each, the
  kind of code coding agents write well from a clear spec. The human work is reviewing UX and
  copy, not writing React.
- **Real devices later, same contract.** When a watch or phone integration exists, it emits the
  same `workout.session_recorded` / `health.vitals_recorded` events. PPMA doesn't change. That's
  the claim the video makes.

## 3. Who decides what

Numbers that appear on screen come from deterministic code, and models handle language and
perception. That keeps takes reproducible and the arithmetic credible to a committee that knows its
own calorie counts.

| Concern | How | Port |
|---|---|---|
| Running pattern (days, window, start-time spread), reminder lead time | deterministic, health domain | — |
| Energy balance, weekly gap, "hours of running", weight-trend projection | deterministic (METs × kg, 7,700 kcal/kg, linear fit) | — |
| Free-slot search, conflict detection, meeting > workout priority | deterministic | — |
| Heart-rhythm anomaly threshold, importance decay | deterministic | — |
| Food photo → items + kcal estimate | vision model | `perceive` → `extract` |
| Meeting time from an email body, reply intent (accept/decline) | DeepSeek, JSON output | `extract` |
| Notification copy, the "Why?" sentence | DeepSeek | `generate` |
| Invitation drafts in the user's voice | bounded job (harness or DeepSeek) | `Harness` |
| Deep analysis of high-resolution vitals (scenario 2) | bounded job, Claude Code on a stronger model | `Harness` |
| Event triage | rules first, `decide` later | `decide` |

Every model call goes through a **record/replay wrapper** (cassettes). We rehearse live, then
record final takes in replay mode, so a flaky API call can't ruin take 7.

Confidence: model confidences are `calibrated=False` and pass through the existing Calibrator.
For the demo, the domain's deterministic rules supply their own confidence (for example, the pattern
confidence comes from support/consistency). That's honest and shows the auto-vs-ask mechanics.

## 4. Persona and mock data (the "world")

- **User:** 80.0 kg on Sep 1, goal **70 kg by Dec 31** (`user.correction` → pinned memory).
  Today is 78.4 kg, behind trend. Intake target 1,900 kcal/day, lunch ≈ 650.
- **Plan** (pre-existing, imported): daily kcal target, run Mon–Sat, strength twice a week.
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

| App | Emits (events) | Tools (commands) — effect / default threshold |
|---|---|---|
| `workout` | `workout.session_recorded {kind, start, end, kcal, distance?, partner?}` | — |
| `diet` | `diet.meal_logged {meal, items[], kcal?, photo?}` (resource `diet://photo/{id}`) | `diet.annotate_meal` update / 0.6 |
| `health` | `health.vitals_recorded {kind, values[]}`, `health.weight_recorded` | `health.set_monitoring {level, until}` update / 0.7 |
| `calendar` | `calendar.event_added/updated/removed`, `calendar.reminder_fired` | `calendar.add_block` create / 0.7 · `calendar.update_block` update / 0.7 · `calendar.delete_block` delete / 0.8 (PPMA-owned blocks only) |
| `mail` | `mail.received {from, subject, body, thread_id}`, `mail.sent` | `mail.send` external / **requires_confirmation** |
| `orbit` | — | standard `ui.notify`, `ui.ask`, `ui.deliver_brief` |

Recurring blocks and reminders are fields of `calendar.add_block` (`rrule`, `reminders[]`,
`status: tentative|confirmed`, `tags[]`, `owner: ppma`).

**One additive contract change (optional):** `ui.notify.severity: info|warning|critical = info`.
Scenario 2 needs visibly decreasing severity. The change is non-breaking (§6 rules). It needs a
CHANGELOG entry, a `docs/contract.md` update and `make contracts`. Without it, severity goes into an
app tool (`health.warn`), which is worse because every app would want it.

## 6. Scenario 1: one photo starts a chain

Sim clock on screen. *Italics* are on-screen copy drafts; the final wording is a UI task.

| # | World (director) | PPMA (decision → commands) | Shows |
|---|---|---|---|
| 1 | Import 6 weeks of history, replayed fast (about 30 s) | Memory statements appear live: *runs Mon–Sat ~07:00 (inferred)*, *plays tennis, usually with Alex* | memory forms from events |
| 2 | (same replay) | After 2 weeks of history the pattern confidence is 0.62, below the 0.7 threshold, so the calendar shows **"Suggested: Morning run"** (asked). After 4 weeks it's 0.91, so the block is **auto-added**: Mon–Sat 07:00–08:00, reminder 06:45 (lead time learned from start-time spread), **no Sunday** | calibration and execution policy in action |
| 3 | Goal and plan imported | `about_me`: *goal 70 kg by Dec 31 (you set this)* | user-pinned memory |
| 4 | Tue 07:35 `workout.session_recorded` walk 30 min; `health.weight_recorded` 78.4 kg | UPDATE_STATE only, no command | most events are quiet |
| 5 | Tue 12:40 user snaps lunch in **diet** (via Orbit): double burger, fries, shake | `perceive` → about 1,650 kcal. Domain: 3rd over-budget meal this week, weekly gap ≈ 2,300 kcal ≈ 3 h running at your pace, trend says 70 kg in mid-Feb instead of Dec 31 | the trigger is a photo, not a prompt |
| 6 | — | `calendar.add_block` ×3 tentative runs Tue/Wed/Thu 19:00–20:00 + reminders (auto) · `ui.notify` → Orbit: *"This week is drifting. Today's lunch is your 3rd over-budget meal; you're ~2,300 kcal behind, about 3 h of running. I pencilled in 3 evening runs."* [View calendar] [Why?] | the chain across 3 apps |
| 7 | Presenter opens calendar | Tentative evening runs, tagged "added by PPMA" | — |
| 8 | Tue 15:10 two `mail.received`: "Q4 planning Wed 18:30–20:00" (ics) and "can we do client dinner Thu 7pm?" (plain text) | `extract` → `calendar.add_block` meetings · `calendar.delete_block` Wed/Thu runs (own, reversible, auto) · re-plan: gap still about 1,550 kcal, and only the weekend is free | meetings outrank workouts (pinned rule) |
| 9 | — | `calendar.add_block` 2 tentative tennis options (Sat 14:00–17:00, Sun 15:00–18:00 *"your usual rest day"*) · `ui.ask`: *"Evenings are filling up. Swap the lost runs for 3 h of tennis singles? Pick a slot and who to invite."* (suggested: Alex, Sam) | memory of tennis partners |
| 10 | User picks Sat, types "Alex, Jordan", taps **Invite** | `command.outcome{executed, asked, result}` → START_JOB "draft invites in the user's voice" (tone samples as context, scope: these two contacts, these slots) → Gate checks recipients ⊆ named, slot matches → `mail.send` ×2 (`requires_confirmation`) | agents propose; consent before anything external |
| 11 | Orbit shows both drafts; user taps **Send** | outcomes executed/asked | — |
| 12 | Replies: Alex "2pm works!", Jordan "can't this weekend" | `extract` intents → `calendar.update_block` 14:00–15:30 confirmed with Alex · `ui.notify` *"Sat 14:00 confirmed with Alex"* · `ui.ask` *"Jordan can't make 15:30. Try Sam or Priya? (both played you this autumn)"* | correlation across a thread of events |
| 13 | User taps Sam → draft → Send → Sam accepts | confirmed: *"Saturday's set: Alex 14:00, Sam 15:30"* | loop closes |

The 3 h block is two 90-minute singles matches (first-named opponent at 14:00, second at 15:30).
That makes "confirmed with X / declined, try Y" natural.

## 7. Scenario 2: no explicit input at all

| # | World | PPMA | Shows |
|---|---|---|---|
| 1 | Thu 02:14 `health.vitals_recorded`: irregular-rhythm episodes during sleep (above threshold) | importance := 1.0 · memory: *watching an unusual heart-rhythm pattern since Thu* · **holds the notification until wake time (07:00)**, because it isn't critical enough to wake the user | judgement about *when* |
| 2 | 07:00 | `ui.notify` severity warning + `ui.ask` *"Feeling OK? [I'm fine] [Log symptoms] [Talk to a doctor]"*, expires 10:00 · `calendar.update_block` all upcoming training tagged **⚠ watch** (not cancelled) | risk carried in memory |
| 3 | User ignores it | 10:00 outcome `expired/asked` = **ignored** (ADR-0011): PPMA can't confirm the user is fine, so importance goes up | silence is a signal |
| 4 | — | `health.set_monitoring{high, 72h}` (auto) · START_JOB analysis on Claude Code with the stronger model every 12 sim-hours → `ui.deliver_brief` to health: *"6 h of high-res data: no further episodes; resting HR 63."* | stronger agents bounded and scheduled |
| 5 | Pre-workout timers (block start − 30 min) | Fri 06:30 run: *warning*, "consider an easy run". Sat 13:30 tennis: *info*, "rally pace; stop if dizzy". Mon 06:30: *info*, "rhythm normal 4 days, watching quietly" | severity decays with time without anomaly |
| 6 | Wed, no anomaly for 5 days | importance < floor → statement resolved and removed from the active view (kept in the ledger) · `health.set_monitoring{normal}` · ⚠ tags removed · `ui.notify` *"All clear. Monitoring back to normal."* | forgetting is decay of attention; history is kept |

Importance model: decays with a 36 sim-hour half-life, +0.3 on a new episode, +0.2 on an ignored
ask. Bands: high ≥ 0.7, medium ≥ 0.4, low ≥ 0.15, resolve < 0.15. Medical copy always offers
"talk to a doctor" and never diagnoses.

## 8. Build list

### PPMA (this repo)

1. **Demo clock + virtual sleep.** Every component already takes `clock`. Add a shared `DemoClock`
   with a `sleep` that wakes when sim time passes, so expiry and scheduled timers follow the sim.
   Controlled via `/_demo/clock` (demo profile only, outside the contract).
2. **Scheduler.** A general `TimerTrigger` scheduling (pre-workout checks, decay ticks, wake-time
   delivery, recurring analysis jobs) next to the existing command-expiry timers.
3. **Health domain module.** Pure functions plus a handler that Deliberation dispatches to by event
   type or timer kind. Deliberation stays the single reasoning entry point (ADR-0009); the domain
   adds rules and doesn't add a second path. *Location is an open question in AGENTS.md §15.*
   The proposal is `src/ppma/domains/health/`, layered `epistemic > domains > gateway`, with a
   short ADR-0012.
4. **Adapters** (optional extras, invariant 5): `models/deepseek.py` (generate + extract, JSON
   mode, OpenAI-compatible API), a vision adapter for `perceive` (see §10), `models/replay.py`
   (record/replay cassettes), `harnesses/claude_code.py` (runs `claude -p` headless in the job
   workspace; Codex/opencode variants follow the same shape).
5. **`demo` profile** in `bootstrap`, plus `/_demo/reset`, `/_demo/ledger` (tail for the Live
   panel) and `/_demo/clock`.
6. Optional: `ui.notify.severity` (§5).

All of it has fake-adapter tests. `make check` stays green, and live calls are marked
`@pytest.mark.live`.

### `health` repo (new)

1. Five contract clients plus app state, manifests, execution policy and outcome reporting.
2. UI: calendar (week view with PPMA-tentative styling), diet (photo log plus the day's kcal ring),
   workout (activity rings), health (HR/weight charts), mail (inbox/outbox).
3. Orbit bridge, or a fallback hub shell: notification stack, ask cards with options and free
   text, a draft-review card with **Send**, and **Why?** → `explain`.
4. Director: scenario YAML (`beats: [{at, emit[], advance_clock}]`), keypress stepping, reset.
5. Mock-data generator (§4), seeded.
6. PPMA Live panel.

## 9. Schedule and cut list

| Day | PPMA | health repo | Gate at end of day |
|---|---|---|---|
| Fri 10-09 / weekend | answer §10; freeze manifests (§5) and copy | data generator; UI skeleton | storyboard agreed |
| Mon 10-12 | clock, scheduler, demo profile, DeepSeek + replay adapters | 5 clients connected over SSE; director skeleton | S1 beats 1–2 end to end (runs appear in calendar) |
| Tue 10-13 | domain: energy math, pattern, slots; perceive | diet photo flow; Orbit or hub cards | S1 beats 5–7 |
| Wed 10-14 | mail extract, re-plan, drafting job, reply handling | mail UI, draft/send card, Live panel | S1 complete |
| Thu 10-15 | anomaly, importance, silence path, analysis job | health charts, severity styling | S2 complete; dry runs; record takes in replay mode |
| Fri 10-16 | buffer | — | edit, voice-over, deliver |

Four workstreams (PPMA core, adapters, apps UI, director/data) map well onto separate agents
(Claude Code / Codex / opencode), each with a human owner. Freezing the manifests and the scenario
YAML on day 0 is what lets them run in parallel.

**Cut order if late** (last cut first): weekly digest/extras → S2 beat 4 analysis job (keep the
monitoring command) → S1 beats 12–13 (end on "invites sent") → calibration progression in S1 beat 2
(auto-add straight away). **Never cut:** S1 beats 5–7, S2 beats 1–3, 5–6, and **Why?**

## 10. Open questions (need answers before Monday)

1. **Orbit's extension surface.** Can it host a web view or panel, take notifications from an
   external process, or load plugins? The answer decides bridge versus fallback hub. AGENTS.md
   §13 keeps Orbit internals out of PPMA; the bridge lives in the `health` repo either way.
2. **Vision model.** As far as we know the DeepSeek API is text-only. Options: a Claude / OpenAI /
   Qwen-VL key, or Claude Code on the HP laptop as a `perceive` adapter. The fallback is a recorded
   perception for the demo photos.
3. **Domain module location** (§8 PPMA 3): accept `src/ppma/domains/health/` + ADR-0012?
4. **Language** of the UI copy and the voice-over (English, Chinese or both).
5. **Contract change:** accept `ui.notify.severity` (additive) for this demo?
