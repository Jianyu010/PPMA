# Route A health demo: goal and plan

Status: **goal fixed** 2026-10-11 (first draft 2026-10-09). **Changed 2026-10-13 (PPMA#82):** the
demo is shown live, narrated, on **Wed 2026-10-21 afternoon**, with backups, and runs on **real LLM
calls** at the south ports (rung 1, minimal; Goal). Progress: the checkbox tracker at the end of §8
and the demo trackers PPMA#82 and suite #60.

> **Sync rule.** This file exists in two byte-identical copies: `docs/plans/` in
> `Jianyu010/PPMA` and in `Jianyu010/ppma-health-suite`. Change both in the same sitting (twin PRs;
> merge the PPMA one first). The suite's `make check` runs `plan-sync`, which fails when its copy
> differs from PPMA's `main`. A red `plan-sync`, or any difference you notice, is an alarm:
> reconcile both copies before other work. After the demo phase the two copies may evolve
> independently; `plan-sync` is retired then (PPMA#71).

## Goal

**Scenario 1 (§6) and Scenario 2 (§7) run end to end, recorded as the demo video.** That is the
whole goal; everything else in this plan serves these two scenarios.

| Layer | In this demo | Why |
|---|---|---|
| **The world** (the user, devices, inboxes) | Simulated: director, datagen, `/_sim/*`. Includes the user's **starting execution-policy thresholds**, seeded as already learned after weeks of use (§3, §4) | Unavoidable in any demo; it's input, not system |
| **The system** (six apps + the core's whole pipeline: memory, calibration, gate, commands, outcomes) | **Real code paths, nothing scripted** | This is what the video claims |
| **Inference** (LLM / JEV / vision outputs at the south ports) | **Real LLM calls** (changed 2026-10-13, PPMA#82): one LLM answers `extract`, `generate`, the `Harness` and, for now, `decide` (uncalibrated; the Core calibrates, PPMA#134). No System-1/System-2 split yet. Live runs are recorded and can be replayed. The hand-written fixtures (PPMA#71) stay as the fallback and the reference behaviour | Real inference makes the demo the real thing; recordings keep takes reproducible |

The diet app's photo estimate is inference too: a real Qwen-VL estimator, or canned estimates for
the demo photos.

**Fallback ladder.** The suite is identical on every rung. **The demo runs on rung 1, minimally**
(changed 2026-10-13, PPMA#82; until then rung 2, PPMA#71). Rung 2 is the fallback and a backup take.

1. **Demo (from 2026-10-13):** the core's real pipeline with real inference swapped in behind the
   same ports, and the core reliably reaching the fixture behaviour. Minimal for 10-21: one LLM for
   every port, no System-1 split; dedicated engines (JEV `decide`, Qwen-VL `perceive`) come after.
2. **Fallback:** the same pipeline, with hand-written inference fixtures at the south ports
   (`decide`, `extract`, `generate`, `perceive`) and fixed dispatch results at `Harness`. The core
   defines the fixture format and replay (PPMA#54); the suite writes the per-beat content.
3. **Never:** scripted PPMA commands per beat. That would break the honesty line and the contract's
   first invariant (apps report facts, PPMA decides).

Context: management backed the PPMA concept and the "memory-based proactive workflow instead of
session-based prompting" framing, and asked for a **health bundle** (not education) as the first
Route A demo. The committee can test it on themselves.

## 1. What the video must prove

Three claims. Every beat supports at least one.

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

**Two kinds of input, both visible (decided 2026-10-11).** S1 is driven by an **active** input:
the presenter really uploads the lunch photo in the diet app's own UI, and that one fact starts the
real chain; every later step gets deterministic, pre-recorded returns (canned estimate, PPMA's
inference fixtures). S2 is driven by **passive** inputs: apps report pre-generated facts on their
own, and the point is to watch them travel from app to PPMA and turn into consequences.

Opening line (on screen at the start): *"Devices and inboxes are simulated."* The video states what
happens; it does not describe the backend (decided 2026-10-11, PPMA#71). The director (§3) only
plays the world. It never tells PPMA what to do (invariant 1).

## 2. Architecture of the demo

```
 Recording host                                        Remote host (server)
 ┌──────────────────────────────┐                      ┌──────────────────────────────────┐
 │ Mega-entrance (unified UI)   │                      │ ppma serve --profile demo        │
 │  └ megaentrance app          │◄── SSE /stream ──────│  API → Runtime → Epistemic Core  │
 │     renders ui.notify/ask/   │─── POST /messages ──►│   Deliberation + playbook memory │
 │     deliver_brief, Why?      │                      │  adapters: deepseek, qwen-vl,    │
 │ Health suite web app         │                      │   fixtures (demo), claude-code   │
 │  calendar · diet · workout · │◄── SSE ─────────────│   harness, demo clock            │
 │  health · mail  (5 app ids)  │─── POST ───────────►│  /_demo/* (clock, reset, ledger) │
 │ PPMA stage (full screen)     │◄── /_demo/ledger ────│                                  │
 └──────────────────────────────┘                      │ director (scenario runner, CLI)  │
                                                       └──────────────────────────────────┘
```

- **PPMA** (the core repo) runs a new `demo` profile: real Runtime, Core, commit, lanes, silence and
  explain, plus real model adapters and a controllable clock.
- **Where PPMA runs (decided 2026-10-11)** depends on inference. With replayed or hand-written
  inference it runs on the recording host next to the suite (`make demo-up PPMA_DIR=…`). With live
  inference (multimodal calls, the Claude Code harness) it may run on a remote host, as drawn above
  (`make demo-up PPMA_HOST=user@remote-host`), tunnelled to the recording host's `127.0.0.1:8765`, so the
  apps, the director and the Live panel are the same in both setups.
- **Apps** (new suite repo `ppma-health-suite`, per ADR-0012) are *five separate contract clients*:
  `calendar`, `diet`, `workout`, `health`, `mail`. Each one registers a manifest, emits events,
  applies execution policy and reports `command.outcome`. Apps are the domain specialists: they
  compute kcal, pace, projections and free slots (ADR-0013). Each app serves its own UI and card
  (one pnpm workspace in the suite).
- **Mega-entrance** (in the suite) is the optional unified UI: a **shell** (`shell/`, not an app)
  that places each app's own card, plus the **`megaentrance` app**, which renders PPMA's `ui.*`
  commands from its own stream as notification, question and brief cards with **Why?** (suite
  ARCHITECTURE.md §10). No app knows another exists (ADR-0012); every app also works standalone.
  The shell is not connected to PPMA; which app PPMA targets is its own playbook decision.
  Orbit integration is postponed until after the demo.
- **Director** replays mock history, fires scripted world events (photo upload, emails, replies,
  heart readings) and advances the **demo clock** on a keypress, so the presenter controls pacing.
- **PPMA stage** (decided 2026-10-11, replaces the right-half Live panel) is the video's main view:
  full screen, PPMA in the center (memory forming, the current decision), the apps around it as
  their real cards. Each event visibly travels from its app into PPMA, marked active (the user did
  it) or passive (an app reported it); each command travels out to its app with its confidence and
  an auto/asked stamp. A caption shows the director's current beat. The mega-entrance is just the
  inset where PPMA's notifications land. It makes the architecture visible: *events in, commands
  out, memory in the middle*.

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
in events or as query tools (`effect: none`, answer in `command.outcome.result`), computed by
deterministic domain code in each app.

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

Every model call goes through the south ports. Until 2026-10-13 they served **hand-written
fixtures**: fixed backends that make every take deterministic (PPMA#71). For the 2026-10-21 demo
they call one LLM (PPMA#79/#89), recorded for replay; the fixtures stay as the fallback.

**Confidence (decided 2026-10-11).** A command's emitted confidence is P(command correct as issued)
(invariant 10). It comes from the JEV-class `decide` adapter, which emits calibrated confidence
(`calibrated=True`). In the demo its outputs are hand-written fixtures; there is no real JEV model
for now (Goal, fallback ladder; PPMA#71). The Calibrator passes calibrated values through unchanged, so invariant 10 holds.
**Changed 2026-10-13:** on the LLM path `decide` is answered by the LLM with `calibrated=False`, and
the Core's calibrator sets the emitted confidence (PPMA#134); the raw score never reaches an app.
LLM self-reports stay `calibrated=False` and never reach an app. Belief support (runs on 34 of 36
mornings gives a Beta posterior ≈ 0.92) is evidence for a belief, not a command's confidence, and is
never passed through as one.

**Execution policy at the start of the demo.** The suggested → auto progression belongs to threshold
learning (`policy.set_threshold`), not to the video. The demo starts after weeks of use, with
thresholds already moved to suitable positions: datagen seeds each app's policy table with entries of
origin `learned` (§4), set so that a meaningful share of decisions run automatically (PPMA-owned
calendar blocks, monitoring, meal annotations). External effects always ask: `mail.send` has
`requires_confirmation`, which no threshold overrides. Manifest defaults (§5) are unchanged, because
they are the product defaults for a new user. Outcome-based calibration (PPMA#52) stays open for after
the demo.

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
- **Execution policy, after weeks of use** (origin `learned`; manifest default in brackets):
  `calendar.add_block` 0.55 (0.7), `calendar.update_block` 0.55 (0.7), `calendar.delete_block` 0.6
  (0.8), `diet.annotate_meal` 0.45 (0.6), `health.set_monitoring` 0.5 (0.7). `mail.send` keeps its
  default and always asks (`requires_confirmation`). Query tools (`effect: none`) always run.

One seeded generator (suite `make world`) writes this history as each app's `/_sim/load` input;
each app then emits its own events, so "import history" is the same `POST /messages` path as live
traffic.

## 5. Manifests (app-namespaced, no contract change needed)

The goal events and `diet.meal_logged.over_target` below are implemented in the owning apps'
manifests, emitters and `/_sim/*` inputs and seeded by `make world` (suite #27, #30, #31); the
calendar app reports the stated preference as `user.correction` (§4). `plan_id`, `target_id` and `goal_id` are
stable identifiers in their source app; changing the target or sessions retains that identity.
The `goal` category depends on the clarified ADR-0016/0017 in PPMA #56: authoritative-app goals
record `observe` → immediate `promote` to unpinned LTM; inferred goals remain STM and only
explicit user assertions are pinned. Merge that clarification before this plan.

Query tools are `effect: none` (always auto-executed).

| App | Emits (events) | Tools (commands) — effect / default threshold |
|---|---|---|
| `workout` | `workout.session_recorded {kind, start, end, distance_km?, pace_min_per_km?, avg_hr?, kcal_burned, partner?}`, `workout.plan_set {plan_id, sessions[]}` | `workout.estimate_duration {kcal, kind} → {minutes}` none |
| `diet` | `diet.meal_logged {meal, items[], kcal_est, over_target, photo}` (resource `diet://photo/{id}`), `diet.target_set {target_id, kcal_per_day}` | `diet.energy_balance {from, to} → {intake, target, gap}` none · `diet.annotate_meal` update / 0.6 |
| `health` | `health.vitals_recorded {kind, values[]}`, `health.weight_recorded {kg, measured_at}`, `health.anomaly_detected {kind, severity, episodes[]}`, `health.monitoring_completed {kind, from, to, episodes}`, `health.goal_set {goal_id, measure, target, by}` | `health.project_weight {goal_kg, by} → {eta, on_track}` none · `health.set_monitoring {level, until}` update / 0.7 |
| `calendar` | `calendar.event_added/updated/removed`, `calendar.reminder_fired` | `calendar.find_free_slots {from, to, min_minutes} → {slots[]}` none · `calendar.add_block` create / 0.7 · `calendar.update_block` update / 0.7 · `calendar.delete_block` delete / 0.8 (PPMA-owned blocks only) |
| `mail` | `mail.received {from, subject, body, thread_id, invite?}`, `mail.sent` | `mail.send` external / **requires_confirmation** |
| `megaentrance` | — | standard `ui.notify`, `ui.ask`, `ui.deliver_brief` |

Recurring blocks and reminders are fields of `calendar.add_block` (`rrule`, `reminders[]`,
`status: tentative|confirmed`, `tags[]`, `owner: ppma`).

**One additive contract change (accepted 2026-10-11, PPMA#71):**
`ui.notify.severity: info|warning|critical = info`.
Scenario 2 needs visibly decreasing severity. PPMA maps its attention bands: high → `warning`,
medium/low → `info`; `critical` is reserved for the app's own anomaly severity. The change is
non-breaking (§6 rules). It needs a CHANGELOG entry, a `docs/contract.md` update and
`make contracts`, then a `contracts-v0.2.0` release and the suite's pin bump.

## 6. Scenario 1: one photo starts a chain

Sim clock on screen. *Italics* are on-screen copy drafts; the final wording is a UI task.

S1 and S2 are two moments of one user's timeline, played in **one continuous take** on one stack
(owner decision, 2026-10-11): `make demo-fresh`, then `make director scenario=s1+s2`. Absolute
dates are labels; only relative times and weekdays matter, and one edit in the suite's
`scenarios/epoch.toml` moves the whole timeline.

| # | World (director) | PPMA (decision → commands) | Shows |
|---|---|---|---|
| 1 | Import 6 weeks of history, replayed fast (about 30 s) | Memory statements appear live: *runs Mon–Sat ~07:00 (inferred)*, *plays tennis, usually with Alex* | memory forms from events |
| 2 | (same replay) | Once the running pattern is a belief, `calendar.add_block` recurring run: Mon–Sat 07:00–08:00, reminder 06:45 (lead time learned from start-time spread), **no Sunday**. Its calibrated confidence clears the learned threshold (§4), so the block is **auto-added** from the start | PPMA's own reversible blocks run automatically (execution policy, already learned) |
| 3 | Apps report the goals: `health.goal_set` 70 kg by Dec 31, `diet.target_set` 1,900 kcal/day, `workout.plan_set` run Mon–Sat + strength 2×/week | `about_me`: *70 kg by Dec 31 · 1,900 kcal/day · run Mon–Sat, strength 2×/week (from the apps)* | goals held in PPMA |
| 4 | Tue 07:35 `workout.session_recorded` walk 30 min; `health.weight_recorded` 78.4 kg | UPDATE_STATE only, no command | most events are quiet |
| 5 | Tue 12:40 the presenter uploads the lunch photo in the **diet** app's UI (active input): double burger, fries, shake | Diet app estimates ≈ 1,650 kcal (`kcal_est`, `over_target`, photo ref). PPMA counts over-target meals: this is the 3rd this week; asks `diet.energy_balance`, `workout.estimate_duration`, `health.project_weight` → gap ≈ 2,300 kcal ≈ 3 h running, 70 kg in mid-Feb instead of Dec 31 | the trigger is a photo, not a prompt; apps compute, PPMA connects |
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

S2 starts from S1's end state, the Saturday after S1's last beat. It has no history import or
stated preference of its own and is never played alone (`after: s1`). Its week is the one after
S1's, so the weekdays below are unchanged. S2 is the "zero user input" moment: anything an app
doesn't report comes from PPMA itself.

| # | World | PPMA | Shows |
|---|---|---|---|
| 0 | Sat 17:00: the workout app reports S1's tennis (Alex 14:00–15:30, Sam 15:30–17:00) | from the tennis pattern in memory, PPMA pencils in next Saturday on its own: `calendar.add_block` "Tennis" 14:00–15:30 tentative, owner ppma, reminder 13:30 · `ui.notify` info. No ask, no invite (zero input; `mail.send` always asks) | proactive, from memory |
| 1 | Thu 02:14 `health.anomaly_detected`: the health app flags irregular-rhythm episodes during sleep | importance := 1.0 · memory: *watching an unusual heart-rhythm signal since Thu* · **holds the notification until 07:00**, the user's usual wake time (a sleep pattern mined from `health.vitals_recorded{kind: sleep}`), because it isn't critical enough to wake the user | judgement about *when* |
| 2 | 07:00 | `ui.notify` severity warning + `ui.ask` *"Feeling OK? [I'm fine] [Log symptoms] [Talk to a doctor]"*, expires 10:00 · `calendar.update_block` all upcoming training tagged **⚠ watch** (not cancelled) | risk carried in memory |
| 3 | User ignores it | 10:00 outcome `expired/asked` = **ignored** (ADR-0011): PPMA can't confirm the user is fine, so importance goes up | silence is a signal |
| 4 | — | `health.set_monitoring{high, until Tue 10:00}` (auto; 5 days, so the period ends before the Wed check and the app's evidence lands on beat 6) · a hub action timer (ADR-0019) fires every 12 sim-hours → DISPATCH analysis on Claude Code with the stronger model → `ui.deliver_brief` → mega-entrance (health brief): *"6 h of high-res data: no further episodes; resting HR 63."* | stronger agents bounded and scheduled |
| 5 | PPMA set `reminders[]` on its blocks; `calendar.reminder_fired` at block start − 30 min | Fri 06:30 run: *warning*, "consider an easy run". Sat 13:30 tennis: *info*, "rally pace; stop if dizzy". Mon 06:30: *info*, "rhythm normal 4 days, watching quietly" | severity decays with time without anomaly |
| 6 | Wed: the health app reports `health.monitoring_completed{episodes: 0}` for the 5 days since the anomaly | the app's fact resolves the anomaly item (evidence, not decay); the hub, already below the attention floor, retires (all kept in the ledger) · `health.set_monitoring{normal}` · ⚠ tags removed · `ui.notify` *"All clear. Monitoring back to normal."* | the all-clear comes from app evidence; decay only quiets attention |

Importance model: decays with a 36 sim-hour half-life, +0.3 on a new episode, +0.2 on an ignored
ask. Bands: high ≥ 0.7, medium ≥ 0.4, low ≥ 0.15, resolve < 0.15. Medical copy always offers
"talk to a doctor" and never diagnoses.

## 8. Build list

### PPMA core repo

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
4. **Adapters.** For the demo: fixture-backed adapters at every south port and `Harness` (the
   format is the core's, the content the suite's; PPMA#71). Next phase (optional extras, invariant
   5): `models/deepseek.py` (generate + extract, JSON mode, OpenAI-compatible API),
   `models/qwen_vl.py` (`perceive`, lazy, optional), `models/replay.py` (record/replay for
   regression), `harnesses/claude_code.py` (runs `claude -p` headless in the dispatch workspace).
5. **`demo` profile** in `bootstrap`, plus `/_demo/reset`, `/_demo/ledger` (tail for the PPMA
   stage) and `/_demo/clock`.
6. `ui.notify.severity` (§5), accepted: release `contracts-v0.2.0`.

All of it has fake-adapter tests. `make check` stays green, and live calls are marked
`@pytest.mark.live`.

### `ppma-health-suite` repo

Status 2026-10-11: built, reviewed and merged (PR numbers below).

1. Five contract clients plus app state, manifests, execution policy and outcome reporting, on a
   shared runtime (#4 merged; #7–#9). Each app owns its domain computation and query tools; diet
   photo via Qwen-VL or canned. `health.monitoring_completed` (§5) is emitted when a high period
   ends on the app clock (#18). Goals (`health.goal_set`, `diet.target_set`, `workout.plan_set`),
   `over_target` and the calendar's stated preference (`user.correction`) are reported by the apps
   (#27, #30, #31); sleep samples carry the wake time.
2. UI: calendar (week view with PPMA-tentative styling), diet (photo log plus the day's kcal ring),
   workout, health (weight/vitals), mail (inbox/outbox, drafts with **Send**) (#12).
3. Mega-entrance: the shell (`shell/`) placing app cards from `shell/suite.json`, and the
   `megaentrance` app's feed of notification, question and brief cards (options and free text),
   **Why?** → `explain`. The invite drafts with **Send** are the mail app's confirmations
   (#6, #10, #12).
4. Director: scenario YAML (`beats: [{id, title, at, actions, note}]`, world actions only),
   keypress stepping (#11).
5. Seeded history generator (§4), `make world` (#11), including the learned policy entries (#17).
   Real test photos with canned estimates: `data/test-photos/` (#21, landed on main via #24).
6. PPMA stage, evolving from the Live panel (`tools/live-panel`, #22): reads the core's
   `/_demo/ledger` (shape proposed in PPMA#54); `LIVE_PANEL_FAKE=1` serves a fixture until the core
   does.
7. `guide/`: the suite guide (data), describing how the five apps relate. It seeds PPMA's
   playbook (#11).
8. One-command stack: `make demo-up` / `demo-down` / `demo-reset`, `make director scenario=<name>`
   (#19, #22).

### Progress tracker (both repos)

The development roadmap, at checkbox level, for **both** the core and the suite. Tick a box only
when the work is merged on `main` (cite the PR); in-flight work stays unticked with its status.
Same sync rule as the whole file (top). Last reconciled: 2026-10-12.

**PPMA core** (`Jianyu010/PPMA`; the suite raises needs as issues, PPMA#54)

- [x] North contract v0, fake backend, conformance suite; `contracts-v0.1.0` released
- [x] Rename job → dispatch (ADR-0014)
- [x] Silence and ingress (ADR-0011): `expires_at`, command-expiry timers, `check_inbound`
- [x] ADR-0016–0020 accepted (memory model, decomposition, surface, intake/action, chat agents),
      incl. the `goal` category clarification (#55–#58; accepted 2026-10-11, #71)
- [x] Demo clock + virtual sleep, `/_demo/clock`; one initial rewind, moves step through
      deadlines in order (#70, #74)
- [x] Scheduler: general `TimerTrigger` (wake-time delivery, threshold crossings, hub action
      timers) (#70, #74)
- [x] Memory and playbook (ADR-0013, 0016–0019): items and hubs, categories incl. `goal`, the
      surface, intake/action split, suite-guide loading, pattern beliefs, importance and decay
      (#70, #74)
- [x] Fixture-backed south ports: the readable fixture format (`docs/fixtures.md`) and replay at
      every port. The demo runs on the core's built-in demo inference (`builtin:demo-health`,
      a hand-written stand-in for the models, retired by the next phase) (#70, #75, #76)
- [x] `demo` profile + `/_demo/reset` + `/_demo/ledger` incl. `epoch` and trigger kind `surface`;
      deterministic per-take ids; app messages recorded in one canonical order (#70, #74, #76)
- [x] Consume the suite's new facts: goal events, `over_target`, the calendar preference
      (`user.correction`), sleep wake time (#70)
- [x] `ui.notify.severity` in the contract; `contracts-v0.2.0` released 2026-10-12 (#73)
- [ ] After the demo: outcome-based calibration (PPMA#52), category trace (PPMA#53), README
      (PPMA#60)

**Suite apps** (`Jianyu010/ppma-health-suite`)

- [x] `suite_runtime`: contract client, execution policy, outcomes, outbox (#4); learned policy
      seeding (#17); app→PPMA standard events (#27)
- [x] Idempotent history loads + `make demo-fresh` (#34)
- [x] calendar: backend, UI, reminders (#8, #12); stated preference → `user.correction` (#27)
- [x] diet: backend, UI, canned/Qwen-VL estimate (#9, #12); `target_set`, `over_target` (#30)
- [x] diet: real **Log a meal** photo upload in the UI (phone camera too), estimates matched by
      content (S1's active input; #36)
- [x] workout: backend, UI (#9, #12); `plan_set` (#31)
- [x] health: backend, UI (#9, #12); `monitoring_completed` (#18); `goal_set`, sleep wake time (#31)
- [x] mail: backend, UI, `.ics` invite parsing, drafts with Send (#9, #12)
- [x] megaentrance feed and shell (#6, #7, #10, #12)
- [x] Test photos `data/test-photos/` (#21 via #24)
- [x] datagen / `make world` (#11, #17, #30, #31); director and scenarios (#11, #32)
- [x] Demo stack: `make demo-up/down/reset`, `make director`, PPMA on a remote host (#19, #22, #26)
- [x] Live panel with fake ledger (#22)
- [x] PPMA stage: full-screen live diagram, active/passive inputs, director beat captions (§2;
      #37)
- [x] Split installation from activation: `make install` starts nothing; `make demo-up` never
      installs, builds or syncs; `make status` (#41)
- [x] Freeze time: every simulated action happens at sim time (a beat's `at` is the clock before
      its actions; nothing reads wall time in demo mode), with one place to move the timeline:
      `scenarios/epoch.toml` and `@today`/`@date`/`@ics` tokens (#43, #47)
- [x] Minimal API set: every field the scenarios must show is accepted and exposed by its app
      (functional only; grows with the apps) (#42)
- [x] History imports keep each observation's own time (#44)
- [x] S1 and S2 as one consecutive take: `scenario=s1+s2`, `after:`, `from=` fast-forwards (#45)
- [x] PPMA stage shows `surface`-trigger decisions; fake ledger on the consecutive timeline (#46)
- [x] `demo-up` starts PPMA's demo profile with the epoch and suite guide; deterministic app ids
      (#48)
- [x] Bump the `ppma-contracts` pin to `contracts-v0.2.0`; the feed renders `ui.notify.severity`
      (#55)
- [x] S1 lunch numbers tuned in the seeded world: gap 2,300 kcal, 176 min of running, 70 kg on
      2027-02-13 (#61)
- [ ] PPMA stage polish: tokens cross the memory text; app cards are small for video (last step,
      likely another person, #71)
- [x] S1 beat 5 in `scenarios/s1.yaml` is the presenter's upload (the director only sets the clock)
- [x] `plan-sync` check in `make check`: the suite fails when this file differs from PPMA's (#35)

**Inference assets** (split, #71: the core defines the fixture format and replay, the suite writes
the per-beat content)

For the demo these are covered by the core's built-in demo inference (`builtin:demo-health`,
PPMA#70/#75/#76). The suite's own pack stays a draft (suite #40) and is not needed for the video.

- [ ] `decide` fixtures for every S1/S2 command, calibrated against the §4 thresholds
- [ ] `extract` fixtures: beat 8 dinner mail, beat 12 replies
- [ ] `generate` fixtures: notification copy and **Why?** sentences
- [ ] Dispatch results: invite drafts (S1), the analysis brief (S2)

**Integration and recording**

- [x] S1 and S2 play end to end on `--profile fake` (world side only; the core accepts every event)
- [x] S1 and S2 against `--profile demo`, compared beat by beat with the PPMA columns: matches
      (2026-10-12; PPMA#70, #74–#76)
- [x] Stable takes (§9 ledger diff): two fresh S1+S2 takes on both mains give byte-identical
      ledgers, ids included (2,111 entries, 2026-10-12; PPMA#76, suite #48)
- [ ] Show live on Wed 2026-10-21 (narrated), with backups: a replayed recording of the LLM take
      and a screen capture (suite #58)

**Real Route A, minimal** (the 2026-10-21 demo, PPMA#82)

- [ ] Decisions: engine (PPMA#78), what the Core decides (PPMA#107), where the reasoning lives
      (PPMA#108; the suite guide as playbook, suite #120)
- [ ] One LLM behind `extract`, `generate` and `Harness`, recorded and replayed (PPMA#79 or #89)
- [ ] `decide` on the LLM, uncalibrated; the Core calibrates (PPMA#134)
- [ ] Core rules independent of the adapter (PPMA#110); bounded context per question (PPMA#112)
- [ ] S1+S2 on the LLM reach the fixture behaviour, beat by beat (rule list PPMA#106), or each
      difference is explained

**Next phase: the real thing** (after the demo)

- [ ] Dedicated engines behind the same ports: JEV-class `decide` (calibrated; the System-1 split),
      Qwen-VL `perceive`, a purpose-built harness (§8 core 4)
- [ ] Retire the built-in demo inference (PPMA#96)

**After the demo: product foundations** (postponed, PPMA#71: first attract interest so the project
becomes official)

- [ ] Core persistence (storage adapter; the fake core is in-memory)
- [ ] Auth and accounts; shared spaces (AGENTS.md open questions)
- [ ] User-initiated inputs in every app (calendar events, weight, mail compose, goals, plan,
      preferences, "ask PPMA")
- [ ] Real device entry points (phone/watch, HealthKit); LAN/mobile web access meanwhile
- [ ] Offline sync for tablet apps; Orbit integration; the education and research suites;
      publishing the TypeScript contracts package (ADR-0015) and the south ports

## 9. Schedule and scope

**Revised 2026-10-13 (PPMA#82, suite #60).** S1+S2 on the fixtures ran end to end on 2026-10-12.
Tue 10-13 – Wed 10-14: decisions (PPMA#78, #107, #108). Thu 10-15 – Fri 10-16: the LLM adapter and
`decide` calibration; core rules and bounded context. Sat 10-17 – Mon 10-19: S1+S2 on the LLM,
recorded, compared beat by beat; fixes. Tue 10-20 midday: freeze both mains; rehearsal and backups.
Wed 10-21: buffer in the morning, the showing in the afternoon.

The original schedule, kept for the record:

| Day | PPMA | suite repo | Gate at end of day |
|---|---|---|---|
| Fri 10-09 / weekend | answer §10; freeze manifests (§5) and copy | data generator; UI skeleton | storyboard agreed |
| Mon 10-12 | clock, scheduler, demo profile, fixture-backed ports | 5 clients connected over SSE; director skeleton | S1 beats 1–2 end to end (runs appear in calendar) |
| Tue 10-13 | playbook + guide loading, pattern beliefs | diet photo flow, query tools, guide; mega-entrance feed | S1 beats 5–7 |
| Wed 10-14 | mail extract, re-plan, drafting dispatch, reply handling | mail UI, draft/send card, Live panel | S1 complete |
| Thu 10-15 | importance, silence path, analysis dispatch | health charts, severity styling | S2 complete; dry runs; record takes on the fixtures |
| Fri 10-16 | buffer | — | edit, voice-over, deliver |

Four workstreams (PPMA core, adapters, apps UI, director/data) map well onto separate agents
(Claude Code / Codex / opencode), each with a human owner. Freezing the manifests and the scenario
YAML on day 0 is what lets them run in parallel.

**If late:** scenario beats are never cut, because both scenarios end to end are the goal. Move
down the fallback ladder instead (Goal). Only extras outside S1 and S2 (e.g. a weekly digest) can
be cut. S1 beat 2 shows the run block auto-added straight away: the demo starts with learned
thresholds (§3), so there is no ask → auto progression on camera. That progression is threshold
learning, which is outside the video.

### Rehearsal checklist

Once, before the first take:

- [ ] PPMA at the agreed commit with `--profile demo` and its inference: the LLM, a recorded take
      replayed, or the fixtures as the fallback (`/_demo/clock`,
      `/_demo/reset`, `/_demo/ledger` answer).
- [ ] Where PPMA runs (§2): fixture takes on the recording host (`PPMA_DIR=…`); live runs on a remote host
      (`PPMA_HOST=user@remote-host`, checkout in `PPMA_REMOTE_DIR`, default `~/software/PPMA`). Below,
      `<ppma>` stands for whichever of the two applies.
- [ ] Suite at `main`: `make install` once (deps, every UI build, `data/world`; starts nothing).
- [ ] Photos: `data/test-photos/` (suite #21 merged); S1's lunch is `double_cheeseburger_fries_shake.jpg`,
      canned at 1,650 kcal.
- [ ] Ports 8001–8005, 8080, 8090, 8099 and 8765 are free (`make demo-up` refuses otherwise;
      `make status` shows what runs).
- [ ] Screen at 1920×1080: the PPMA stage (`:8090`) full screen (§2), the diet app at hand for
      beat 5's upload; system notifications off; the honesty line ready as the first frame (§1).

Each take:

1. `make demo-fresh <ppma> PPMA_PROFILE=demo`: fresh app state, a fresh PPMA, the clock at the
   history instant and the history loaded. The panel empties and its clock resets.
2. `make director scenario=s1+s2`, one keypress per beat (S1 then S2 in one take; `from=s2:night`
   fast-forwards, it never skips). Presenter input only in S1, at beats 5 (upload the lunch photo
   in the diet app), 10 (pick Sat, type "Alex, Jordan", **Invite**), 11 (**Send** both drafts in
   mail) and 13 (tap Sam, **Send**). These may be recorded offline and edited in. S2 has none: at
   its beat 3, doing nothing *is* the action.
3. At each beat, compare the stage with §6's and §7's PPMA columns. A core-side mismatch is a PPMA
   issue, a suite-side one a suite PR; never patch it in the scenario.
4. The demo clock never moves backwards once a take has activity: every new take starts with
   `make demo-fresh`.
5. A take is **stable** when two runs in a row produce the same ledger:
   `curl -s 'http://127.0.0.1:8765/_demo/ledger?space=demo&limit=10000' | jq -c '.entries[]' >
   take-N.jsonl`, then `diff` the two files (identical, ids included, since 2026-10-12).
6. After the session: `make demo-down`. Logs are in `.data/logs/`. Stage files by explicit path,
   never `git add -A` (live runs write into the tree).

## 10. Open questions (need answers before Monday)

1. ~~Orbit's extension surface~~ **Answered (2026-10-10):** Orbit has no external push surface
   without changes on its side; integration is postponed until after the demo. The demo uses the
   suite's mega-entrance.
2. ~~Vision model~~ **Answered:** the configured gateway's Qwen3.8-Max, Qwen3.8-Flash and Qwen3.7-Plus
   accept images (test image, 2026-10-09). Confirm on the demo meal photos. Used by the diet app
   for its estimate, and optionally by PPMA's lazy `perceive`.
3. ~~Domain module location~~ **Answered:** no domain modules in PPMA (ADR-0013).
4. ~~Language~~ **Answered:** English first. UI strings live in per-language label catalogs written
   natively, so Chinese is a catalog swap, not a translation pass (suite ARCHITECTURE.md §10).
5. ~~Contract change~~ **Answered (2026-10-11, PPMA#71):** add `ui.notify.severity` (additive,
   `contracts-v0.2.0`).
6. ~~Inference assets~~ **Answered (PPMA#71):** split. The core defines the fixture format and
   replay; the suite writes the per-beat content. The demo uses fixtures (no real JEV for now).
7. **Postponed (PPMA#71):** auth and accounts, shared spaces, device entry points, persistence,
   suite-guide delivery, publishing south ports and the TS contracts, the next suites. Focus first
   on attracting interest so the project becomes official.
