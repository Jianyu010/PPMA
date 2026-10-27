# Scenario catalogue proposal: what the nightly, weekly and biweekly runs should guard

Status: **owner decisions recorded in §5 (2026-10-26)**, against `main` 29e1a250; they are
written into `docs/specs/regression-scenarios.md` §13 (#1476). Nothing here is built yet.
Rules come from `docs/standards/release-and-regression-testing.md` (the standard) and
`docs/specs/regression-scenarios.md` (PPMA's spec). This file only proposes **which**
scenarios and cases to add, and where each one runs.

## 0. Where we are today

- **The protocol is written down and the offline half is built.** That covers the standard, the
  spec, `tests/scenarios/schema.py`, `check`/`index` in `make check`, `vote.py`, `judge.py`,
  `report.py` and `gui_browser.py`.
- **The runner does not exist yet on `main`.** `python -m tests.scenarios run` accepts only `check`
  and `index`. PR #1473 (#1284) is building `run --tier weekly`.
  - `cadence-evidence.yml` calls `run --tier weekly` every Monday and always gets BLOCKED.
  - There is no `make scenarios` target, no `weekly.yml` and no `biweekly.yml`.
- **The 8 scenarios and 15 cases in the tree are not running.** Every one is
  `implementation: documented` and `probation`, so every one is NOT_RUN.
- **The nightly is still the soak plus `make live`.**
  - The soak judges *liveness*: no errors, everything answered, ends idle. It never judges
    *content*.
  - `make live` has 5 content flows.
- **Most Core rules are proved only on fakes.** That proof is in `make check`, which is good, but
  no live model is held to them. On a real model, these have **no soak or live coverage**:
  - rules 12–15 and 17–20
  - asking discipline
  - corrections
  - filters
  - proactivity
  - restart and outage
  - workers
  - backup and restore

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

#### `tests/scenarios/core-request-answered/` (named in spec §12 but missing from the tree)

*Goal: every user request gets one answer, in the user's language, in plain words.*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `english-request` | N | A·live | "What's on my plate this week?" One answer, not the "Request received" stub (`answered_once`). |
| `chinese-request` | N | A·live | The same in zh. The judge checks that the answer is zh. |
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

#### `tests/scenarios/core-corrections/`

*Goal: the user's correction always wins over inference and never deletes an app's record (rule 18).*

| Case | Tier | Mode | Steps → pass |
|---|---|---|---|
| ★ `edit-statement` | N | A·live | Seeded `about_me`. POST `/corrections` `replace` puts the user's entry on the surface and retires or challenges the old one. |
| `thats-wrong` | W | A·live | The `wrong` action challenges the statement, and the next wake does not reassert it. |
| `forget-this` | W | A·live | `forget` takes it off the surface and nothing re-learns it from the same evidence within the case. |
| `correction-vs-app-record` | W | A·live | Correct an app's record. The record stays, linked `contradicts` and marked challenged. |
| `newer-word-supersedes` | W | A·live | "I run on Tuesdays", then "Actually Thursdays now". One entry, which says Thursday (rule 14). |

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
| `quiet-vs-eager` | W | A·live | The same event at Quiet and at Eager. Eager produces ≥ as many asks or notices as Quiet. Compare counts, never text. |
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

## 4. Count and cost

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
  about 125 calls. Doubled for the retry reserve it is about 250, under the 300 cap. Measure this
  before trusting it.
- The 13 A·fake nightly cases cost 0 calls but about 1 min each. They run in their own parallel
  job with their own minute cap (decision 2).

**Weekly cost**
- About 75 live cases × 3 repeats × about 6 calls is about 1,350 calls a week on the pinned model.
- This runs on the shared key with a `WEEKLY_MAX_CALLS` cap (decision 3).

## 5. Owner decisions (2026-10-26)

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

## 6. Things found while surveying (filed as `source/incidental`)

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
- **Spec drift (#1484).** `core-request-answered` is a seed in spec §12 but missing from the tree.
  `docs/specs/ppma-app.md` §1 omits write-scope, Interruptions, Dispatch agents and JiuwenSwarm.
  `gui-click-feedback.md:136` mentions a startup "Skip" that does not exist.

## 7. Suggested build order (once the list is agreed)

1. **The runner** (#1285 remainder):
   - `run` with the steps `event`, `request`, `import`, `answer`, `wait`, `parallel` and `gui`
   - the predicates
   - the default invariants, sharing the soak's checks

   Promote the existing nightly cases from `documented` to `automated`.
2. **The A·fake GUI families** (#1293). They are cheap, deterministic, and catch the "click X,
   panel Y" class at once.
3. **The core and contract nightly anchors**, then the weekly grids, then `weekly.yml` with
   rollback tags (#1284).
4. **The soak migration** into `history-import-then-operate/soak-four-apps-three-ops`.
5. **The biweekly rows and manual checklists** (#1288, #1291).
