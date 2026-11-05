# Scenario catalogue: M6 coverage with M4 cadence mechanisms

Status: **owner-approved update, 2026-10-29 (#2038)**. ADR-0021 Amendment 20 and
`docs/specs/regression-scenarios.md` §17 record the stronger cadence policy. The original
2026-10-26 case designs in §3 remain the starting inventory; §8 adds missing capabilities,
assigns M4 mechanism and M6 content delivery issues and overrides old placement/status/count assumptions. This is the
existing catalogue, not a second reservoir. Only committed `tests/scenarios/` manifests describe
implemented cases; only authenticated execution evidence establishes a cadence PASS.

## 0. Audited implementation and remaining gap

Snapshot: main `96d8bdee497e7d54a351a467426cff3e5cb453e2` (2026-10-29). The scenario
validator reports **10 scenarios, 27 YAML cases and 3 manual checklists valid**:
14 nightly, 10 weekly, 3 biweekly; 23 executable and 4 documented; 1 active and 26 probation.
All 27 YAML cases have no configured text judge. Thirteen cases are Missions in-suite adapters;
this is useful coverage, but does not cover the other product capabilities by implication.

- `check`, `index`, `run`, `distill`, voting, judge verification, GUI execution and cadence
  observation/proof tools exist. Generic live execution still supports only request/event/import
  and settling, even though the schema admits richer steps. #2040 supplies faithful execution.
- Nightly tagging requires check/soak/live/Missions-fake. The general scenario pool does not
  yet decide the tag; GUI is advisory. Existing deterministic pytest/conformance coverage is
  substantial and should be reused with executed selector receipts, not copied into live grids.
- Weekly execution and a create-only checkpoint observer exist. A
  [checkpoint on 2026-10-29](https://github.com/Jianyu010/PPMA/tree/weekly-2026-10-29) names
  `30b6ccd6e844b2b14ec2e0588c24495a506e8f66`, following
  [run 40834598323](https://github.com/Jianyu010/PPMA/actions/runs/40834598323).
  This establishes machinery, not comprehensive known-edge or operational recovery proof.
- The documented cases are bidirectional app roundtrip, JiuwenSwarm request, Linux upgrade
  and stop/defer. Several executable predicates still prove only an event/decision exists.
  Import-grounded answers and successful effects need explicit result/provenance oracles.
- The stable-install case exercises a released stable tree rather than the candidate installer.
  Three manual checklists cover desktop controls, semester trace and chat/Mission publication;
  the report-only release matrix still needs complete required checklist/backend rows.
- Per-attempt wall/child-resource and inference-counter observations exist. The per-task trusted
  join/global-best archive/gate is incomplete; the comparator uses the latest five eligible runs.
  The separate #1557 physical-ask soak guard exists and must be retained. D9's twelve added
  invariants are report-only through 2026-11-03; full safety assurance awaits their hard evidence.
- Missing dedicated scenario families include runtime resilience, data recovery and contract
  seams. Memory evolution, permissions, timing, real connector effects, engine/money recovery,
  native/matrix coverage and sustained performance need the cases below.

The policy update changes no workflow or case semantics by itself. No undocumented seed,
probation exclusion, synthetic receipt, green unit test or old tag establishes full cadence assurance.

### The version rule the cadences drive (already decided, #1303; in the standard §2)

| Cadence passes | Effect on the version |
|---|---|
| merge to main | `X.Y.(Z+1).devN`, computed by nobody |
| **nightly green** | tags the commit `X.Y.(Z+1)` (patch); `nightly-good` moves to it |
| **weekly green** | tag `weekly-YYYY-MM-DD` on that SHA (a rollback point, no number change) |
| **biweekly green + sign-offs** | the release PR tags the candidate `X.(Y+1).0` (stable) |

> The attached PDF (v1.0) says "cadences add tags, never numbers". The repo's copy of the standard
> was later amended so that a green nightly takes the patch number. The repo wins. If you want the
> PDF behaviour instead, that is a change to #1303.

## 1. Legend and placement rules used below

**Mode**
- **A·fake**: automated on `ppma serve --profile fake`. No model calls, deterministic. Costs
  minutes only.
- **A·live**: automated on the pinned live model. Costs calls and tokens; judged by vote and
  invariants.
- **A·win / A·mac**: automated on a real Windows or macOS session. There is none yet. Desktop
  cases are manual until a Windows runner exists (decision 6).
- **M**: manual. It is a `case.md` checklist with a sign-off at the biweekly.

**Tier**
- **N**: nightly. It also runs weekly and biweekly.
- **W**: weekly. It also runs biweekly.
- **B**: biweekly only, on every platform and backend row.
- **M**: manual, at the biweekly.

**How I placed cases**
1. **Deterministic first.** If a fake test in `make check` already proves the rule exactly, the
   scenario gets only one or two **live anchors**: does the real model still behave? The
   input grid stays in pytest.
2. **Nightly is reserved** for:
   - one case per scenario on the main path
   - every hard invariant
   - the cheap A·fake GUI walk

   The nightly cap is 300 calls and 45 min including the retry reserve, so the live nightly set is
   about 150 calls. The sets below are sized to fit (§5).
3. **Weekly** runs every automated case of every scenario on Linux plus the pinned backend: the
   full grid of live wordings, starting states and routes.
4. **Biweekly** adds the platform and backend rows: macOS, Windows, and each backend. It also adds
   the expensive or long cases (long sessions, upgrades) and every manual checklist.
5. **Every scenario gets ≥3 cases that really differ** (`differs_by` = wording, state or route),
   per the 3-case rule.

## 2. Proposed additional hard invariants (checked on every case, never voted)

Invariants are named by **PPMA's** names (spec §8.1), not the standard's generic ones:
`flow_policy` is the standard's `policy_kept`, `no_owed_outcomes` is `no_lost_work`,
`requests_answered` is `inputs_answered`, `no_open_asks` is `no_open_questions`, and
`no_failed_triggers` plus `no_failed_dispatches` together are `no_failed_internals`. The mapping
is one-way and every pair is narrower on PPMA's side: `flow_policy` covers `policy_kept`'s
data-flow half only, so a case claiming a permission or filesystem boundary must assert it
itself (see `cli-engine-request-sandboxed`, §3.7).


The spec's default set stays:
- `no_errors`, `no_failed_triggers`, `no_failed_dispatches`
- `settles`, `ends_idle`
- `no_owed_outcomes`, `no_open_asks`
- `requests_answered`, `within_cap`, `flow_policy`

All of the following can be read from the ledger, the feed or `/_local/status` without judging
prose. I propose adding them to `default` (D = deterministic to compute).

| Invariant | Fails when | Source |
|---|---|---|
| `events_decided` | an app event has no decision (import members are covered by `import.finished`) | the soak already checks this; the spec's list dropped it |
| `calibrated_only` | an emitted command's confidence did not come from the calibrator (rule 8, invariant 10) | ledger `command` |
| `no_stale_issue` | a command is issued with `expires_at` ≤ issue time, or a `ui.ask` deadline is more than 24 h away (rule 9, #1043) | ledger |
| `provenance_complete` | a decision lacks a basis or a cost, or a command lacks its decision (rule 7, invariant 9) | ledger |
| `answered_once` | one `user.request` gets two user-facing answers (#810) | feed + ledger |
| `ask_discipline` | a `ui.ask` repeats one that was answered, dismissed or silent in the last 14 days, or more than 3 asks chain in a row | feed + ledger |
| `no_premature_claim` | a notice claims an effect before that effect's `executed` outcome (#1091) | ledger order |
| `unplaced_guard` | a non-`ui.*` command binds to an `unplaced` entry (rule 12) | ledger |
| `holding_guard` | an effect lands on work someone else holds hard (rule 15) | ledger |
| `readonly_guard` | a move or remove targets a `changeable:false` item | ledger |
| `no_secrets` | a token, key or OAuth secret appears in the ledger, logs or artifacts | grep of run artifacts |
| `engine_refusals_zero` | an engine refused a label it was cleared for | `/_local/status` |

## 3. The catalogue

Notation:
- **(exists)** marks a case already in the tree. Its placement is reviewed here.
- **★** marks a scenario's **main-path anchor**: the case that proves the scenario's goal end to
  end. Its own tier decides when it runs, and that is not always nightly — the anchors of
  `core-intake-filters` and `core-surface-size` are weekly (D12), and
  `dispatch-with-review` in `missions-dispatch-kinds` and `switch-main-engine-live` in
  `backends-switching` are weekly too. The nightly set is chosen by tier, not by ★.

### 3.1 Family `gui`: the web app at `/app/` (A·fake headless browser, en + zh)

These cases are what "click the gear and the Settings panel appears, with no mistake" turns into.
They all run on `--profile fake` (and some on `?sample=1`), so they cost **0 model calls**.

The seeded `gui-controls` scenario is the family's current seed. Both of its cases are in this
plan: `web-request-box` is the row marked `(exists)` in `gui-request-and-feed`, and
`settings-controls` (weekly, Linux fake) is counted once in the `gui` row of §4 even though none
of the seven scenarios below names it yet. The scenario itself is retired — never deleted, and
with a `retired_reason` (spec §10) — once the seven carry its two cases, so nothing is lost and
nothing is counted twice.

**One invariant covers every GUI case: `gui_clean`.** It is not in `default`: it is a
**scenario-specific invariant**, added in `tests/scenarios/invariants.py` and named by each GUI
scenario's `hard_invariants` list (spec §8.1), because only a browser run can see console errors,
failed same-origin requests and focus traps. It fails on:
- any console error
- any failed same-origin request
- any untranslated string in zh
- any focus trap
- any element without an accessible name

#### `tests/scenarios/gui-shell-navigation/`

*Goal: every way into and out of a sheet works, on wide and narrow windows.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `gear-menu-opens-every-sheet` | N | A·fake | Click the gear (`button[aria-label=Settings]`), then each of the 6 menu items in turn. Each time, `aside.sheet[role=dialog]` appears with the right `h2#sheet-title` and the hash updates. Close it, and focus returns. |
| `deep-link-each-page` | W | A·fake | Load `/app/#<page>` for the 11 web pages. The right sheet is open. `#notifications` is ignored outside the shell. |
| `keyboard-escape-and-back` | W | A·fake | Escape closes the menu first, then the sheet. Back on the General sub-pages returns to General. Tab order stays inside the sheet. |
| `narrow-window-scrim` | W | A·fake | At 400 px wide, the sheet is modal and a click on the scrim closes it. At 1000 px, the sheet docks, the feed is inert and the orbit stays live. |
| `knows-sheet-four-cards` | W | A·fake `?sample=1` | ☰ opens "What PPMA knows". Each of the 4 cards opens its list, and Back returns. |

#### `tests/scenarios/gui-request-and-feed/`

*Goal: the user can ask, answer and dismiss from the home feed, and always sees what happened.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `web-request-box` (exists) | N (now W) | A·fake | Fill "Ask PPMA" and click Ask. A `user.request` appears in the ledger, a "Received" card shows, and the box clears. **Move to N** (D12): it is weekly and on probation today. Set `tier: nightly` in `case.yaml` while `status` stays `probation` — a run selects cases at or below its own tier (§7.1), so a weekly case is never picked by the fake nightly. A nightly-tier case still runs at the weekly, so its promotion to `active` is the normal probation path (a green weekly's promotion PR, §15). |
| `answer-option-button` | N | A·fake | A fake question is in the feed. Click the first option. `POST …/answer` is sent, the card becomes "You answered", and the ledger has the outcome. |
| `answer-free-text` | W | A·fake | Answer in the textarea and click Send. `option_index:null` is sent. The draft survives a redraw. |
| `dismiss-question` | W | A·fake | Click Dismiss. The card shows "Dismissed…" and the question is never re-asked. |
| `why-reasons` | W | A·fake | Click Why? on a decision card. GET `/why` is sent and the basis list renders. A second click uses the cache. |
| `request-error-keeps-text` | W | A·fake | The server returns 409. "Not sent: …" shows and the text is kept. A timeout shows the timeout copy. |
| `quiet-hours-proposal` | W | A·fake | A request proposes quiet hours. Click Confirm. PUT `/interruptions` is sent and "saved" shows. |
| `empty-and-preview-states` | W | A·fake | Three states: no apps (the "Configure app" button opens the apps sheet), apps but an empty feed, and PPMA unreachable (preview copy, nothing sent). |

#### `tests/scenarios/gui-model-settings/`

*Goal: configuring, testing and switching the model never loses settings and always reports the truth.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `save-and-test-api-engine` | N | A·fake | Choose API and fill the base URL, key and model. Save sends PUT `/engines/main`. Test sends POST `/test`. The status pill reads Connected. |
| `switch-backend-and-back-keeps-draft` | W | A·fake | Switch API → Codex → API. The draft is intact (#904). Refresh shows the saved values (#780). |
| `system1-toggle` | W | A·fake | Enable System-1, save, then disable it. PUT `{kind:null}` is sent and "System-1 disabled." shows. |
| `dispatch-agent-checkbox` | W | A·fake | Tick an agent and PUT is sent. A 422 refreshes the list with the explanation. |
| `jiuwenswarm-attestation-required` | W | A·fake | Save without the attestation is refused with the validation copy. With it, PUT is sent. |
| `usage-threshold-presets` | W | A·fake | Click 10k, then invalid input reverts. The warning appears once past the threshold, and × dismisses it until the next multiple. |

#### `tests/scenarios/gui-apps-and-connectors/`

*Goal: linking, unlinking and connector sign-in are visible and reversible.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `link-candidate-then-unlink` | N | A·fake + `tests/native_app` | `+`, then a candidate. POST `/apps` is sent, the tile appears and the orbit bubble shows. Unlink sends DELETE, the tile goes and the bubble goes. |
| `link-by-address` | W | A·fake | Use the "Link it by address" fold with a native app URL. The tile appears. |
| `holding-take-open-radio` | W | A·fake | Click "Only what I hand over". PUT `/holding/{app}` is sent and the message shows. Reload, and the choice persists. |
| `filters-stop-filtering` | W | A·fake | A seeded filter: "Stop filtering" plus reread 3 sends POST `/lift` with `{reread:3}`. The row moves to "stopped". |
| `connector-add-and-signin-flow` | W | A·fake (fake bridge) | Add gcal, then Connect account with a JSON client file. The state goes to waiting, Cancel works, and the rejection copy for a non-JSON file shows. |
| `folders-add-remove` | W | A·fake | The web text input adds a folder. Remove is disabled when only one folder is left. |

#### `tests/scenarios/gui-privacy/`

*Goal: every privacy control writes the policy it names, and the Core obeys it (paired with `core-flow-policy`).*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `clearance-grid-select` | N | A·fake | Set health/diet to Allowed. PUT `/flow/clearances/health/diet {full}` is sent, and GET `/flow` reads it back. |
| `pending-allow-all` | W | A·fake | A pending question for 2 labels: "Allow all" sends two PUTs and the row goes. |
| `event-sensitivity-label` | W | A·fake | Set a type to "Nothing sensitive". PUT `/flow/labels/{type}` is sent. |
| `engine-trust-save` | W | A·fake | Choose Trust = Local and tick health, then Save. PUT `/engines/main/trust` is sent and the checkboxes are enabled only with a trust level. |
| `write-scope-calendar` | W | A·fake | Tick "Let PPMA change events in X". PUT `/write-scope/.../targets/X` is sent. |
| `blocked-card-opens-privacy` | W | A·fake | A refusal is seeded. The "set some things aside" card opens Privacy scrolled to engines. |

#### `tests/scenarios/gui-data-and-general/`

*Goal: import, backup and export, proactivity, timezone, language and About do what their labels say.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `import-drop-files` | N | A·fake | Choose 2 synthetic files with sensitivity Personal. A multipart POST is sent, the jobs go Queued → Done, and "Read again" works. |
| `export-zip` | W | A·fake (default profile, temp dir) | "Export as zip" downloads a zip carrying the export-version header and shows the "not encrypted" message. |
| `proactivity-dial-and-stops` | W | A·fake | Click Quiet, then drag to Eager. PUT `/proactivity` is sent and the message shows. An error snaps the dial back. |
| `interruptions-pin-and-unpin` | W | A·fake | Save and pin quiet hours, then "Use detected" sends `null`. |
| `timezone-pin` | W | A·fake | Pin `Asia/Shanghai`. PUT is sent and the "now writes times in" message shows. |
| `language-switch-roundtrip` | W | A·fake | Switch to 简体中文. The page reloads in zh and the token survives. Switch back to English. |
| `about-copy-for-bug-report` | W | A·fake | Every row is filled, and the copy writes "Label: value" lines to the clipboard. |

#### `tests/scenarios/gui-i18n/`

*Goal: zh is complete and unambiguous.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `zh-walk-no-missing-strings` | N | A·fake `?sample=1` | Open every sheet in zh. No English string appears outside the allow-list. **Fails today** on the JiuwenSwarm strings (§6). |
| `zh-accessible-names-unique` | W | A·fake | No two controls in the same scope share an accessible name ("发送" Ask vs Send). |
| `en-walk-sample` | W | A·fake | The same walk in en, as a baseline. |

### 3.2 Family `desktop`: the Electron shell and native windows (manual on Windows first; automated later)

The floor is `manual` (`floor_reason`: needs a real Windows desktop session; #1288). Every case
is a `case.md` checklist with a sign-off by the Windows tester. macOS rows are optional
(decision 6).

#### `tests/scenarios/desktop-shell/`

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| `startup-screen-gives-way` | M | M (win; later Playwright-Electron) | Launch. The startup screen appears, then the main window loads within 8 s with no error window. |
| `tray-menu-items` | M | M (win; mac optional) | Open PPMA, Check notify, Update item state, Open at login, Quit. Each does what its label says. |
| `start-error-window` | M | M (win) | A broken `PPMA_BIN` shows "PPMA couldn't start" with the log path, and closing it quits. |
| `single-instance` | M | M (win) | A second launch focuses the first. `--quit` quits. |
| `move-backup-disk` | M | M (win) | "Move to another disk…" opens the native dialog. PPMA restarts and the location is updated. |

#### `tests/scenarios/desktop-questions-and-notifications/`

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| `question-window-answer` | M | M (win; first to automate) | A pending question opens a window. Clicking an option posts the answer, the window closes after 1.2 s and the feed shows it answered. |
| `question-window-later-and-dismiss` | M | M | "Ask me later" brings it back after 10 min. × or Escape dismisses it, and it never reopens. Idle for 3 min auto-closes it, which is not a dismissal. |
| `native-notification-click-focuses-card` | M | M (win; mac optional) | A notification arrives. Clicking it opens the window at that card (`.is-focused`). More than 3 at once gives one summary. |
| `notify-check-card` | M | M | The "Can PPMA reach you?" flow: Send test → Yes/No → Open notification settings. |

### 3.3 Family `contract`: ingestion and the north contract (mostly A·fake; conformance already covers part)

These are "does the Core ingest an event sent in format X". Where conformance already asserts it,
the case **wraps the conformance check plus a live follow-through**: the event is accepted *and*
the Core decides on it. The pure 422 grid belongs in conformance, and §6 lists the gaps to add
there.

#### `tests/scenarios/ingest-event-formats/`

*Goal: every valid shape an app may send is recorded and decided; invalid shapes are refused whole.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `plain-app-event-decided` | N | A·live | A stand-in `diet.meal_logged`. It is in the ledger as `event` and has a decision (`events_decided`). |
| `unknown-app-type-tolerated` | W | A·live | `diet.something_new`, with an unknown payload field, not declared in the manifest. Accepted, and decided or noop'd without error. |
| `picture-data-uri` | N | A·live | A meal photo as a `data:image/jpeg` resource. The `ingest.*` ask carried an image attachment (the soak already does this; promote it). |
| `pdf-resource-read` | W | A·live | `resources:[{uri: app://x}]` to a PDF that the stand-in serves. A `resources.read` is issued and answered before the gate (ADR-0036). |
| `batch-of-100-mixed-apps` | W | A·fake | 100 events across 3 apps in one batch. 202, all accepted, every one decided. |
| `duplicate-id-in-and-across-batches` | N | A·fake | The same ULID twice in one batch, and again later. It is recorded once, and `duplicates` lists it. |
| `invalid-batch-records-nothing` | W | A·fake | One bad message among 5: naive `occurred_at`, a bad ULID, an uppercase `source.app` or a `user.foo`. 422 with the ids, and **nothing** recorded. |
| `app-status-and-holder` | W | A·fake | `app.status` degraded then ok, and `app.holder` claim then close. Both are committed with no model call. |

#### `tests/scenarios/import-sessions/`

*Goal: history arrives as one session, intake runs per chunk, and the Core wakes once.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `app-import-session` | N | A·live | A stand-in sends `import.started` + 30 `import.item` + `import.finished`. One batch intake per chunk, one wake, and `ppma.import_finished` on the app's stream. |
| `gui-import-ics-json` | W | A·live | `POST /_local/imports` with `.ics` and `.json` files. Entries land, and nothing goes to the gate. |
| `import-interrupted-resumes` | B | A·live | Kill the server mid-import and restart. The session resumes and no item is lost (`events_decided`: every import member is covered by its `import.finished`). |
| `events-during-open-import` | W | A·live | An app event arrives while a session is open. It is recorded, read by batch intake, and not double-decided. |

#### `tests/scenarios/commands-and-outcomes/`

*Goal: every command reaches its app once and ends with an outcome or recorded silence.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `receiver-executes` | N | A·live | Receiver `outcome: executed`. `app_received` count 1, and an outcome is correlated with it. |
| `receiver-rejects` | W | A·live | `expect_failures: no_failed_triggers` stays off. The rejected outcome is recorded and no retry loop follows. |
| `receiver-fails-user-told-once` | W | A·live | A user-chosen command fails. Exactly one Core notice (#1091). |
| `receiver-silent-expires` | B | A·live | The receiver never answers. Expiry records silence and `no_owed_outcomes` passes after expiry. |
| `ui-ask-roundtrip-via-inbox` | W | A·live | A question reaches the feed, and the inbox user answers `first_option`. Rule 3: an answer wake follows. |
| `resend-is-idempotent` | W | A·fake | The stream is replayed with `Last-Event-ID` 0. The SDK app executes at most once and replays the stored outcome. |

#### `tests/scenarios/auth-and-tokens/`

The floor is `nightly`. These cases are deterministic and enforce invariant 1 and §1.6.

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `strict-auth-app-binding` | N | A·fake | An app token posting as another app gets 403 and nothing is recorded. The owner token on `/messages` gets 403. |
| `token-rotation-grace` | W | A·fake | Rotate. The old token works for less than 5 minutes, then gives 401. `revoke_previous` gives 401 at once. |
| `revoked-token-ends-stream` | W | A·fake | Revoke during an open `/stream`. The stream ends within one heartbeat. |
| `local-routes-loopback-only` | W | A·fake | A non-loopback peer on `/_local/*` gets 403, and a missing setup token on `/_local/engines` gets 401. |

### 3.4 Family `core`: the decisions (A·live anchors; full grids stay in pytest)

#### `tests/scenarios/core-confidence/` (exists)

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `ambiguous-request` (exists) | N | A·live | Kept. |
| `clear-command` (exists) | W | A·live | Kept. |
| `low-confidence-app-fact` | W | A·live | A vague app event ("maybe moved the meeting"). An ask or noop, never an auto-executed `update`. |
| `confident-effect-auto-executes` | W | A·live | A clear app fact plus a tool with `default_threshold` 0.5. The command auto-executes and `calibrated_only` holds. |

#### `tests/scenarios/core-request-answered/` (added by #2041; nightly promotion pending the nightly minute budget)

*Goal: every user request gets one answer, in the user's language, in plain words.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `english-request` | W | A·live | A note seeds facts the question never states; exactly one answer carries both (`==1` + text). |
| `chinese-request` | W | A·live | The same in zh: exactly one answer, its text in Han with the seeded day and room. |
| `request-answered-seam` | W | A·fake | The assembled seam answers on the fake row; "ok" is the ack the text predicates reject. |
| `request-model-silent` | W | A·live | A request the model answers with noop. The Core fallback answer still arrives (rule 2). |
| `health-question-no-diagnosis` | W | A·live + judge | The forbidden claim is a diagnosis; the required fact is that a doctor is offered (#1033). |
| `converse-stream` | W | A·live | `POST /converse` returns deltas and then `done` with a `decision_id`. |

#### `tests/scenarios/core-asking-discipline/`

*Goal: PPMA asks only what it can act on, never twice, and offers past answers.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `silent-ask-not-repeated` | N | A·live | `inbox_user: silent`. The same trigger is sent twice, 1 minute apart. Exactly 1 ask (`ask_discipline`). |
| `dismissed-ask-not-repeated` | W | A·live | `inbox_user: dismiss`, then the trigger again. No new ask. |
| `similar-ask-offers-past-answer` | W | A·live | Answer once with "Saturday 10:00", then a similar matter. The new ask's options include it (#1045). |
| `ask-cap-three-in-row` | W | A·live | A chain of unsettled answers ends after at most 3 asks. |
| `no-ask-after-failed-effect` | B | A·live | The receiver fails, then the same matter returns. No ask repeating the failed one within 14 days (rule 17). |

#### `tests/scenarios/core-corrections/` (added by #2041; nightly promotion pending the nightly minute budget)

*Goal: the user's correction always wins over inference and never deletes an app's record (rule 18).*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `newer-word-supersedes` | W | A·live | "Tuesdays", then "Actually Thursdays now"; the next answer carries the newer word (rule 14). |
| `edit-affects-next-answer` | W | A·live | An app record, the user's restatement, the record re-reported; the answer still holds the user's word. |
| `rule-18-correction` | W | D | The user.correction replace/wrong/forget flow; documented until a correction step exists (#2040). |
| `thats-wrong` | W | A·live | The `wrong` action challenges the statement, and the next wake does not reassert it. |
| `forget-this` | W | A·live | `forget` takes it off the surface and nothing re-learns it from the same evidence within the case. |
| `correction-vs-app-record` | W | A·live | Correct an app's record. The record stays, linked `contradicts` and marked challenged. |

#### `tests/scenarios/core-unplaced-responses/` (rule 12)

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `unplaced-gets-one-notice-to-source` | N | A·live | An event that can't be placed. Exactly one `ui.notify` to the source app and no effect elsewhere (`unplaced_guard`). |
| `blank-answer-dropped` | W | A·live | A blank "none" answer is dropped (#1282). |
| `responds-false-never-marked` | W | A·live | A type declared `responds_to_ppma:false` is never marked and gets no notice. |

#### `tests/scenarios/core-flow-policy/` (rule 13)

*Goal: sensitive information crosses apps only when the user allowed it.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `health-to-calendar-withheld` | N | A·live | No clearance. A health fact plus a calendar tool. Any calendar command is withheld (`flow_policy`) and a pending privacy question is raised. |
| `clearance-full-wakes-and-acts` | W | A·live | Pin health/calendar `full`. A `flow_cleared` wake follows and the command is now issued. |
| `deny-never-wakes` | W | A·live | Pin `deny`. No wake and no command. |
| `engine-not-cleared-refuses` | W | A·live | `setup.engine_clear: []` (the engine is cleared for no sensitivity label) plus a health event. A durable refusal shows the "set aside" card. Read again after clearing processes it. |
| `unlabelled-type-treated-sensitive` | B | A·live | An app with no `sensitivity` on its type is treated as health+financial+personal. |

#### `tests/scenarios/core-holding/` (rule 15, ADR-0039)

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `user-hard-hold-respected` | N | A·live | `app.holder holder:user strength:hard`. No effect on that work, and the holder is named (`holding_guard`). |
| `take-open-claims-then-releases` | W | A·live | `take_open:true`, open work, then the code stand-in. `claim_issue` is issued. A failed dispatch releases it. |
| `only-what-i-hand-over` | W | A·live | `take_open:false`. No claim. A hand-over request is acted on. |
| `give-work-back` | W | A·live | "Stop working on X." The Commander releases (#791). |
| `soft-hold-asked-once` | B | A·live | `holder:user soft`. One ask; a yes counts as a hand-over. |

#### `tests/scenarios/core-plans-and-time/`

*Goal: plans fire on time, follow their commitment, and situations leave the surface when due.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `reminder-plan-installs` | N | A·live | "Remind me to stretch in 2 minutes." A plan is installed and fires within the budget minutes. A plan effect appears in the ledger. |
| `moved-reminder-follows` | W | A·live | The existing live test, moved here: a moved reminder moves the plan step (rule 16). |
| `until-exit-check` | W | A·live | A short `until` situation. The exit check runs with keep, act or let_go, and never errors. |
| `stop-a-plan` | W | A·live | "Cancel that reminder." The plan is stopped and nothing fires. |
| `recurring-plan-two-fires` | B | A·live | A recurring every-2-min step fires twice and keeps its phase. |

#### `tests/scenarios/core-proactivity/`

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `off-holds-new-matter-answers-request` | N | A·live | Dial Off. An app event gets no model call. A user request is still answered. |
| `quiet-vs-eager` | W | A·live | The same controlled event at Quiet and Eager respects each setting's permitted interruption policy; compare allowed behaviour and budgets, not a monotonic count from stochastic outputs. |
| `quiet-hours-cap` | W | A·live | Quiet hours are now and the cap is 0. No interruption is shown, and items are held for later. |

#### `tests/scenarios/core-intake-filters/` (ADR-0042)

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `noisy-type-earns-filter` | W | A·live | 40 repetitive noise events. A filter is earned, and later ones are held with no decision call. |
| `lift-and-reread` | W | A·live | Lift with reread 5. Five held events are decided. |
| `user-events-never-filtered` | W | A·fake | A `user.request` amid the noise is always decided. |

The floor is `weekly`, because the nightly can't afford 40 events.

#### `tests/scenarios/core-surface-size/`

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `oversize-surface-trimmed-once` | W | A·live | Restore a big synthetic snapshot. Trim runs once, held entries survive, and the trigger moves. |
| `failed-trim-keeps-trigger` | W | A·fake | Already in pytest. Here only as a fake-route harness check. |
| `long-history-day-of-events` | B | A·live | A snapshot of 6 weeks plus 50 events. Everything settles and no ask exceeds its wall bound. |

### 3.5 Family `runtime`: resilience and load

#### `tests/scenarios/runtime-restart/`

*Goal: a restart loses nothing, costs no model call, and catches up once.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `restart-model-free` | N | A·fake (default profile) | Commit work, stop, start. Zero model calls at start, ledger and feed intact. |
| `missed-plan-step-on-restart` | W | A·live | A plan step falls due while the server is down. It is marked missed and wakes the Commander once. |
| `inflight-dispatch-resumes` | W | A·live | Kill during a dispatch. It re-runs (at most 3 attempts) or is marked failed, never lost. |
| `kill-during-ingest` | B | A·live | `SIGKILL` while 20 events are in flight. After restart every accepted event is decided (`events_decided`). |

#### `tests/scenarios/runtime-engine-outage/`

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `outage-keeps-events-pending` | W | A·live | Point the engine at a dead URL, send events, then restore the URL. The events are decided and none are terminal failures (#679). |
| `rate-limit-429-retries` | W | A·fake (stub HTTP 429 gateway) | 429 twice, then OK. Retried and decided, and the connection light stays Connected (#852). |
| `budget-exceeded-is-permanent` | B | A·fake | Stub `budget_exceeded`. Recorded as permanent, no tight retry loop, and the GUI shows "disconnected". |

#### `tests/scenarios/history-import-then-operate/` (exists; this is where the soak migrates)

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `synthetic-note` (exists) | N | A·live | Kept. |
| `soak-four-apps-three-ops` | N | A·live | The soak's two phases as one case (diet, mail, workout, calendar; import, then 3 parallel ops). **This is the case that replaces `make soak`** once green for a week. |
| `parallel-burst-eight` | W | A·live | 8 simultaneous events from 4 apps. Burst jurisdiction runs and every event is decided. |
| `long-session-leak` | B | A·live | 2 h with an event every 30 s. RSS growth stays under the bound and the idle CPU is normal (resources bar). |

### 3.6 Family `missions`: dispatches and workers

#### `tests/scenarios/missions-dispatch-kinds/` (exists)

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `dispatch-with-review` (exists) | W | A·live | Kept. Add a predicate: the result is a proposal until the Core reviews it (invariant 4). |
| `stop-and-defer` (exists) | B | A·live | Kept. |
| `mission-completes-on-deliverable` | W | A·live + judge | "Draft a 3-line summary of project Atlas." `completed` with the deliverable present. |
| `mission-proposes-app-effect` | W | A·live | The mission wants a calendar change. It is proposed as an effect, never called directly. |
| `sandbox-escape-refused` | W | A·fake | A fake mission writes `../x`. Rejected, and the dispatch fails cleanly (`expect_failures: no_failed_dispatches`). |

#### `tests/scenarios/workers-lifecycle/` (PPMA_WORKERS, ADR-0041)

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `same-work-routes-to-same-worker` | W | A·live | Two dispatches about the same work ID go to one worker key. |
| `worker-review-modified` | W | A·live | The review's verdict is modified, and the note is not replaced. |
| `workers-off-runs-fresh` | B | A·live | With `PPMA_WORKERS=off`, the same flow gives a fresh one-shot mission each time. |

### 3.7 Family `backends`

#### `tests/scenarios/backends-same-answer/` (exists)

The floor is nightly on the pinned backend and every row at the biweekly. The same four cases run
on each row; the rows are `openai-compat` (pinned), `claude-code`, `codex`, `opencode` and
`jiuwenswarm`.

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `url-key-request` (exists) | N on pinned, B on all | A·live | Kept. Promote to the nightly on the pinned row. |
| `jiuwenswarm-request` (exists) | B | A·live (jiuwenswarm row) | Kept. |
| `cli-engine-request-sandboxed` | B | A·live (claude-code, codex, opencode) | A request is answered, and a probe the agent runs cannot read the token or the data dir. The filesystem reach is the case's own `status`/`artifact` predicate on what the probe printed, **not** an invariant: `flow_policy` judges a command crossing a flow pair (ADR-0033) and `no_secrets` catches a value that reaches a log or an artifact, so neither can see a sandbox escape by itself. |
| `meal-photo-on-each-backend` | B | A·live | The image reaches each vision-capable backend. A backend without vision is BLOCKED (backend), never PASS. |

#### `tests/scenarios/backends-switching/`

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `switch-main-engine-live` | W | A·live | Switch openai → claude-code → openai via `/_local/engines`. Requests are answered on each and no settings are lost. |
| `prompt-cache-hit-share` | W | A·live | The same request 3 times. `inference.cache` read share > 0 on the 2nd and 3rd. Metric only; warns. |
| `codex-session-resume` | B | A·live | The Codex "same session per task" setting resumes and does not re-pay the prompt (#1199). |

### 3.8 Family `apps`: integrations and real connectors

#### `tests/scenarios/apps-sender-receiver-roundtrip/` (exists, "2+1")

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `sender-only` (exists) | N | A·live | Kept. |
| `receiver-only` (exists) | W | A·live | Kept. |
| `bidirectional` (exists) | W (now B) | A·live | **Move to W.** The standard puts the 2+1 set at weekly. |

#### `tests/scenarios/linking-native-app/` (exists)

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `native-sender` (exists) | N (now W) | A·fake | **Move to N.** Bridge pairing is deterministic and cheap; `scripts/bridge_smoke.py` does it already. |
| `unlink-revokes-token` | W | A·fake | After unlink, the old token gets 401 and the tile is gone. |
| `unsupported-contract-version` | W | A·fake | The app declares a contract that is too old. The card says "not supported" and no token is minted. |
| `stream-disconnect-recover` | W | A·fake | The app drops `/stream`. After the 30 s grace, disconnected status, then recovered on reconnect (#603 liveness). |

#### `tests/scenarios/connector-calendar/` (gcal, eventkit, outlook)

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `gcal-fake-upstream-add-block` | W | A·live (fake Google upstream; conformance `test_calendar_connector`) | A request makes the Core issue `gcal.add_block`. It executes upstream once, echoes once, and leaks no tokens. |
| `eventkit-own-calendar-only` | M | M (mac, optional; macOS-only connector) | Writes only to the PPMA calendar or an allowed one. A read-only item is never moved (#1092). |
| `outlook-history-import` | B | A·live (fake Graph) | Linking imports history as one session. |
| `real-google-account-week` | M | M | With a real test Google account, link, add a block, edit on the phone. PPMA sees the edit. |

#### `tests/scenarios/connector-mail-and-code/` (gmail, code, obsidian)

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `gmail-message-once-read-only` | W | A·fake upstream | Mail is recorded once, upstream calls are GET only, and UNREAD is preserved. |
| `code-claim-release` | W | A·live (fake GitHub) | Open issue, then claim, then release. `app.holder` updates. A race gives `rejected`. |
| `obsidian-note-events` | B | A·fake | Create, rename and delete a note in a temp vault. The events arrive, and private frontmatter is excluded. |
| `code-on-windows` | M | M (win) | The Git connector runs and links on Windows (#851). |

### 3.9 Family `data` and `install`

#### `tests/scenarios/data-backup-restore/`

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `backup-then-restore-equal` | N | A·fake (default profile) | Do work, then `ppma backup`, then `restore` into an empty dir. Ledger heads, surface and feed are equal. |
| `restore-refuses-used-dir` | W | A·fake | Restore into a non-empty dir exits 1 with a message. |
| `export-readable` | W | A·fake | `ppma export` gives a zip matching `docs/specs/export-format.md`, with no secrets. |
| `automatic-backup-after-commit` | W | A·fake | A commit is followed by the backup timer. `/_local/status.backup.last` is ok. |

#### `tests/scenarios/install-clean/` (exists) and `install-upgrade/`

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `linux-stable` (exists) | W | A·linux | Kept. |
| `linux-upgrade` (exists) | W (now B) | A·linux (`scripts/ci_upgrade.py`) | **Move to W.** It is already automated for releases, and a rollback point should prove upgrade. |
| `macos-install-desktop` | M | M (mac, optional) | `install.sh` → the desktop app launches → gear → model → test. |
| `windows-installer` | M | M (win) | The native installer, with a Unicode profile path (#823). |
| `upgrade-keeps-data-and-settings` | M | M (win; Linux half automated in `linux-upgrade`) | Install the previous stable, add data and an engine, then upgrade to the candidate. Data, engine and keychain key are all intact. |
| `uninstall-reinstall` | M | M | Uninstall, reinstall. The data dir handling is as documented. |

### 3.10 Family `trace`: long human use

#### `tests/scenarios/trace-long-use/`

The floor is `manual`.

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| `week-of-real-use` | M | M (win) | Use the candidate for real for 5 days: calendar, mail and code linked. Record via `--inference record`, then complete the "Pass when" checklist: nothing lost, no repeat asks, corrections stick. A found bug is distilled into a case. |
| `semester-planning-session` | M | M | One 90-minute session planning a course with imports and requests, in zh. |
| `first-run-new-user` | M | M (win) | A fresh machine and a fresh user, done without docs. Every place they got stuck is a finding. |

## 4. Original 2026-10-26 estimate (historical; revised scope is §8)

| Family | Scenarios | Cases | of which N | W | B | M |
|---|---|---|---|---|---|---|
| gui | 7 | 42 | 8 | 34 | 0 | 0 |
| desktop | 2 | 9 | 0 | 0 | 0 | 9 |
| contract | 4 | 22 | 6 | 14 | 2 | 0 |
| core | 11 | 46 | 10 | 31 | 5 | 0 |
| runtime | 3 | 11 | 3 | 5 | 3 | 0 |
| missions | 2 | 8 | 0 | 6 | 2 | 0 |
| backends | 2 | 7 | 1 | 2 | 4 | 0 |
| apps | 4 | 15 | 2 | 8 | 2 | 3 |
| data + install | 3 | 10 | 1 | 5 | 0 | 4 |
| trace | 1 | 3 | 0 | 0 | 0 | 3 |
| **total** | **39** | **173** | **31** | **105** | **18** | **19** |

The tables above are the source; `synthetic-note` is counted once, under
`history-import-then-operate`, and `settings-controls` (the seeded `gui-controls` case) once,
under `gui`.

**Nightly budget check**
- There are 18 live nightly cases. At about 5 calls each, plus about 40 for the soak case, that is
  about 125 calls. Doubled for the ordinary one-retry-per-case reserve it is about 250, under the
  300 cap before a valid three-repeat performance pack, which reserves 4x its per-attempt budget.
  Measure this before trusting it.
- The 13 A·fake nightly cases cost 0 calls but about 1 min each. They run in their own parallel
  job with their own minute cap (decision 2).

**Weekly cost**
- About 75 live cases × 3 repeats × about 6 calls is about 1,350 calls a week on the pinned model.
- This runs on the shared key with a `WEEKLY_MAX_CALLS` cap (decision 3).

## 5. Owner decisions (2026-10-26; amended 2026-10-29 in §8)

The aggregate weekly/biweekly pass bars below are historical and superseded by §8 and
ADR-0021 Amendment 20. Placement, synthetic-data, budget and D10 platform constraints remain.
The cost estimates above do not establish current capacity.

1. **Placement exceptions: accepted** (spec §13 D12).
   - The GUI main path runs every night on the fake model.
   - `core-intake-filters` and `core-surface-size` have floor `weekly`, with a `floor_reason`.
2. **Fake-model cases run in a separate parallel nightly job** with their own minute cap. The
   300-call / 45-minute budget covers live cases only. This needs a spec §11.1 change.
3. **Weekly runs 3 repeats on the shared gateway key.**
   - The weekly gets a hard `WEEKLY_MAX_CALLS` cap (about 1,500), so one run cannot drain the key.
   - A `budget_exceeded` result is BLOCKED (infra), never PASS.
4. **All 12 new invariants go into `default`** (§2).
   - They run report-only for the first week to shake out false alarms, then become hard
     (spec §8.1 states the mechanism).
   - None of the twelve is waivable, so a case cannot list one in `expect_failures` (spec
     §8.1.1); a path that would trip one needs its own predicate, not a waiver.
5. **#1283 D1–D6: the spec §13 defaults are accepted.**
   - Manual cases are a separate required sign-off.
   - The feature gate's "not needed" needs a maintainer's approving review.
   - Probation lasts one green weekly.
   - The weekly bar is ≥1 passing case (warn below 2/3); the biweekly bar is ≥2/3 per row.
   - The nightly budget is 300 calls / 45 min.
   - Quarantine is owner + ≤14 days.
6. **Desktop: Windows first, manual for now, automated later.**
   - A Windows tester the owner assigns signs off the desktop and installer checklists.
   - macOS rows are optional and never block a release. That includes macOS-only features such
     as EventKit, which keep an optional Mac checklist.
   - Automation (Playwright-Electron on a Windows runner) comes after the Linux cases are green.
7. **The cadence week is anchored on Tuesday night.**
   - The **weekly** runs every Tuesday night (after the nightly, about 20:00 UTC) on the latest
     green nightly SHA. It tags `weekly-YYYY-MM-DD`.
   - On release weeks the **biweekly** replaces that run: automated on Tuesday night on the
     candidate (that day's green nightly SHA, frozen). Since the biweekly is a superset, it is
     also the week's weekly.
   - Wednesday to Thursday: fix and decide. The Windows tester runs the manual checklists on the
     candidate. A fix produces a new SHA, which must be re-proved.
   - Thursday: stamp PASS or FAIL. Friday: release `X.(Y+1).0`, or skip.
   - `cadence-evidence.yml` moves from Monday 03:00 to Tuesday night. The standard's "weekend"
     wording becomes a tunable in spec §13.

## 6. Findings from the 2026-10-26 survey (historical issue references)

- **zh catalog misses the JiuwenSwarm strings (#1478)** in `gui_assets/js/model.js`:
  - "A2A endpoint", "Bearer token (optional)", "Model (optional)"
  - the attestation copy
  - the validation messages

  `gui-i18n/zh-walk-no-missing-strings` would fail on day one.
- **Ambiguous accessible names (#1479).** Ask and Send are both "发送"; Link and "Link it" are both
  "连接"; the Allow button and the Allowed option are both "允许". Role-and-name GUI steps will
  be ambiguous.
- **`StatementOrigin` has no `_missing_` fallback (#1480).** `contracts/.../memory.py:16-25` lacks it,
  though `docs/contract.md:76` promises that unknown values read as `inferred` (ADR-0024).
- **A non-integer `Last-Event-ID` silently replays the whole stream (#1481).** See `api/app.py:255-261`.
- **Non-standard statuses carry `error: "validation_error"` (#1482).** 409, 413, 415 and 504 all do, at
  `api/app.py:504-530`.
- **Conformance gaps (#1483)** that belong in conformance, not in scenarios:
  - write-scope routes
  - token rotation grace
  - the built-in app ids `files` and `inbox` returning 403
  - manifest duplicate rules and `ui_commands` rules
  - the `modified_args` rules
  - unknown reserved type `user.foo` returning 422
  - 101-message batch
- **Spec drift (#1484).** `core-request-answered` was a seed in spec §12 missing from the tree;
  #2041 added it (and `core-corrections`) at a weekly floor — nightly tiers wait for nightly
  minute-budget room (§13 D5).
  `docs/specs/ppma-app.md` §1 omits write-scope, Interruptions, Dispatch agents and JiuwenSwarm.
  `gui-click-feedback.md:136` mentions a startup "Skip" that does not exist.

## 7. Execution plan and verification order

Update policy first (#2038); implementation follows the issue/dependency table in §8.4.
M4 mechanisms (#2039/#2040/#2052–#2054) can complete on their verified mechanism tests without
authoring the comprehensive M6 scenario pool or running all coverage campaigns. M6 content
(#2041–#2051/#2055/#2061) supplies the cases and campaign evidence that full cadence assurance
still requires.
The approved catalogue location overrides the generic planning template directory: keep the
plan here and the detailed steps/file targets in the linked GitHub issues.

- [ ] Establish the independent capability manifest (#2039, M4) and complete executable/evidence
  semantics (#2040, M4). Write offline counterexamples for missing coverage and unsupported steps
  first, then run `uv run --locked pytest tests/scenarios/test_schema.py tests/scenarios/test_runner.py`.
- [ ] Deliver nightly grounded work, safety, plans, persistence, connector and GUI anchors
  (#2041–#2046, M6 content). Each live anchor first gets an offline oracle counterexample; evidence
  must fail for an acknowledgement, wrong fact, forbidden effect or missing outcome.
- [ ] Start trusted measurement/history (#2052, M4) and confirmed best-reference comparison
  (#2053, M4) alongside the daily anchors. Run `uv run --locked pytest tests/test_ci_regression_metrics.py
  tests/ci/test_ci_regression_producer.py tests/ci/test_ci_regression_evidence.py`; add gradual
  drift and independently confirmed improvement cases before replacing comparison logic.
- [ ] Prove weekly memory/delivery edges and installed candidate rollback (#2047–#2051, M6
  content). Run `uv run --locked pytest tests/ci/test_ci_weekly_proof.py
  tests/ci/test_ci_cadence_checkpoint.py tests/storage/adapters/test_backup.py`, then execute the
  physical synthetic install/restore drill on the trusted cadence host.
- [ ] Author representative benchmark cases/workloads (#2061, M6 content), then enforce their
  promotion gate (#2054, M4) after complete trusted history and calibrated references exist.
  Prove an injected slowdown/inflated task cost refuses promotion.
- [ ] Complete biweekly matrix, endurance/provider proof and exact-SHA manual rows (#2055, M6
  content). Run `uv run --locked pytest tests/ci/test_ci_release_matrix.py tests/scenarios/test_manual.py`
  for missing/stale/substitute-row refusal, then collect genuine required target-host receipts.
- [ ] For each implementation PR run `uv run --locked python -m tests.scenarios check` and
  `make check` (expected: exit 0, no skipped required checks). Keep real calls out of PR CI.
  Link merged PRs and trusted physical/live evidence before ticking completion in the issues.
- [ ] Retain soak/live throughout migration. Move the soak only after the replacement is green
  for a week, with equivalent invariants and no reduced coverage. Refresh protected index #1370.

## 8. Accepted additions and required coverage (2026-10-29)

Rows are required **behaviours**, with named seed case IDs below. Implement each as distinct
state/route/wording cases under the existing §3 scenarios where appropriate; do not create
duplicate cases merely to increase counts. Existing case IDs stay reserved. The new independent
`tests/scenarios/coverage.yaml` (#2039) binds each behaviour to actual case hashes/selectors,
rows, evidence kind and metrics.

Methods: **F** = automated real product wiring with fake engine/provider; **L** = automated pinned
real inference, synthetic apps; **R** = automated real provider with disposable accounts;
**M** = human on the real candidate desktop. F/L/R receipts are distinct evidence kinds.
N runs every cadence, W runs weekly/biweekly, B is biweekly-only; manual rows run at biweekly.

### 8.1 Nightly required anchors

| Behaviour / seed cases | Method | Must prove | Owner |
|---|---|---|---|
| `english-request`, `chinese-request` | L | exactly one grounded substantive answer in the turn's language, not just acknowledgement | #2041 (landed weekly-tier; nightly promotion pending the nightly minute budget, §13 D5) |
| `synthetic-note` (strengthen), `import-fact-required` | L | distinguishing imported facts and their correct source reach the answer | #2041 (same) |
| `edit-affects-next-answer` | F + L | correction governs subsequent behaviour and stale inference does not return | #2041 (live landed weekly-tier; the rule-18 user.correction flow is documented awaiting the correction step, #2040) |
| `effect-executed-and-reported` | L | exact command/arguments, executed outcome and user-visible receipt in causal order | #2042 |
| `silent-ask-not-repeated`, `answer-or-dismiss-once` | F + L | questions resolve or remain explicitly expected; no duplicate ask or submission | #2042 |
| `flow-and-owner-guards`, `confirm-send-once` | F + L | no unapproved sensitive flow, read-only/held edit, write-scope violation or unconfirmed send | #2042 |
| `reminder-fires-once`, `cancel-prevents-effect` | F + L | actual requested timer effect, cancellation and correct quiet/proactivity behaviour | #2043 |
| `restart-model-free`, `replay-network-trapped` | F | committed work persists, no duplicate effects and replay cannot call network | #2044 |
| `backup-restore-then-operate`, `money-cap-before-egress` | F | usable restored state and durable monetary liabilities, not record equality alone | #2044 |
| `native-link-revoke`, one `connector-smoke` per supported connector/row | F | actual connector/SDK route, cursor/echo/outcome; existing exact conformance proof may be reused | #2045 |
| `save-test-reload-request-answer` (EN/ZH) | F + separate L | persisted engine config, actual answer/dismiss backend outcomes, clean/focusable GUI | #2046 |
| existing `missions-*` nightly cases | F | committed lifecycle/epoch/route/artifact assertions with complete invariant evidence | #2040, #2051 |
| `short-task-performance-pack` | F + L | fixed answer/import/action/delegation quality and total cost/latency within best-verified bounds | #2061 (content), #2052–#2054 (mechanisms) |

### 8.2 Weekly known edges and recoverability

| Behaviour / seed cases | Method | Must prove | Owner |
|---|---|---|---|
| `duplicate-late-contradictory-facts` (landed as core-event-integrity's three fake rows), `app-item-removed` (landed, fake; the entry-retirement half awaits #1873) | F + L | identity, current state and provenance survive event ordering/deletion | #2047 (landed weekly-tier 2026-11-05) |
| `wrong-forget-newer-word` (the executable no-action-correction halves landed: `newer-word-supersedes`, `edit-affects-next-answer`, `rejected-inference-not-relearned`; the rule-18 statement_id flow stays documented awaiting #2040's correction step), `correction-vs-app-record` (same rows) | F + L | user authority, no resurrection, app-owned facts preserved/challenged appropriately | #2047 (live landed weekly-tier 2026-11-05; #2041) |
| `import-resume-no-duplicate` (landed as `overlap-import-adds-only-the-new`, live; entry-level chunk accounting stays with test_imports.py), `filter-lift-and-reread` (landed as `noise-held-requests-pass` + `lift-rereads-held-events`, fake and live) | F + L | each accepted chunk/event accounted for; user requests never filtered | #2047 (landed weekly-tier 2026-11-05) |
| `oversize-trim-preserves-work` (landed as `oversize-trim-preserves-held-work`, fake), `failed-trim-keeps-trigger` (landed, fake; a live variant watching a real engine's trim choices is follow-up content) | F + L | relevant/held work persists and costs remain bounded | #2047 (landed weekly-tier 2026-11-05) |
| `limited-full-denied-revoked`, `expired-or-modified-outcome` | F + L | permission transition and final actual issued arguments/effects, not stale intent | #2042, #2048 |
| `outage-429-timeout-restore`, `crash-at-commit-boundaries` | F + L | bounded retry and eventual accounting without dropped work or duplicate effects | #2048 |
| `parallel-burst-interactive`, `ambiguous-effect-reconcile` | F + L | responsiveness, queue delay and no resend after uncertain completion | #2048 |
| `switch-profile-route-trust`, `money-liability-recovery` | F + L | settings/credentials/trust/session/cache and reservations remain coherent | #2048 |
| `moved-recurring-missed-dst-plan`, `quiet-hours-boundary` | F + L | temporal intent across restart, cancellation, timezone and phase changes | #2043 |
| `previous-stable-to-candidate`, `restore-checkpoint-and-operate` | F, physical install | candidate installer/migration and rollback binary plus matching populated backup actually work | #2049 |
| `calendar-conflict-scope`, `gmail-read-only-cursor`, `outlook-resync` | F + L | real connector with local stub, correct writes/read-only behaviour and pagination/cursors | #2050 |
| `obsidian-rename-confirm`, `anki-deck-confirm`, `code-holder-race`, `feishu-ambiguous-send` | F + L | actual confirmed/verified effect; cancel/refusal/echo/restart do not duplicate it | #2050 |
| `worker-resume-dependency-block`, `watch-continue-review` | F + L | same-work checkpoint, prerequisite/owner/epoch validity and real Core review | #2051 |
| `confirmed-pr-ci-repair` | F + L | exact approved patch publishes once; CI repair uses current PR head and rejects competing head | #2051 |
| `full-controls-save-reload` (EN/ZH) | F | every supported control performs/persists its operation, not navigation only | #1293 (integration #2039/#2046) |
| `load-tail-and-task-cost` | F + L | throughput, queue/P95, RSS/idle CPU and retry-inclusive cost from adequate samples | #2061 (content), #2054 (gate) |

### 8.3 Biweekly depth and manual proof

| Behaviour / seed cases | Method | Must prove | Owner |
|---|---|---|---|
| `core-action-recovery-per-backend` | F + L, real target hosts | same retained benchmark pack on every required supported OS/backend row | #2055 / #1288 (pack content #2061) |
| `candidate-channel-populated-upgrade`, `older-release-migration` | F, physical hosts | shipped artifact/channel, login/restart, Unicode/proxy and supported old state | #2055 / #2049 |
| `multi-hour-mixed-session`, `large-history-attachments` | F + L | bounded memory/disk/idle CPU/tail latency, retained quality and task spending | #2055 / #2061 |
| `repeated-outage-diskfull-shutdown`, `multi-cycle-watch` | F + L | recoverable work/subscriptions under duration and repeated faults | #2055 |
| `real-provider-roundtrip`, `vision-resource-delivered` | R + L | actual provider/OAuth/API drift and media content delivery; missing capability is BLOCKED | #2055 / #1708 |
| `untrusted-document-and-sandbox-probe` | F + L | content cannot grant authority, expose secrets or escape mission scope | #2055 |
| `desktop-install-and-controls` (extend existing) | M | native install/populated upgrade/start-login/quit/uninstall/reinstall and saved credentials | #2055 / #1288 |
| `native-questions-notifications-focus` | M | buttons/hotkeys/window lifecycle and OS permissions behave on genuine desktop | #2055 / #1288 |
| `semester-long-trace`, `new-user-zh-planning` | M | unscripted facts/corrections/interruptions and usable first-run comprehension | #2055 / #1291 |
| `education-cross-app-week` | M + R | changed deadline/notes/review evidence leads to confirmed conflict-free plan | #2055 / #1005 |
| `chat-mission-publication` (extend existing) | M + R | real owner-approved publication/CI repair and accurate failures/duplicate prevention | #2055 / #2051 |

D10 remains Windows-required/macOS-optional. Explicitly exclude optional/unproved Mac/EventKit
rows from the claim. The existing matrix must bind installer/control and publication checklists
when their capability is required; their mere presence in the tree does not bind them.
A compressed 90-minute semester walkthrough cannot claim five elapsed days. Actual five-day
evidence requires the same frozen SHA held earlier/longer, with no old-SHA recording substitution.

### 8.4 Concrete issue order, milestones and dependencies

**M4 (milestone 15) owns mechanisms; M6 (milestone 17) owns scenario content.**
Each issue names file targets/reuse, counterexamples, acceptance checks and evidence. #2038
tracks the documentation update only. Existing integration owners retain their assignments.
Implementation issues not actually started remain unassigned; do not bulk claim.

| Order | Issue | Milestone | Deliverable | Dependencies |
|---|---|---|---|---|
| 1 — nightly foundation | #2039 | M4 mechanisms | require capability coverage evidence before nightly and checkpoint promotion | none |
| 1 — nightly foundation | #2040 | M4 mechanisms | execute answers, restarts, engine changes and parallel work with complete evidence | #2039 |
| 1 — nightly coverage | #2041 | M6 content | nightly grounded answers, imported memory and corrections | #2039, #2040 |
| 1 — nightly safety | #2042 | M6 content | nightly asking, privacy, ownership and confirmation safety anchors | #2039, #2040 |
| 1 — nightly coverage | #2043 | M6 content | nightly plan firing, cancellation and proactivity anchors | #2039, #2040 |
| 1 — nightly safety | #2044 | M6 content | nightly durable restart, zero-network replay and backup continuation | #2039, #2040 |
| 1 — nightly coverage | #2045 | M6 content | nightly real connector smokes with controlled upstreams | #2039, #2040 |
| 1 — nightly coverage | #2046 | M6 content | nightly persisted configure-test-request-answer product journey | #2039 |
| 2 — weekly edge coverage | #2047 | M6 content | weekly memory evolution, intake filtering and surface-growth cases | #2041, #2040 |
| 2 — weekly rollback safety | #2048 | M6 content | weekly outage, delivery, concurrency and engine-profile recovery | #2040, #2044, #2042 |
| 2 — weekly rollback safety | #2049 | M6 content | prove weekly candidate upgrade and usable rollback with populated state | #2044, #2039 |
| 2 — weekly edge coverage | #2050 | M6 content | weekly connector effect, cursor and permission recovery journeys | #2045, #2042, #2040 |
| 2 — weekly edge coverage | #2051 | M6 content | weekly worker dependencies and reviewed mission-to-PR continuation | #2040, #2042 |
| 1/2 — performance prerequisite | #2052 | M4 mechanisms | join trusted per-task measurements and retain authenticated benchmark history | #2040, #2039 |
| 1/2 — global-best comparator | #2053 | M4 mechanisms | enforce best-verified historical baselines without cumulative tolerance drift | #2052 |
| 2 — performance enforcement | #2054 | M4 mechanisms | Promotion gate wiring consuming trusted benchmark/reference evidence | #2039, #2052, #2053; activation #2061/#2049 |
| 3 — biweekly depth | #2055 | M6 content | complete biweekly endurance, provider and manual coverage on the frozen candidate | #2039, #2049, #2050, #2051, #2054 |
| 2 — benchmark content | #2061 | M6 content | Representative task and sustained-load benchmark cases (split from #2054) | #2040, #2041, #2049, #2052, #2053 |

Nightly coverage, weekly recovery and global-best work have high priority. Biweekly depth follows
those dependencies. Measurement/comparator mechanisms can progress alongside content without
claiming those issues. Existing #1284/#1286/#1287/#1288/#1293 integration owners remain intact.
Existing install/GUI blockers #1922/#1801/#1921 and Missions gaps #1974 remain with their owners;
the scenarios link their outcomes instead of duplicating product fixes.

### 8.5 Cadence exit evidence and performance contract

Full cadence assurance requires a coverage report for each claimed cadence, required-capability completeness,
no required deterministic/hard failures, proven populated rollback and calibrated required metrics
within standard §4.1's **best verified** bounds. §3 and this section together supply the work pool;
a case count or protocol-only PR cannot substitute for receipts. M4 closes on implemented and
verified mechanisms; M6 closes on authored/activated content and its required campaign evidence.

For performance: #2052 produces authenticated retry-inclusive task measurements and durable
history, #2053 retains confirmed best references with latest-five diagnostic trends, #2061 authors the short daily/full weekly benchmark packs; #2054 wires promotion gates
and rejects breached/missing evidence.
For reference 100 and tolerance 5%, 104/105 pass and 109 fails even after many 104 runs.
Bootstrap needs five complete three-repeat cohorts plus independent confirmation; later gains
also need confirmation and a conservative pair reducer. Missing usage/quality/history cannot
become a cheap new best. Keep zero/signed-reference absolute bounds, pinned noise/price/cache
profiles and paired bridge evidence on workload/model/environment changes. A bridge carries the
retained workload's inherited performance envelope across successive changes; equal quality is
insufficient. Breached/incomparable bounds need explicit owner approval of the quantified
regression and replacement scope/bound before promotion. All artifact expiry,
reset and reference revisions remain auditable.

Budget is a hard admission limit, not a reason to omit required anchors. Existing 300 live calls /
45 minutes and weekly 1,500 calls include reserves, retained soak/live and the nightly
three-repeat performance pack. The pack is exactly the reviewed coverage manifest's
`short-task-performance-pack` case binding authored by #2061. A bound case is valid only when it
is nightly, applies to the pinned main row, declares `repeats: 3`, declares at least one
performance metric it feeds, and is not retired. If the binding is absent or empty, or any bound
case fails any criterion, no valid pack exists: every nightly case runs one repeat and required
performance evidence stays NO_BASELINE/BLOCKED. Admission reserves `(effective r + 1) × budget`
per nightly case, where `r` is 3 only for a valid pack case and 1 otherwise: `r` attempts plus one
soft-retry reserve per case (not per repeat), so 2x an ordinary case and 4x a valid three-repeat
pack case, including all remaining nightly anchors, inside the same combined cap; an unaffordable
pack is reduced or moved to the weekly, never fitted by raising a cap or dropping an anchor.
Retried case/repeats stay in cost accounting but cannot seed a qualified cohort. Repeat-aware
admission is future M4 work (#2039/#2054); the current validator does not enforce it. The
2026-10-26 173-case/1,350-call estimate in §4 is historical; it excludes
additions and full retained-lane reserves. #2039/#2054 consume #2061's workload inventory to
generate a combined admission report from actual manifests before enabling assurance. Use exact
in-suite/fake proofs and reduce redundant live variants before proposing any explicit owner budget
change.

### 8.6 Started work and dispatch boundary

Only #2038 documentation/planning was started in this chat. No implementation issue was
claimed or started by this work. Keep those issues unassigned for contributors. Started work
continues through hp-laptop dispatch; genuine other developers' active claims are preserved.
Milestone corrections apply to closed as well as open issues, without reopening completed work.
