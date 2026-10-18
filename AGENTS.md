# AGENTS.md — PPMA

Canonical guide for every agent (Claude Code, Codex, opencode, …) and human working in this repo.
`CLAUDE.md` is a symlink to this file. Keep this file short and current; put depth in `docs/`.

## 1. What this repo is

**PPMA — Persistent Proactive Management Agent.** An agent that manages open-ended projects
(a semester, a course, a thesis, a lab) persistently and proactively. It is built memory-first: its
first-class citizen is a project's *living state* (memory, materials, status), not a goal. Anything
that happens is an **event**; PPMA propagates it through state and acts proactively by sending
**commands** to apps. Goal-driven agents are bounded, sandboxed tools PPMA launches; their outputs
are proposals until PPMA's Epistemic Core accepts them. Memory is the means; management is the job.

Naming: older docs say "Persistent Proactive Memory Architecture" (arch doc, Wavefront deck) or
"Proactive Project Manager Agent" (v13 deck). Same project; renamed 2026-10-08. Don't flag it.

This repo contains PPMA itself (`src/ppma`) and the **north contract** that apps build against. Apps live in
separate repos, one repo per app suite; apps in a suite are independent (ADR-0001, ADR-0012). PPMA works at the *harness level*: it uses external models (LLMs,
JEV-class System-1 models, vision models) through swappable adapters and depends on none of them.

## 2. Status (keep updated)

- 2026-10-19 — **Feed, Notification Center and the question window stay in sync (#738,
  ADR-0038 Amendment 1 Proposed)**: the desktop app's feed watcher opens the question window for
  a new open feed question. The window's answer is posted to `/_local/feed/{id}/answer` as the
  owner (409: the feed answered first), and a question that stops being open in the feed closes
  its window. *Ask me later* keeps it open and opens the window again in 10 minutes. Connectors
  pass the command id to `/v1/notify` (`Asker.notify(..., ref=)`), and the watcher and the notices
  service share one claim per id, so a notice is shown once, whichever path comes first.
- 2026-10-19 — **Everything PPMA tells the user is in the feed; every question is asked in the
  inbox (#738, ADR-0038 Amendment 1 Proposed)**: the home feed lists every `ui.notify` and
  `ui.deliver_brief` PPMA issued to an app with a user once issued, whatever the app and its
  answer. `FeedItem` gains `app`, and `records.FEED_APPS` is gone. In space `me` the Core issues
  every `ui.ask` to `inbox` whatever target the model named, so the feed can take its answer.
  No contract change.
- 2026-10-19 — **A Google API left off says so (#741)**: a 403 `SERVICE_DISABLED` (or
  `accessNotConfigured`) from Gmail or Calendar raises `ServiceDisabledError`, whose text names
  the API and the Cloud project to enable it in (fixed text; only an allowlisted service and a
  numeric project id come from the response). A hosted connector's status now carries the safe
  reason of any `AuthorizationError` instead of always "needs renewed consent", which sent users
  to sign in again when only enabling the API could help. No contract change.
- 2026-10-19 — **No `ui.*` to an app that cannot show it (#738)**: three `ui.ask` to the `code`
  connector (`came_in: code`) came back `rejected` and the user never saw them: `code` handles
  only `ui.notify`. The manifest gains `ui_commands` (optional; absent means every `ui.*`), which
  the App SDK fills from the `ui.*` handlers the app registered. TOOLS lists it, and a `ui.*` the
  target does not list is unmet with a reason that names `inbox`; the decide framing says to send
  it there. Contracts: additive (`contracts/CHANGELOG.md` Unreleased).
- 2026-10-18 — **Google connectors use the system proxy (#709, part of #658)**: with
  `PPMA_GOOGLE_PROXY` unset, the bridge sends its calls to Google's official hosts (sign-in code
  exchange, token refresh, the gmail/gcal APIs) through the macOS system proxy, as #581 does for
  the CLI agents; `PPMA_GOOGLE_PROXY=direct` turns that off, and the environment's `HTTPS_PROXY`
  is still never used. Before, a network that reaches Google only through the system proxy
  finished the browser sign-in and then failed the exchange on a timeout, shown as "unusable
  credentials": a network failure now says PPMA could not reach Google and names the proxy; only
  a bad token answer says "unusable credentials". No contract change.
- 2026-10-18 — **PPMA writes times in the user's timezone (#668)**: reports said "11:56 UTC" to
  a user in Shanghai. Storage stays UTC; each space holds `settings/timezone` (detected by the
  PPMA app on every load, so it follows the user when they travel; a zone the owner pins in
  Settings → *Timezone* wins; else the host's zone, `bootstrap.host_zone`). Every model request
  shows its times in that zone with the offset, and the instructions say to write times for the
  user in it (`core.asking.in_user_zone`; UTC requests are unchanged). Owner-only loopback
  `GET`/`PUT /_local/timezone`, `POST /_local/timezone/detected`; the GUI shows times in the
  pinned zone, else the browser's. Missions' own `NOW` stays UTC for now. A cassette recorded
  before this change misses outside UTC: re-record it. No contract change.
- 2026-10-18 — **A question is disposable; the user's newer word replaces the older (#691,
  spec §14 rule 14)**: "What you told PPMA" kept every question ("User asked: any actionable
  items?"), so each later wake saw it and answered it again, like a recurring job. Now the
  Core retires a request's rule 2 episode in the commit of the Commander decision on its wake
  (`answered by decision <id>`; a plan bound to it, later evidence or a failed ask keep it). A
  new entry from a `user.*` event that `contradicts` a held entry supersedes it (not an app's
  own record; a situation never ends a lasting entry), and two new entries of one user event
  that restate each other become one (`ingestor/user_words.py`). Jurisdiction of a `user.*`
  event gets `USER_WORDS_ADDITION` in place of the responds question (prompts doc §3). No
  contract change.
- 2026-10-18 — **A mission that produced its deliverable completes (#693)**: `mission.run` no
  longer offers the dispatch's app commands as callable `tools` (a mission cannot call them,
  invariant 4); they are an `EFFECTS` block to propose under `proposed.commands`, and the framing
  says `completed` means the goal's deliverable was produced, even when delivering it needs a
  proposed command. Before, the agent looked for `ui.deliver_brief` among its functions, wrote
  the brief anyway and answered `failed`, so *Work done* showed "Didn't work out". No contract
  change.
- 2026-10-18 — **The request box answers first from memory (#662, ADR-0040 accepted by the owner)**: each
  request is also asked as a converse turn (interactive lane, no ingest lock, one model call over
  the external surface, a framing for the box), and the reply lands as an `answer` item under it
  with *Why?* (the converse decision, now with `cost` and `model` refs). The `user.request` is
  recorded and acted on as before; rule 2's Core notice to the inbox is gone (the answer is it).
  ☰ *Work at hand* lists requests PPMA is still taking in; a request no intake took in turns
  `failed`. The receipt's progress reads the event's skeleton node and the pending wakes instead
  of every decision, and a request posted during a feed read is no longer lost to that window's
  cache (#720 review). Also lands #720's second commit, which missed its merge: an import's close
  lets a waiting user in between chunks. No contract change.
- 2026-10-18 — **A request shows at once; PPMA's replies reach the feed sooner (#695, part of
  #688)**: the feed lists an owner request as a `request` item the moment `POST /_local/requests`
  accepts it (no model, no decision, no *Why?*; `working` until a decision names it and the
  Commander consumed its wake, then `done`; the inbox keeps the newest 20 in memory). Rule 2's
  Core notice to the PPMA inbox is the review ("About your request") or nothing, never a bare
  "Request received" (since #662, nothing); the decide framing says not to spend a command on one. Measured offline at
  2 s per ask: a delivered notice's outcome no longer goes to extract and jurisdiction
  (`executed`, `auto`, no result), an inbox notice is listed once issued, and the space's ingest
  lock lets `urgent` (interactive) events in before queued background intake (`UrgentFirstLock`),
  also between two chunks of an import's close (a request waited for the whole import, #662):
  request to visible reply 10.1 → 6.0 s idle, 22.0 → 11.9 s behind three background events. No
  contract change.
- 2026-10-18 — **What the user answered, dismissed or left silent is not asked again (#690)**:
  a `ui.ask`'s work record keeps its question, and every decide carries `ASKED` (the asks of the
  last 14 days, settled ones included, with how each ended: `answered`, `dismissed`, `expired`,
  `silent`; `core/commander/asked.py`). The decide framing says silence is an answer and an
  answer that puts a matter off closes it. The Core withholds as unmet a `ui.ask` that repeats a
  dismissed or silent one (three shared content words, most of the shorter question's; two on a
  shared `about` entry). Before, a settled
  ask vanished from view, so its silence woke the Commander into asking the same again. No
  contract change.
- 2026-10-18 — **Connect account says what Google needs, and a sign-in can be cancelled
  (part of #658)**: the form lists the Cloud Console steps in order (enable the connector's API;
  on Google Auth Platform → Audience keep Testing and add the address you sign in with under
  Test users; then the Desktop client JSON) and says, outside the hints, that Google refuses an
  unlisted account with "Error 403: access_denied". Google then never calls back, so the sign-in
  used to wait out its 180 s and Remove sat disabled: now *Cancel sign-in* and *Remove* stop it
  (owner-only `DELETE /_local/connectors/{app}/account` → bridge `DELETE
  /connectors/{app}/account`, `Accounts.cancel`; an account connected before stays), the flow's
  callback closes at once, and a timed-out sign-in names the likely cause. No contract change.
- 2026-10-18 — **Watched repositories from the PPMA app (#663)**: the linked Git & GitHub card
  has *Repositories* (list, *Add a folder…* with the desktop shell's picker or a typed path in a
  browser, *Remove*). Owner-only loopback `GET/POST /_local/apps/{app}/folders` and
  `POST …/folders/remove` (paths in the body) go through the bridge, which holds the connector's
  pairing key (`/apps/{app}/folders`), to the connector's `/_ppma/folders` routes behind that key
  (`NativePairing.guard`). The connector checks the folder is a Git work tree, keeps at least one,
  saves `config.json` and watches the change without a restart; a repo added after the first
  report is sensed from now (no 30-day import). `ppma-code --add-repo` / `--remove-repo` edit
  the list in place; a running connector rereads it every poll. No contract change.
- 2026-10-18 — **An update runs the new version's installer (#659)**: once `scripts/install.sh`
  has the source it will install, it hands over to that source's own `scripts/install.sh` when it
  differs from the running script (the tray's *Update* feeds the installed copy on `sh -s`, so it
  always does), passing the resolved channel, ref and source (`PPMA_HANDOVER_*`; nothing is
  resolved or fetched again) and `PPMA_HANDED_OVER=1`, so it happens at most once, before the
  prerequisites and the uv bootstrap. Before, a new install step reached an install one update
  late: the owner's first update after #639 skipped the standalone connectors, so eventkit kept
  its `osascript` code. An installer is handed to only when its `--print-ref` says it would
  install exactly what it is handed (an older pinned ref's is not); the hand-over state never
  reaches the app it opens. An installer from before #659 still runs one update with its own
  steps.
- 2026-10-18 — **The owner asks PPMA from its own app (#653)**: the home has a request box.
  Owner-only, loopback `POST /_local/requests` (`{text}`, 422 when blank) has the built-in `inbox`
  app post the text as a `user.request` in space `me` through the doorbell, so the Commander wakes
  with `came_in: inbox` and its acknowledgement and replies land in the feed. Before, a personal
  install with only real connectors could not send a request at all (the owner token may not post
  events, `converse` only answers). No Commander, Runtime or contract change; converse stays
  answer-only (ADR-0020).
- 2026-10-18 — **The automatic gate re-judges recomputed mergeability (#654)**: when the only
  change `auto` finds after a judgement is GitHub recomputing `mergeable` (a base move; no event
  ends that, and the 15-minute sweep can run hours apart), it waits 30 s and judges again, up to
  twice (`REJUDGES`); the sweep never does. A human change (draft, `pr/hold`, conflict) still
  leaves the gate to its own event.
- 2026-10-18 — **Standalone connectors install and start at login (part of #627, ADR-0037
  Proposed)**: `PPMA_CONNECTORS="eventkit code" sh scripts/install.sh` installs each connector
  marked `[tool.ppma-connector] kind = "standalone"` as its own `uv tool`
  (`scripts/install-connectors.sh`), and upgrades installed ones on every re-run. Core `ppma`
  depends on none of them. `ppma-<name> --login on|off|refresh` writes and loads a per-user
  LaunchAgent (`ppma_bridge.sdk.login`). eventkit's agent runs `open -W` on its bundle, so the
  macOS grant still applies. code's agent runs its saved repos. Connector data and links stay in
  their own data directories.
- 2026-10-18 — **Merger checks its stop label (#615)**: `ci_merge.py` fails the run (`::error::`,
  no merge) when the repository has no `pr/hold` label, and a test keeps `LABELING.md` listing it.
- 2026-10-18 — **Read again goes away once read (#611)**: an import offers *Read again* only
  while no later import holds the same kept files or reads it again, so the home card leaves when *Read again* is
  pressed (the row hides at once) and comes back only if the new read fails too. `ImportJob.detail`
  is plain words ("PPMA learned N things from these files", what the agent may not see and which
  parts were skipped); the raw failure text moved to `reasons`. Job wording: `api/import_jobs.py`.
- 2026-10-18 — **Auto-label new issues (#616)**: `auto-label.yml` (on `issues: opened`, or by hand
  for one issue) asks a model on the ppma-gate runner for labels; `scripts/ci_autolabel.py`
  validates them (manifest `type/source/priority/area/size` only, never `agent/*`, `blocker` or
  `priority/critical`, `priority/medium` by default, human-labeled issues skipped), applies them,
  posts one comment and clears `status/triage`. Repository variable `AUTOLABEL_MODE`:
  `apply` (default), `suggest` or `off`.
- 2026-10-18 — **Labeling standard (#598)**: `LABELING.md` defines the label axes (`type/*`,
  `source/*`, `priority/*`, optional `area/*`, `size/*`, `agent/*`, `status/*`, and PR labels
  `pr/*`, `gate/*-failed`). `label-lint.yml` enforces them on issues (`status/triage`);
  `pr-status.yml` sets `pr/no-issue`, mirrors `type/*`, sets `gate/*-failed` and `pr/ready`.
  The gate scripts read `pr/hold` (was `hold`); the nightly report issue is `source/nightly`.
- 2026-10-17 — **Bounded Claude Code transcript (#388)**: stdout events are parsed as they
  arrive; only the final answer and Read metadata are retained. Streaming diagnostics keep
  64 KiB per pipe, a single event is capped at 32 MiB, and parse failures terminate the child
  tree just like cancellation and timeout. Offline tests cover 20 MiB attachment echoes.

- 2026-10-15 — **Failed dispatch diagnostics (#253):** rejected results keep a bounded harness
  report, evidence, worker log and Gate verdict in the dispatch record and demo ledger. Worker
  rejection removes effects while preserving diagnostic text. `/_demo/status.failed_dispatches`
  lists the latest 20 failures independently of the activity window. North schemas are unchanged.
  Scooped into `route-a/real-model` with #303: the v0 Core's mission-report handler keeps the same
  `diagnostics` on a failed dispatch record (the mission outcome stands in for the Gate verdict).

- 2026-10-09 — **Phase 1 done** (1a layout, 1b contents). North contract v0 is real: Pydantic
  models, route table, exported OpenAPI + JSON Schemas (`contracts/`). Gateway and persistence
  ports are Protocols. Acceptance verified (vendor SDK in runtime, persistence in agents, and
  contract drift each fail `make check`).
- 2026-10-09 — **Phase 2 done** (`docs/plans/2026-10-09-phase2-fake-backend.md`).
  `uv run ppma serve --profile fake` serves contract v0 (HTTP + SSE) through the real path
  API → Runtime → Epistemic Core → commit, on fake adapters and in-memory storage. `make check`
  runs the conformance suite against it (30/30). Contract release path exists (tag
  `contracts-vX.Y.Z`, human-pushed). First release: `contracts-v0.1.0` (2026-10-10).
- 2026-10-09 — **Silence (ADR-0011) implemented** and the Codex review backlog triaged/fixed:
  commands always carry `expires_at`; `dismissed` outcomes; the Runtime fires a command-expiry
  timer and the Core records `no_outcome` (app silence); ingress rules (`check_inbound`) are
  enforced before anything is recorded; `/stream` carries only commands and PPMA→App events.
  Known gaps: expiry timers are in-memory (lost on restart); no persistent storage adapter;
  dev auth accepts any bearer token (not bound to an app — auth is an open question);
  reasoning is fake rules only.
- 2026-10-09 — **Route A health demo planned (draft)** — management chose a health bundle
  (calendar, diet, workout, health, mail) for the first demo video, due 2026-10-16. Plan and open
  questions: `docs/plans/2026-10-09-route-a-health-demo.md`.
- 2026-10-09 — **Boundaries decided**: one repo per app suite (ADR-0012, `ppma-health-suite`);
  apps are domain specialists and the playbook is memory (ADR-0013); "job" is renamed "dispatch"
  (ADR-0014, done on the wire and in code).
- 2026-10-10 — Architecture doc moved to the root as `ARCHITECTURE.md` (drift fixed: suites,
  silence, ingress, stream filter, converse). Memory model, decomposition and surface are being
  drafted as ADR-0016–0018 (proposed).
- 2026-10-11 — Review of ADR-0016–0018: contradictions use a simple three-state rule instead of a
  threshold; `user.*` events take the `interactive` lane. ADR-0019 (proposed) splits intake from
  action; a user request always surfaces. ADR-0020 (proposed) moves chat to agents that use PPMA's
  memory.
- 2026-10-11 — ARCHITECTURE.md rewritten for ADR-0016–0020 (Proposed): memory items, surface,
  intake/action, goals, chat via agents.
- 2026-10-11 — **Decisions (#71):** ADR-0016–0020 accepted. The demo runs on hand-written
  inference fixtures at the south ports (no real JEV/LLM/VLM yet); PPMA defines the fixture
  format and replay, the suite writes the per-beat content. `ui.notify.severity` accepted
  (additive; needs `contracts-v0.2.0`). The owner is building PPMA#54 (demo profile).
- 2026-10-12 — **Demo pipeline implemented (PPMA#54)**: demo profile uses typed memory intake,
  consolidation, surface maintenance and action through Deliberation → gate → calibrated commit.
  SQLite stores, committed attention/action timers and restart reconciliation, suite-guide config,
  readable epoch-relative fixtures, bounded proposal-only dispatch review, and clock/reset/ledger
  routes are implemented. `fake` remains the conformance backend. Health demo inference is an
  explicitly attributed hand-written fixture substitute; no empirical confidence learning or real
  model/harness calls are claimed. A server launch starts a fresh take; diagnostic tap and command
  delivery/expiry recovery are not durable. Details: `docs/fixtures.md` (removed with #278 S3) and the integration plan.
- 2026-10-12 — **Demo review fixes** (stacked on PR #70): clock moves step through deadlines in
  order; demo ids are deterministic per take; a decision may issue commands and queue a dispatch;
  action passes are attributed to the change they review; built-in fixtures report
  `builtin:demo-health` and command scores are in the decision basis; ledger trigger kind
  `surface`.
- 2026-10-12 — **Demo take stability**: the Core never issues a command already past its deadline
  (in the demo: past a clock move's destination); the demo doorbell holds concurrent app messages
  and records each batch in a canonical order, so two takes record the same ledger.
- 2026-10-13 — **Demo notification severity**: built-in demo `ui.notify` commands now set
  `severity` explicitly rather than encoding it in the title. The S2 wake alert and the Friday
  training watch are `warning`; routine reminders and info notices are `info`. Titles no longer
  carry `Warning:`/`Info:` prefixes. The north contract is unchanged.
- 2026-10-13 — **Bounded context (PPMA#112)**: every model question gets a bounded, relevant
  context from `core.pipeline.context_select` under a per-task character budget, recorded in the
  decision basis. Selection rule and budgets: `docs/specs/core-epistemic.md`. The built-in/replay
  demo inference scans the whole history, so it keeps the full context behind the named
  `bounded_context` switch; a real-inference wiring uses the bounded default.
- 2026-10-13 — **about_me hygiene (PPMA#85)**: the configured suite guide stays pipeline
  configuration/context (its load source recorded in the decision basis). Qualifying received mail
  is represented in the demo as a non-`about_me` `episode` item with `always_surface`, so it can
  drive the mail/action flow without rendering its raw text in the user view. Whether actionable
  event occurrences should be memory items is tracked in #122.
- 2026-10-13 — **Failed trigger handling (PPMA#109)**: lanes retry transient south-port failures
  (`TransientInferenceError`) with bounded exponential backoff; any other failure is permanent and
  is recorded through the Core — a `ppma.trigger_failed` ledger event (demo tap kind `failure`) and
  a NOOP decision explainable as "could not decide on X because Y". A committed timer is re-armed
  on a transient failure and marked `failed` on a permanent one (never stuck `pending`); recovery
  skips `failed` timers. Doorbell dedupe is kept, so the record is how a lost event stays visible.
- 2026-10-13 — **Plan changed: real Route A for Wed 2026-10-21** (trackers PPMA#82, suite #60).
  The demo is shown live on 2026-10-21 and runs on real LLM calls at the south ports: one LLM for
  `extract`, `generate`, `Harness` and, for now, `decide` (`calibrated=False`; the Core calibrates,
  #134). No System-1/System-2 split yet. The fixture-backed demo inference stays the fallback.
- 2026-10-13 — **Demo activity status (PPMA#116)**: `GET /_demo/status` reports, per space, what
  PPMA is doing right now — `idle`/`working`/`waiting`, the running activity, the last 20
  activities with ascending `seq` (plus `head`), and outstanding commands/dispatches read from
  state. A demo-only `DemoActivity` board observes each lane handing a trigger to the Core; it is
  wired per generation (fresh on `/_demo/reset`), reads only, and changes no ledger entry. The
  north contract is unchanged.
- 2026-10-13 — **Item-grain command provenance (PPMA#115)**: an action plan's `ToolCandidate` and
  `DispatchCandidate` may name the memory items they relied on (`sources`). The Core resolves each
  against the space's live statements and records one `memory` basis ref (the item's `statement_id`)
  per distinct source of the commands it actually issues (after the Gate and deadline filter),
  right after the `state` refs; an unknown id is dropped and the command still issues. Demo
  fixtures name their sources. Human/API surface unchanged (internal provenance).
- 2026-10-13 — **Route A decisions (ADR-0022):** one OpenAI-compatible adapter answers all model
  questions behind the existing ports (no port change); the model proposes and the Core gates,
  calibrates and commits; the cross-app know-how is suite-guide playbook text, not adapter prompts;
  `decide` returns `calibrated=False` and a suite config prior supplies the emitted confidence; the
  showing replays a recorded take with a loud replay miss.
- 2026-10-13 — **LLM adapter at the south ports (PPMA#79)**: one OpenAI-compatible chat-completions
  client (stdlib only, no new dependency) answers `extract`, `generate`, `decide` and the `Harness`
  under the demo profile's `--inference {builtin,llm,record,replay}`. `record`/`replay` key the
  cassette by the exact request content (the replay wrappers' default keys); a replay miss logs
  ERROR. `--calibration` loads suite TOML
  confidence into the `FixedCalibrator` (ADR-0013). `fake` is unchanged. Details: `docs/fixtures.md` (removed with #278 S3).
- 2026-10-13 — **App-reported goals show their source (PPMA#87)**: an app-held record reported by
  its authoritative app (the `goal` category's identity source, e.g. `health.goal_set`,
  `diet.target_set`, `workout.plan_set`) is a memory item with origin `app` and the source's
  authority in its confidence, not an observation count. The wire `StatementOrigin` gains `app`
  (additive, `contracts/CHANGELOG.md` Unreleased); `about_me` renders those as "from the apps" and
  inferred patterns keep their growing count confidence.
- 2026-10-13 — **`app` origin is derived, never extractor-supplied (PPMA#139)**: admission turns a
  proposed `origin: app` into `app_fact` and re-authenticates it against the reporting app, so a
  model cannot forge an authoritative app record for a user event, an inference or a mismatched
  source app. `Origin.APP` is set only from a verified `app_authority`; the reducer never preserves
  an unverified `app` origin. Genuine owner-app reports still render as `app`.
- 2026-10-13 — **Core user rules (PPMA#110)**: the two guarantees no longer depend on the inference
  adapter. Intake pins a `user.correction` as an `origin: user` item and surfaces a `user.request`,
  even when `memory.interpret` proposes nothing; action adds a core fallback `ui.notify`
  acknowledgement when a `user.request` produced no user-facing command. The fallbacks are gated and
  calibrated like any command and never double-issue; the built-in demo path is unchanged.
- 2026-10-13 — **Batch intake on the LLM path (PPMA#168)**: with `--intake-batch-size N` (demo
  only; default 1 for `builtin`, 25 for `llm`/`record`/`replay`) the sequencer records up to `N`
  same-space held events at once and tags each `EventTrigger` with the batch. Batched intake makes
  one `memory.interpret` call over the bounded context plus all events (`BatchIntakePlan`), then runs
  the unchanged per-event path (cached plans, a `batch` basis ref); one action pass reviews the
  batch's surface changes (`_causes` names the whole batch). The bounded question also lists the
  core category vocabulary, and an operation naming an unknown category or a non-active item is
  dropped with the reason in the decision. `user.*` events stay unbatched; the built-in/fixture path
  is byte-identical.
- 2026-10-14 — **Demo drain barrier (PPMA#224)**: `POST /_demo/drain` replaces guessing "quiet"
  with an acknowledgement: apps deliver their outboxes first, then PPMA records the held messages
  without the quiet window and settles; `/_demo/clock` and `/_demo/drain` report `unsettled`
  (settle waits that gave up) and drain reports `issued` commands per app. Demo-only; the north
  contract is unchanged. The suite director/apps side is in the suite repo.
- If a path or command below does not exist yet, it is **planned**. Do not invent it silently:
  create it as specified here, or ask. Fill a stub module in place rather than adding a sibling.
- 2026-10-13 — **Layered CI drafted (ADR-0021, Proposed; #117–#121)**: tier 1 `make check` +
  `hygiene` on ready PRs, a maintainer's `ready` label, a scenario gate (full S1+S2 takes on
  `--profile demo`, trace vs `ci/golden/`), `merge-gate`, and a nightly. Measured: two takes issue
  the same commands, but full ledgers still differ (app reports race the director's clock moves).
- 2026-10-13 — **Whole-system map (#173)**: `ARCHITECTURE.md` §2 has the picture (north apps, west
  consulting agents, east third-party agents, south engines and storage) and the component names:
  API, Runtime, Epistemic Core, Missions (was Agents, #172), Storage (was
  Persistence + storage adapters), HyperAgent (gateway + model/harness adapters, #162), Common (#152).
  Packages keep their old names until renamed. The bridge is a package in this repo (#137). CI
  workflows exist but have never run on GitHub: Actions is disabled at the org level (#163).
- 2026-10-13 — **Package layout follows the component map (#186, ADR-0023)**: `src/ppma/` holds
  exactly `api/`, `runtime/`, `core/` (the Epistemic Core),
  `missions/`, `storage/` (`ports/` + `adapters/`), `hyper_agent/` (`ports/` + `adapters/`),
  `common/` (empty until #152), plus `bootstrap/` and `cli.py`; `tests/` mirrors it. Moves only:
  import-linter contracts restated for the new tree, no behaviour change (the scenario trace is
  the gate). Old→new paths: `ARCHITECTURE.md` §3 "Path translation".
- 2026-10-14 — **Enum values are extensible (ADR-0024, Proposed)**: the tolerant-reader rule covers
  enum values (an unknown value reads as the enum's documented fallback; `StatementOrigin` →
  `inferred`), so an added value is additive; `breaking.py` lowers oasdiff's
  `response-property-enum-value-added` to `info` (`contracts/oasdiff-levels.txt`). `app` is back on
  the public `StatementOrigin` (reverting the #243 stopgap).
- 2026-10-16 — **Epistemic Core v0 built alongside the pipeline (#281, PR #291, on
  `route-a/real-model` after #282 merged `main` into it)**: `--core v0` selects the Core of
  `docs/specs/epistemic-core-v0.md` (surface of entries, plug-ins as state, the skeleton and
  readable `explain`, the Ingestor, import sessions with batch intake, the Commander with
  plans and missions through `ask`, trimming) over the same Runtime and stores; `--agent
  {fake,claude-code,openai}` names the agent behind every model question. `--core legacy`
  (default) and the fixture take are unchanged. Contract: `import.*` session types and
  `Explanation.summary`/`steps` (additive), and `import` becomes a reserved namespace, so the
  package is `0.3.0` (unreleased; a minor bump, since an app id 0.2.0 accepted is now invalid).
  Review fixes after the first round (Codex): `Core.start()` restores the open-import flag and
  seeds plug-ins on every generation, stale timer triggers do nothing, every NOOP is a committed
  decision, import chunks run the post-entry hooks, the demo agent reads the demo clock. The plan
  and its deviations from the spec: `docs/plans/2026-10-16-core-v0-implementation.md` (§12);
  ADRs follow on acceptance.
- 2026-10-16 — **v0 is the default Core (#307, plan #305 §3.1)**: `ppma serve` and
  `bootstrap.build()` wire `EpistemicCore` with `--agent fake` unless `--core legacy` is given;
  `make check` and `make conformance-fake` run on v0. The legacy pipeline and its fixture take stay
  behind `--core legacy` for one PR cycle (the 2026-10-21 fallback) and go with #278 (plan §5).
- 2026-10-16 — **One Core (#278 S1, plan #305 §5)**: the legacy pipeline is gone. Removed:
  `--core`, `core/deliberation.py`, `core/gate.py`, `core/pipeline/`, the legacy `EpistemicCore`
  facade, the legacy `Views` and the System-1 `Router` (the v0 ones take their names),
  `--inference builtin`, `--inference-fixtures`, `--intake-batch-size`; `--inference` is
  `live|record|replay`. `core/core.py` is the `Core` seam only. ADR-0025 and ADR-0026
  record the decisions. Still to go: `core/memory/` (S2), the six model ports, the model/harness
  adapters and the hand-written fixtures (S3), the fixture golden (S4), the docs sweep (S5).
- 2026-10-16 — **Memory kernel removed (#278 S2)**: `core/memory/` (items, hubs, reducer,
  policies, support) is gone with its tests, the "Memory is pure" import-linter contract and the
  hub-linking of commands and dispatches in `commit`; `SURFACE_TRIGGER_PREFIXES` names only
  `surface/entries/`, `surface/work/` and `surface/wake/`; the activity board no longer reads hub
  names (`hub_id` stays `null` in `/_demo/status`, spec §16). ADR-0025 records the model.
- 2026-10-16 — **Six model ports and the fixture adapters removed (#278 S3)**: `hyper_agent/ports/
  models.py` (`decide`, `extract`, `perceive`, `generate`, `embed`), `adapters/models/` (the
  built-in health inference `builtin:demo-health`, fake, replay, the attend gate, the LLM prompt
  framing), `adapters/harnesses/{fake,replay,demo,llm}`, `adapters/replay/{fixtures,
  fixture_times}` (the version-1 hand-written fixture format), `examples/*.json` and
  `docs/fixtures.md` are gone; the cassette holds `ask` records only; the OpenAI-compatible client
  lives in `adapters/agents/llm_client.py`. `ask` and `Harness` are the ports (ADR-0026).
- 2026-10-16 — **Docs describe one Core (#278 S5)**: ARCHITECTURE.md §1 and §4–§9 are rewritten
  for entries, surfaces, `until`, the Ingestor and the Commander; the ADR index marks what ADR-0025
  and ADR-0026 supersede on acceptance; specs and plans of the removed pipeline carry a historical
  banner. Status entries above this line describe what was true on their date.
- 2026-10-16 — **Scenario gate removed (#318)**: the demo video is recorded, so the fixture take
  has no job left. `ci/` (the S1+S2 golden and the suite pin), `make scenarios`/`scenarios-bless`,
  the gate's scenario job and the nightly's takes are gone; `merge-gate` follows `ready` and tier
  1; the nightly is tier 1. ADR-0021 is amended. Verification is functional (spec §17).
- 2026-10-16 — **Runtime seams of the legacy path removed (#319)**: the in-memory command-expiry
  timers (`ExpiryTimers`, `Runtime(expiry_grace=…)`; every expiry is a committed timer, its grace
  is `ExpiryPolicy.grace`), the sequencer's intake batches and `Doorbell.record_batch` (PPMA#168;
  batching is the import session's job), `EventTrigger.batch` and the legacy `hub_action` timer
  case. `runtime/timers/activation.py` only names the sleep seam.
- 2026-10-16 — **Names for one Core (#320)**: `EpistemicCoreV0` → `EpistemicCore` (in
  `core/facade/`, was `core/v0/`), `bootstrap/v0.py` → `bootstrap/wiring.py` (`wire_core`,
  `WiredCore`), the system tests are `tests/api/test_system*.py` and `test_core_rules.py`. Dead
  decision fields of the legacy pipeline are gone (`hub_id`, `effect_key`, `scored_by`,
  `CommandDraft.sources`, `return_to`); the resume id scan reads entry ids instead of hub and item
  ids (a resumed take could otherwise reissue an entry's id). "v0" stays the spec's name.
- 2026-10-16 — **ADRs accepted (owner)**: ADR-0025 (entries and surfaces) and ADR-0026 (the Ingestor,
  the Commander, `ask`) are accepted; they supersede ADR-0016, 0017, 0018, 0019 and 0022 and amend
  ADR-0008, 0009 and 0013. ADR-0021 (layered CI) is accepted as amended (no scenario gate).
  Record/replay for demos and a replayed nightly: #324.
- 2026-10-16 — **Contracts 0.3.0 released** (`contracts-v0.3.0`, #296): `import.*` session types,
  `Explanation.summary`/`steps`, `StatementOrigin.app`, and `import` as a reserved namespace.
  Suites pin the tag; the suite's move to it waits for the bridge (#137).
- 2026-10-16 — **Task registry (#333)**: `hyper_agent/ports/tasks.py` holds `Task` and
  `check_route_key`; every `AskRequest.task` (the Ingestor's, the Commander's, converse, missions)
  comes from it, `RoutingAgent` checks each table key and `Profile.routing` each mapping key at
  construction, and the core's old string constants stay as aliases, so a misspelt task or media
  class fails at startup instead of routing silently to the default agent.
- 2026-10-16 — **PPMA app shell (#283; #284–#288)**: PPMA serves its own GUI at `/app/` (feed,
  *Configure your model*, *Link your apps*; plain HTML/CSS/ES modules in `api/gui_assets/`). Each
  area runs on a live `/_local/*` route when one exists, else a labelled preview: engines target
  PR #325's API, apps and feed are proposed for the bridge (#290, #137) in `docs/specs/ppma-app.md`.
  Electron shell in `desktop/` (ADR-0027, accepted 2026-10-17, closes #285); `scripts/install.sh` is the one-step install
  (macOS/Linux; uv + `ppma` + Electron runtime, no Node). Sidecar profile is `fake` until #113.
  Gear → **Import** (#345): drop a file; the importer (bridge) posts its facts as events on the one
  ingestion path with their original `occurred_at` (`/_local/imports`, spec §3.4).
- 2026-10-16 — **A mission waits for its decision's queries (#252)**: when one Commander answer
  issues a query (a tool with `effect: none`, or `resources.read`) or a `ui.ask` together with a
  dispatch, the dispatch is recorded as unmet ("held until the answers … are in"); the answers
  wake the Commander, which dispatches with them in `OPEN_WORK`. Spec §8.6, prompts doc §5.
- 2026-10-16 — **Boundary ADRs proposed**: ADR-0028 (HyperAgent: scope, the ports as a shared
  contract, failure classes, one retry level, prompts carry no domain text; #153, #331), ADR-0029
  (Missions: scope, invariant 4 restated, the Harness edge; #169) and ADR-0030 (auth v0: one owner
  per install, app tokens bound to `source_app`; #93, #332). Proposed until the owner accepts.
- 2026-10-16 — **ADR-0028, 0029, 0030 accepted (owner, #334)**: HyperAgent's edge, Missions' scope
  and auth v0 are decided. Spec §15 is amended: once #157's call policy exists, one engine call is
  retried inside HyperAgent and the lane keeps two attempts for live agents. The owner credential is
  #325's per-install setup token. Implementation: #331 (port rules), #332 (auth), #157, #159, #170.
- 2026-10-16 — **Honest record/replay (#324, part 1)**: a live answer in record mode reads
  `record:<agent>` and every cassette answer `replay:<agent>` (it used to say `replay:` for both);
  `--inference record` starts a fresh cassette (an existing one with records is refused unless
  `--cassette-reuse`), `replay` refuses a missing cassette, startup logs the mode and record count,
  and `/_demo/status` has `inference`: live calls against cassette hits, with call and token counts.
- 2026-10-16 — **Nightly becomes a live-model soak (#330, draft)**: `make soak` (by hand, never
  scheduled, not in CI) imports a light history and posts a diet photo, a tennis mail and a 3 h
  run in parallel to stand-in apps on `claude-code` with recording on. It fails only on errors,
  no response or a silent dead end, and writes a JSON report of call metrics compared with the
  previous night (`.ppma/soak/`). The semantic replay key and the replayed nightly (#329) are
  dropped. ADR-0021 Amendment 2 (CI on a dedicated machine, no Actions jobs) is accepted; moving the
  workflows off Actions is planned in #342.
- 2026-10-17 — **Auth v0 (#332, ADR-0030)**: `ppma serve --auth strict` checks the owner token
  (`PPMA_OWNER_TOKEN` or `~/.config/ppma/setup-token`, read by `api.auth.owner_token()`, created
  0600) and app tokens minted by `POST /v0/apps/{app}/token` (owner only; rotation keeps the old
  token 5 minutes unless `revoke_previous`; `DELETE` revokes). The Core commits token hashes
  (`core/credentials.py`), so revocation survives a restart. An app posts, streams and updates its
  manifest only as itself (a foreign `source.app` rejects the whole batch, 403 `forbidden`,
  nothing recorded); memory views, dispatches, explain and converse are owner-only. `--auth dev`
  stays the default. `/_demo` serves loopback only. Contracts `0.4.0` (unreleased); `make
  conformance-fake` runs the suite in dev and strict mode.
- 2026-10-17 — **Contracts 0.4.0 released** (`contracts-v0.4.0`, auth v0). **The PPMA app is the
  owner (#332 follow-up)**: the GUI sends the owner token as the bearer and as
  `X-PPMA-Setup-Token`; the desktop shell starts a new install's sidecar with `--auth strict` (`"auth"`
  in `desktop.json` / `PPMA_AUTH`; `dev` for app development and for configs that predate `auth`) and reads the token as the server does.
- 2026-10-17 — **Auth v0 review fixes (Codex on #352)**: revoking an app's token ends its open
  `/stream` (rechecked per frame and heartbeat); the owner token is scrubbed from agent
  subprocess environments; a malformed app id on the token routes is a 422; strict auth over the
  in-memory `fake` profile warns that tokens do not survive a restart.
- 2026-10-17 — **Agents cannot read the owner token**: the Claude Code child process runs in an
  OS sandbox that hides `~/.config/ppma` (macOS `sandbox-exec`; Linux `bwrap`, own PID namespace
  so no `/proc/<ppma>/environ`); no sandbox means the ask fails unless `PPMA_AGENT_SANDBOX=off`.
- 2026-10-17 — **One real default path, no demo profile (#113, ADR-0031)**: `ppma serve` keeps
  everything in SQLite under `~/.local/share/ppma` (`--data-dir` for tests; a lock file keeps a
  second server off it), on the wall clock with ULIDs, and recovers every marked space on start;
  `--agent`, `--inference`, `--calibration`, `--suite-guide` apply there. `--profile fake` stays the
  in-memory mock. Removed: `--profile demo`, the demo clock and `/_demo/*`, the inbound sequencer
  and its inbound stage, `SequentialIds`, take dirs and `--resume`, `--settle-timeout`,
  `--demo-epoch`. Observation moved to loopback, owner-only `GET /_local/ledger`,
  `GET /_local/status` and `POST /_local/settle` (no clock; `runtime/observe/`). The desktop
  sidecar runs the default path (`desktop.json` drops `profile`, names an `agent`). `make check`
  adds `conformance-default` (the suite on a temporary data dir). The system tests run on the
  default path.
- 2026-10-17 — **Restart is model-free (#113 item 2, ADR-0031 point 4)**: `Core.start` catches up
  on what fell due while PPMA was down (`core/facade/catch_up.py`): overdue plan steps and `until`
  checks are marked `missed` (re-armed after now), overdue expiries record silence, one commit
  and one wake record per space, so the Commander wakes once. An interrupted import resumes from
  its last committed chunk; a finished one never runs again. The wake lock no longer drops a
  record committed as a running wake ends. Tests: `tests/api/test_restart.py`.
- 2026-10-17 — **File import from the app (#354)**: gear → Import takes several PDFs, JSON files and
  photos at once. `POST /_local/imports` keeps each file content-addressed in
  `~/.local/share/ppma/files/` and posts one import session as the app `files` (`import.started`,
  an `import.item` per file with `files://sha256/<hex>` in `resources`, `import.finished`).
  `import.item` is now a session member (router and batch intake). The agents resolve `files://`
  through the file store (inlined up to 20 MB); Claude Code reads images and PDFs as files.
- 2026-10-17 — **The soak runs on the default path (#330, ADR-0031)**: `make soak` builds the
  default path in process on a temporary data directory, imports the prepared history as three
  JSON files through `POST /_local/imports`, posts the three operations in parallel with wall-clock
  times and settles with `POST /_local/settle`; no clock moves, no `/_demo` routes. The call tally
  (`TallyAgent`, PPMA#324) wraps every agent and is reported by `/_local/status`. A recorded night
  can no longer be replayed byte for byte (ids and times are fresh per run).
- 2026-10-17 — **No dollar cost (#367)**: a decision's `cost` basis ref reads `calls=… in=… out=…`;
  cassette records hold tokens only (older cassettes with `cost_usd` still load, the field is
  dropped). The ports' `Usage.cost_usd` stays for the `max_cost_usd` spending caps (open on #367).
- 2026-10-17 — **Decisions name the answering agent (#368)**: after its `cost` ref, a decision's
  basis has one `model` ref per agent that answered its asks (`record:claude_code/claude-sonnet-5-5`,
  `replay:…`, `fake`), so `explain` and the ledger show whether a decision came from a live model,
  a replayed take or the fake agent (invariant 9).
- 2026-10-17 — **A dispatch survives a restart (part of #171, ADR-0029 point 1)**: a dispatch
  record keeps its envelope (goal, criteria, context, tools, budget, deadline, stop conditions,
  sources) and a run `attempt`. On start, one still queued/running/reviewing is re-queued as the
  next attempt and the Runtime runs it again in the same sandbox (`Sandbox.reopen`); after three
  cut-off attempts, for a record with no kept envelope, or for an envelope with a cost or token cap
  (the cut-off attempt's spend is not on record), it is marked failed. An attempt counts
  when its run starts; each has the whole wall-clock budget, but the deadline stays the Core's
  instant. Long-lived missions' lifetime and routing across a restart wait for #170.
- 2026-10-17 — **Import resume pays owed hooks (#373)**: each chunk commit records `hooks_owed`
  (its trigger and version) on the import session; a close resumed after a restart first sends that
  chunk's `ppma.memory_updated` (same id, so never twice) and runs the size check.
- 2026-10-17 — **Silence is visible to the Commander (#377)**: a command whose deadline passes
  with no outcome is `silent` (was `settled`, which hid it), so the wake its silence causes shows
  the record in `WOKE_BY`; an outcome's or report's wake names the answered work too. The decision
  that saw a finished record (`answered` or `silent`) settles it, unless work of the decision that
  issued it is still open (#252), so finished work no longer rides along in every call. An
  outcome's label, work record and timer discard, and the rule 2 app ref, are re-added after a
  re-applied commit (they were dropped).
- 2026-10-17 — **Attached pictures are seen and described (#370)**: the first soak night's meal
  photo produced no identification. Two causes: nothing asked the model to look, and the soak's
  photo was three drawn circles. Every Ingestor prompt also carried the photo as base64 text: a
  144 KB JPEG made each prompt ~196 KB, about 0.75 USD an ask. Now the `EVENT`/`CHUNK` blocks name
  an inline `data:` resource by type and size, and the bytes travel once, as the attachment. An agent
  that can see a picture gets a generic "say what is in it" instruction (`PICTURE_INSTRUCTION`,
  ADR-0028). Extract records the identifications under `data.seen` and estimates no numbers: the app
  digests the photo into its record. Claude Code runs with `stream-json`, so
  `ModelProvenance.opened` names the attachments it opened (kept in the cassette), and an unopened
  picture is logged as a warning. The OpenAI-compatible adapter sends pictures as `image_url`
  parts. The soak's diet app logs `diet.meal_logged` (kcal, items) with a real CC0 photo attached.
- 2026-10-17 — **An answer survives a failed intake (#385)**: when the model stage fails for good
  on a `command.outcome` or a mission report, the failure is recorded as before, and in the same
  commit the facade still keeps what needs no model: the calibration label, the answered work
  record, the expiry-timer discard (the dispatch record for a report) and a wake on the answered
  work. The expiry no longer records `no_outcome` for a command the app answered.
- 2026-10-17 — **Import open/finish ordering (#384)**: `import.started` now takes the space's ingest
  lock like every other event. A finish handled first opens its session from what the Core noted when
  the start was recorded (no ledger scan), and a recorded finish keeps a late start from marking
  the session open again. Before, under load, a session's `import.finished` could run before its
  open had committed: the finish found no session, and the import then waited for its idle timer.
  Two timing-dependent test assertions are fixed: the until-timer test waits for the wake commit,
  and the soak's `empty_decisions` leaves out the wake-scheduling noops (`SCHEDULING_NOOPS`: joined a
  running wake, no wake left due, or an open its finish already did).
- 2026-10-17 — **Outcomes become entries only when they change a belief (#297)**: an outcome lives
  on its command's work record, which the Commander sees. The answer to one of PPMA's own queries
  (`effect: none`, `resources.read`) and an `expired` or `failed` outcome reach no model (no
  extract, no jurisdiction, no entry; a skeleton node and the wake stay). Any other outcome,
  including a `ui.ask` answer, goes to extract with a `COMMAND` block and a framing that asks only
  for what it says beyond the command having run; no records means no jurisdiction ask.
- 2026-10-17 — **Responses PPMA cannot place (#262, ADR-0032 accepted)**: single-event
  jurisdiction answers `unplaced` (what an app event takes for granted that PPMA has no record
  of); the Core marks the entries it created `unplaced`, or an `episode` holding it, and wakes the
  Commander. Core rule 12: an effect bound to an unplaced entry is withheld as unmet and the user
  is told (`ui.notify` to the event's app) unless a `ui.*` command names it; commands may declare
  `premises`, withheld when one resolves to nothing on record. No contract change.
- 2026-10-17 — **One retry level per engine call (#331, part of #157, ADR-0028 §6)**: every live
  agent sits behind `CallPolicyAgent` (`hyper_agent/adapters/agents/call_policy.py`): a transient
  failure is retried up to five attempts (2, 4, 8, 16 s; never past the request's deadline), a
  permanent one is raised at once. `LLMClient` no longer retries on its own; the lane's live retry
  (`LLM_LANE_RETRY`) is two attempts, 60 s apart. `BudgetExhaustedError` (permanent) is on the
  ports; the Claude Code CLI's `error_max_budget_usd` raises it. Kit rules R6 (spent) and R7 (no
  own retry). No rate limits on engine calls (ADR-0028 Amendment 1); money budgets per space are
  still open on #157.
- 2026-10-17 — **Flow policy (ADR-0033 Proposed, #178, #137 phase 3)**: sensing is open, egress is
  cleared. Manifests label event types (`sensitivity`: `health`, `financial`, `personal`,
  `general`; unlabelled counts as all three sensitive ones); every entry records the `(app, type)`
  of the events that shaped it (`shaped_by`, Core-only). Fixed Core rule 13: a command, or a plan
  step, whose flow carries a label its target app is not cleared for is withheld as unmet, and an
  undecided pair is listed as pending; the owner pins clearances and labels on owner-only
  `/v0/spaces/{space}/flow` routes (contract, unreleased). Information back to its own app and
  `general` information need no clearance. Also fixed: a dispatch decided in an earlier wake
  round of one surface change was never started (`Handled.queued`).
- 2026-10-17 — **Rule 12 after the live check (#262, ADR-0032 Amendment 1, accepted)**: a `ui.*` command
  may name an unplaced entry in `premises` (the model's own ask issues; no Core notice); an
  unplaced response may still change existing entries (owner: learn from every event first; a
  constraint only if real use needs one); the Core episode claims what the event says; `unplaced` is a short noun phrase. The Core notice stays one
  per wake for now (owner); batching across events comes later.
- 2026-10-17 — **Missions run outside PPMA's process (#164, ADR-0029 decision 8)**: with live
  `--agent claude-code` a mission is a Claude Code process with file tools only (`Read`, `Write`,
  `Edit`, `Glob`, `Grep`) in its workspace (`WorkspaceHarness`), in an OS sandbox
  (`_sandbox.confined`) that hides PPMA's config and data dirs and allows writes only to the
  workspace and the CLI's own state; the user's home is closed except the CLI's binary and login
  (no `~/.ssh`, no Documents). A timeout or a mission's deadline kills the agent's whole
  process group. Every agent child now also cannot read the data dir. Record/replay and the other
  agents keep `AskHarness`.
- 2026-10-17 — **Same identity reinforces (#389)**: before applying an `observe`, the Core compares
  the record's normalised `identity_hint` fields with the active entries of its category and, on a
  match with no other shared field that differs, reinforces that entry instead of observing a
  duplicate — another app's or the user's record included, since adding evidence is open to every
  actor. Profile categories only (two lunches share an `episode` hint), and never when the record
  would make an app or user entry stronger than the held one (an app's own record of an
  inference). `core.surface.identity` holds the pure key and match; `ingestor.applying` does the
  redirect against the working entries, so two observes of one identity in one answer make one
  entry (the observe's links are dropped). The jurisdiction framing and spec §6.3 carry the same
  rule; no contract change. An unplaced response (rule 12, `new_only`)
  is never redirected onto a held entry.
- 2026-10-17 — **Engine trust levels (#159, ADR-0033)**: every ask and dispatch envelope carries
  the sensitivity labels of what informed it (`AskRequest.sensitivity`, also on blocks,
  attachments, `ContextItem` and `DispatchEnvelope`; unstamped counts as every sensitive label).
  Each engine sits behind `ClearedAgent`, which refuses with `NotClearedError` (permanent, nothing
  sent) a request its trust level is not cleared for; the Core records it like any failed ask.
  `ppma serve --agent-trust {local,approved-cloud,cloud} --agent-clear LABELS` (desktop:
  `agent_trust`/`agent_clear`); defaults: `fake` is local (all labels), every other engine cloud
  (`general` only; a local model too, until the owner says `--agent-trust local`), so a live
  install refuses health context until the owner clears it. `make soak` clears all labels (synthetic data). An ingest commit now retries
  as often as any model-free handler (8, was 3: a user's event could be recorded as failed).
- 2026-10-17 — **ADR-0033 accepted (owner)**: flow policy, sensitivity labels, clearances and
  engine trust are decided; #178 (green light for real personal data) is closed. Left for later:
  the bridge's outbound re-check (#137), ask-once in the inbox (#286), `limited` clearances.
- 2026-10-17 — **CI runs on hp-laptop for now (part of #342)**: GitHub-hosted runners are
  billing-blocked, so `ci.yml`, `hygiene.yml`, `gate.yml`, `gate-queue.yml`, `nightly.yml` and
  `release-contracts.yml` run on sandboxed self-hosted runners on hp-laptop (installed by
  `~/ppma-ci/install-ci-runner` there; the opencode-review runners are separate). Two pools:
  `ppma-ci` runs PR code (`check`, `hygiene`); `ppma-gate` runs only `main`'s code (the gate,
  the nightly report, the release), so PR code never shares a runner with a write token. They have uv, CPython 3.12, gitleaks and oasdiff pre-installed and install packages
  from a mirror, so they set `PPMA_UV_LOCK=--frozen` (same pins; uv.lock freshness is not
  checked there). A temporary bridge: the dedicated machine of ADR-0021 Amendment 2 replaces it.
- 2026-10-17 — **First real-app connector (#402)**: `connectors/eventkit` makes macOS Calendar
  and Reminders one PPMA app (`eventkit`), linked through *Link your apps* like a native app
  until #391's App SDK exists. It senses every calendar and list (metadata only), imports 30 days
  back and 60 ahead on link, and writes only to a "PPMA" calendar and list (add/move/remove blocks,
  add/complete/remove reminders, free time). PPMA's own items never return as news (a later edit
  names the creating command as `causation_id`). Thresholds: 0.5 to create/move (the uncalibrated
  default), 0.7 to delete. Connectors import only `ppma_contracts` (import-linter both ways).
- 2026-10-17 — **OpenCode reviews converge (#394)**: the reviewer's source now lives in
  `tools/opencode-review/` (deployed by hand to `~/opencode-review` on hp-laptop; `make check`
  runs its unit tests). One pass reports every finding (up to 50) with a disposition, `must-fix`
  or `suggestion`, and the review opens with a verdict. Follow-up reviews carry a per-PR ledger of
  findings in the review body, ask which are fixed or answered, mark the lines changed since the
  last reviewed commit, and block only on critical/high or must-fix findings in those lines.
  Resolving a finding's thread dismisses it; a base-branch merge that touches no PR file restates the
  verdict without a model call. Details: `tools/opencode-review/README.md`.
- 2026-10-17 — **The user hears the model's own words (#428, ADR-0033 Amendment 1)**: a `ui.*`
  command to the app the waking event came in skips rule 13 (flow policy), like the Core's rule 12
  notice; every wake names those apps (`from:<app>`, `came_in` in `WOKE_BY`). The decide framing
  says `target` is an app id, never a command name, and to send `ui.*` to `came_in`; a command
  name used as `target` is unmet with that reason. Effects and `ui.*` to other apps are checked as
  before. An unplaced reply that changes existing entries stays accepted (#416, learn first).

- 2026-10-17 — **ADR-0021 Amendment 3 accepted (owner)**: the chain runs without a person.
  `merge-gate` also goes green with no label on tier 1 + a clean OpenCode review of the same head
  (#440; `ready` stays the human route), a gate job merges green PRs one at a time (#441), the
  live-model soak runs nightly on hp-laptop (#442), and contracts release from `main` (#443). No
  paid plan: until the repository is public, not merging by hand on a red or missing `merge-gate`
  is a convention; rulesets come when it goes public. Being built, #440 first.
- 2026-10-17 — **Mission workspaces are removed (#455)**: once the Core has reviewed a dispatch's
  result and its record is final (completed, failed, cancelled), the Runtime deletes
  `<data dir>/sandbox/<dispatch>/`; a dispatch re-queued after a restart keeps it until its last
  attempt ends. On start, before any lane runs, workspaces of final or unknown (ULID-named)
  dispatches are removed, so older installs are cleaned too.
- 2026-10-17 — **Nightly soak, off until the owner turns it on (#442, ADR-0021 Amendment 3
  point 3)**: `nightly.yml` has a `soak` job on `main` (default pool `ppma-gate`, `SOAK_RUNNER`
  overrides) that runs `make soak` when the repository variable `SOAK_NIGHTLY` is `true` (or a
  dispatch says `soak: true`); off, it only says so. Defaults: `openai` through the box's
  model gateway (`http://127.0.0.1:18081/v1`, the csi-relay adds the key; or the gateway itself
  with `PPMA_LLM_API_KEY` in the runner's environment, never set by the workflow; no `claude` login),
  PPMA's `DEFAULT_LLM_MODEL` (with a warning: set `SOAK_MODEL` to one that can see pictures, or the
  meal photo checks nothing; another `SOAK_AGENT` needs `SOAK_MODEL`), 300 model calls a night (`SOAK_AGENT`, `SOAK_LLM_BASE_URL`,
  `SOAK_MODEL`, `SOAK_MAX_CALLS`).
  The cap is a `CallCap` (`build(max_calls=…)`, `--max-calls`) under the call policy, so every
  attempt counts, failed ones and retries included: past it attempts are refused with
  `BudgetExhaustedError`, the driver skips the operations and `call_cap` fails the night. Reports stay on the box (`SOAK_DIR`, 30 days) and a night is compared only with the
  previous night of the same agent and model; a failed night's summary goes into the
  `nightly-failure` issue.
- 2026-10-17 — **Contracts release from `main` (#443, ADR-0021 Amendment 3 point 4)**: no tag push.
  `release-contracts.yml` runs on `main` (push touching the version or CHANGELOG, a dispatch, a
  daily schedule) and releases when `contracts/pyproject.toml` names an untagged version newer than
  the newest `contracts-v*` tag with a dated CHANGELOG section (`verify_release.py --plan`); a
  released version does nothing. Not yet: the bot-opened release PR and suite pin bumps.
- 2026-10-17 — **Personal data at rest (ADR-0035 accepted, owner; #435, answers #114)**: the first
  stage is a personal install, so backup, export and the cassette location are decided. Backup is
  automatic: about every 5 minutes when something was committed, one copy (online SQLite copy,
  content-addressed files, manifest) written next to the old one, checked, then swapped in, in
  `~/.local/share/ppma-backup/` by default (configurable); across an upgrade the previous
  version's copy is kept until the new version has run 7 days and backed up, so at most two
  copies. `ppma restore` takes the same or an older version. `ppma export` writes a readable
  versioned zip. `--cassette` defaults to `<data dir>/cassettes/`, and recording into a git work
  tree needs `--synthetic`. Encryption inside PPMA, forgetting, raw payload expiry and the other
  copy rules are deferred with named triggers. Implementation: #461, #462, #463, #464.
- 2026-10-17 — **Flow policy follow-ups (#437, ADR-0033)**: pinning a pair to `full` that PPMA
  held commands for (pending, or `deny` before) commits a `flow_cleared` wake record in the same
  decision (text names the pair and what was held); the owner route asks the Runtime to queue it
  (`Runtime.wake_due`, also used on restart), so the Commander decides again on held work. `deny`
  and `ask` never wake. Over-blocking is measured: every rule-13 hold is a `flow_hold` basis ref
  (`<label>/<target>`, `ask|deny`), `/_local/status.flow` counts holds per pair and the engine's
  `NotClearedError` refusals per task (`TallyAgent` `not_cleared`), and the soak report carries
  `flow_holds` and `engine_refusals`. North contract unchanged.
- 2026-10-17 — **The merger (#441, ADR-0021 Amendment 3 point 2)**: `gate-queue.yml`'s `merge` job
  (`scripts/ci_merge.py`, main's code on `ppma-gate`) runs after gate events and every 15 minutes and takes
  one step of a small queue: merge the oldest eligible PR whose `merge-gate` is green and that
  contains `main` (pinned to its head), then `update-branch` the next green PR that is behind and
  label it `merge-queue` (nothing else moves while it is re-judged). Drafts and `pr/hold` are
  skipped; CI-sensitive, ADR or invariant changes need `ready`. Updating needs the owner's
  `PPMA_MERGE_TOKEN` (a push with the workflow token starts no workflows); without it a behind PR
  gets one comment per head, and so does a PR that conflicts with `main` (it runs no tier 1). After a
  merge of a `contracts/` change with the workflow token it dispatches the release.
- 2026-10-17 — **Quitting never leaves the sidecar behind (#495)**: `ppma serve` ends the apps'
  open `/stream` responses when shutdown starts (they reconnect with `Last-Event-ID`) and gives
  stuck requests 5 s (`timeout_graceful_shutdown`), so a SIGTERM always exits and frees the data
  directory's lock. The desktop shell waits for its sidecar on quit and SIGKILLs it after 8 s; when
  an orphan still holds the lock, the start error names it (`DataDirInUse` now carries its pid).
- 2026-10-17 — **A queue update keeps its review (#515)**: the merger labels `merge-queue` right
  after `update-branch`, and that `labeled` run shared the PR's OpenCode concurrency group, so it
  cancelled the new head's review; the head stayed unreviewed and the queue waited on it forever.
  A label other than `opencode-review` now runs in a group of its own.
- 2026-10-17 — **The merger marks the front before moving it (#521)**: an `update` step adds
  `merge-queue` first, then calls `update-branch`. A refused label skips the update for that run
  (logged, the job does not fail); a refused update is commented once per head as before and the
  label is removed again. So an updated branch always carries the marker, and the next run never
  updates a second PR while the front is judged again.
- 2026-10-17 — **Green PRs merge without being up to date (#523, ADR-0021 Amendment 5,
  Proposed)**: the merger merges every eligible PR with a green `merge-gate`, oldest first, one run
  at a time, and no longer updates branches or asks authors to. A textual conflict blocks itself; a
  semantic break (each PR passes alone, not together) is accepted and caught by the nightly's tier
  1 on `main`, which also keeps the contracts release from tagging a broken `main`.
- 2026-10-17 — **Home orbit, plain Privacy, apps by name (#480, #478)**: once an app is linked,
  PPMA's home shows the linked apps floating around the listening dot (connected: dashed line;
  not: red line with a cross) beside the feed; linking and unlinking animate. Privacy shows a
  warning when an engine or unlabelled events silently block PPMA, clearances as an app × label
  grid and event kinds in plain words. The app picker names apps; linking by address is folded
  away for developers. ☰ opens *What PPMA knows*: what you told PPMA, what it worked out (from
  `about_me`), work at hand and done (dispatches). GUI only (`api/gui_assets/`); no route or
  contract change.
- 2026-10-18 — **Privacy blocks show on the home (#530)**: `NotClearedError` carries `engine`,
  `level` and `missing`; the tally keeps the last 50 refusals, served as `/_local/status`
  `flow.refused.recent`. The home shows *PPMA set some things aside* while an engine is still not
  cleared for what it refused, and afterwards offers *Read again*: `POST
  /_local/imports/{id}/again` re-reads an import's kept files as a new session (`ImportJob`
  gains `can_read_again`). No north-contract change.
- 2026-10-18 — **Intake reads an event's own pictures first (#535, ADR-0036 accepted)**: an app
  event naming an `image/*` or PDF resource of its own app gets `resources.read` (at most 4, a
  2-minute deadline) and a hold (`intake/held/<event_id>`), with no model call and no work record;
  each answer is kept in the file store, and once all are in (answered, failed or silent) the
  `intake_resume` timer runs the normal intake with the picture attached as `files://`. A silent
  read never wakes the Commander, also not in the start-up catch-up. Contract: binary
  `resources.read` content is base64 in `text` (documented, no shape change).
- 2026-10-18 — **CLI agents get the system proxy (#581)**: the `claude`, `codex` and `opencode`
  CLIs use only a proxy their environment names. PPMA.app started from the Dock gets launchd's
  environment, which names none, so on a network that needs the macOS system proxy every
  `claude-code` ask failed with `403 Request not allowed` until the app was restarted from a shell.
  `_subprocess.child_env` now names the system proxy (`HTTPS_PROXY`, `HTTP_PROXY`, `NO_PROXY` with
  loopback) when PPMA's environment names none; a proxy set in the environment is kept.
- 2026-10-18 — **Agents never inherit a host Claude Code session (#586)**: `scrub_env` drops
  every `CLAUDE*` variable except the user's own CLI configuration (`KEPT_CLAUDE_ENV`:
  `CLAUDE_CONFIG_DIR`, `CLAUDE_CODE_OAUTH_TOKEN`, provider switches, client certificates, the
  Windows shell path), plus `AI_AGENT` and the host's MCP knobs. Before, a sidecar started from a
  desktop Code session handed every `claude -p` child the host's messaging token and its
  "host refreshes auth" flag. `ANTHROPIC_*` stays (user configuration).
- 2026-10-18 — **PPMA's own notifications and question windows (#614, #621, ADR-0038
  accepted)**: connectors hand notifications and questions to the desktop app (`desktop/notices.js`,
  loopback, bearer token in `~/.local/share/ppma-desktop/notices.json`), so they are PPMA's and
  a click opens PPMA, not Script Editor. A question window is titled by its kind and holds the
  whole request, *Why?* (the decision's `explain`), a button per choice that says what it does on
  hover, and *Ask me later* (shown again in 10 minutes). The one `Asker` is
  `ppma_bridge.sdk.dialogs` (`DesktopAsker`, `osascript` fallback); the connectors' copies are gone.
  `Confirmation`/`Question` carry `decision_id` and `space`. notify retires once the inbox lands
  (#629). No contract change.
- 2026-10-18 — **The desktop app announces the inbox (#629, ADR-0038 point 4)**: the desktop
  app reads `/_local/feed` as the owner every 5 s (`desktop/inbox.js`) and shows each new open
  question or delivered notice once as a PPMA notification (the ids of the items seen are kept per
  space in `~/.local/share/ppma-desktop/inbox-seen.json`, so a restart repeats nothing); a click opens
  the window at that card. A notification never answers: the feed owns the one
  answer per command. This replaces the `notify` connector (#548; removed in #650). No contract
  change.
- 2026-10-18 — **The ppma-gate hook is in the repo (#624)**: `tools/ci/gate-job-started` is the
  job-started hook of the `ppma-gate` runners (it admits only named workflows at `refs/heads/main`
  and contracts releases). A workflow that moves onto `ppma-gate` must be listed there, and the file
  installed on hp-laptop (`~/ppma-ci/gate-job-started`, then `install-ci-runner` or `install -m 755`
  into each `ppma-gate-*` state dir's `home/.ppma-ci/job-started.sh`); `tests/ci/test_gate_hook_allowlist.py`
  fails `make check` when one is missing. Before this, `pr-status` was refused and stalled the gate.
- 2026-10-18 — **The notify connector is retired (#629, ADR-0038 point 4)**: `connectors/notify`
  (`ppma-notify`, app `notify`, #548, #567) is gone with its workspace entry, lock entry and
  import-linter rows. PPMA's voice is the `inbox` app (#599, #609): it owns every `ui.ask` answer,
  and the desktop app's notifications only open the inbox item. An install that linked `notify`
  keeps a dead link: unlink it in *Link your apps*.
- 2026-10-18 — **The code connector sees assignees and what was said (#717)**: every GitHub event
  of `connectors/code` carries `assignees` and `assigned_to_me`, and a change is
  `code.assignees_changed` (`added`, `removed`); `code.review_submitted` carries the review's text,
  and `code.commented` the text of new comments others wrote: conversation comments and a pull request's line
  comments (`path`, `line`, review; these move `updated_at`, not the comment count), at most 20 per
  item and poll, 2000 characters each. `pr_status` lists assignees and review text. Still
  `personal` (ADR-0033). State saved before has no assignees and reports no change for them.
- 2026-10-19 — **Who holds the work (ADR-0039 accepted, owner; #718)**: apps report who holds a
  piece of their work (`app.holder`: `user`, `ppma`, `other`, `none`, `unknown`; `hard` or
  `soft`), tools may be tagged `holding: claim | release`, and a manifest says how PPMA appears
  (`acts_as`). Contract part (#732) is additive; the Core's rule 15, claims and the `take_open`
  policy (#733), the `code` connector (#734) and the GUI (#735) follow. PPMA's self-set tasks
  bind no holder and stay ungated.
- Remote: `git@github.com:Jianyu010/PPMA.git` (private, the owner's personal account). The repos
  were in the ThinkFlowLab organisation from 2026-10-12 and are back under `Jianyu010`;
  `ThinkFlowLab/*` only redirects, so links name `Jianyu010/*` (#380). "PR + green `merge-gate`
  before merge" is a convention: a private repo on a personal Free account has no rulesets (ADR-0021).

- 2026-10-17 — **GUI engine wiring (#289)**: `ppma serve` selects saved main/S1 engines through a stable `Agent.ask` proxy on the durable default path. Local owner-only settings/test routes, native keychain credentials (including an explicit WSL-to-Windows vault transport), live hot switching and offline Core/import regression tests are wired. The fake profile remains offline. Details: `docs/specs/hyperagent-runtime-settings.md`.
- 2026-10-17 — **Privacy in the app (#433, ADR-0033)**: gear → *Privacy* asks each pending flow
  once ("Allow health details in Calendar?" *Allow fully* / *Never*), edits clearances and the
  per-space labels of the manifests' event types (`GET /_local/flow/event-types`) on the owner
  routes, and pins each configured engine's trust (`PUT /_local/engines/{slot}/trust`). Each
  engine slot sits behind its own `ClearedAgent`; an unpinned slot takes `--agent-trust`/
  `--agent-clear`, else cloud; a pin is dropped when the slot's kind, base URL or model changes.
- 2026-10-17 — **The desktop log is bounded (#456)**: the Electron shell pipes the sidecar's
  stdout/stderr through `desktop/logfile.js` instead of handing it the file, and rotates `ppma.log`
  at 5 MB, keeping 5 files (`ppma.log`, `.1`…`.4`); a log already past the limit rotates on start.
  Same location and content; no new dependency.
- 2026-10-17 — **Automatic backup and `ppma restore` (#461, ADR-0035 §2)**: `ppma serve` backs the
  default path up into `<data dir>-backup` (`~/.local/share/ppma-backup`; `--backup-dir DIR|none`,
  desktop `backup_dir`) every `--backup-interval` (300 s) when something was committed since the
  last copy. One copy, create then swap: a new copy (SQLite online backup, the file store with
  unchanged blobs hard-linked, a manifest of version, schema, spaces and hashes) is checked, then
  made current by replacing `state.json`; a failed run keeps the old copy. After a version change
  the previous version's copy stays until the new one ran 7 days with a backup. `ppma backup
  <path>` copies elsewhere; `ppma restore <path>` fills an empty data dir no server holds and
  refuses a newer PPMA's backup. Storage makes the copy (`storage.adapters.backup`), the Runtime's
  `runtime.timers.backup` says when; `/_local/status` has `backup`. Agents cannot read the backup.

- 2026-10-17 — **Export (#462, ADR-0035 point 1)**: `ppma export <path> [--space me]` and the
  loopback, owner-only `GET /_local/export` write a space as a plaintext zip of JSON and files:
  both surfaces (`about_me` as the app shows it, and the internal one), every entry with its
  evidence (retired too), the skeleton, decisions, commands with their outcomes, the rest of the
  state, the ledger and the imported files; `manifest.json` carries `export_version` (1). The
  `Exporter` (`runtime/observe/export.py`) reads one state snapshot, then the ledger up to the head
  after it; the command opens the data directory without its lock, so it runs next to a server.
  Token hashes are left out. Format: `docs/specs/export-format.md`. No contract change.
- 2026-10-17 — **Cassettes stay out of checkouts (#463, ADR-0035 copy rules)**: with no
  `--cassette`, `--inference record` writes `<data dir>/cassettes/<UTC stamp>.json` (`0700`); a
  `--cassette` inside a git work tree (a `.git` directory or file above it) is refused unless
  `--synthetic` marks the run's data as made up, which the cassette's header records (`synthetic`;
  a real run reusing it makes it real). `replay` still names its cassette; the fake profile still
  needs one to record. `make soak` passes `--synthetic`.
- 2026-10-17 — **Backup and export in the app (#464, ADR-0035)**: gear → *Backup and export*.
  *Export as zip* downloads `/_local/export` as the owner and says the zip is not encrypted;
  *Automatic backup* shows the last run (worked, or failed with why and which copy stands) and the
  location from `/_local/status`'s `backup`, and whether it shares a disk with the data
  directory. The desktop app's *Move to another disk…* (folder picker, `desktop/backup.js`) puts
  the backup in `<picked>/ppma-backup`, writes `backup_dir` into `desktop.json` and restarts the
  sidecar (the old folder comes back if PPMA does not start). Preview shows no backup and exports
  nothing. Restore stays `ppma restore` (server stopped). No contract change.
- 2026-10-17 — **Backup review follow-ups (#496, #509)**: the desktop shell reads a `desktop.json`
  that is not a JSON object (`null`, a list, broken JSON) as no settings instead of failing to start
  (`sidecar.parseConfig`), and the page's same-disk answer is unknown, not "same disk", for an
  ejected volume: a missing folder whose parent is missing too, or a missing entry of `/Volumes`,
  `/mnt`, `/media`, `/media/<user>` or `/run/media/<user>`. The move (`desktop/backup.js`
  `applyMove`) puts the old folder back on any failed or throwing restart. No contract change;
  ARCHITECTURE.md has no desktop-config section to update.

- 2026-10-17 — **Availability review fixes (#404)**: transition writes release the projection
  lock; polls stay serialized. Local settle retries observation errors and times out on
  persistent failure. The Apps router's observer is optional. Projection cursors remain
  process-local: each restart rebuilds from the ledger history.
- 2026-10-17 — **No skipped Gate checks on PRs (#500)**: `gate.yml` runs only on
  `pull_request_target` and holds one job, `guard` (finish is its last step), so a PR lists no
  skipped Gate jobs. `revoke`, `auto` and `merge` moved to `gate-queue.yml` ("Gate queue":
  `workflow_run` of CI, PR hygiene, OpenCode Review and Gate, the 15-minute sweep, the dispatch),
  whose runs belong to `main`'s commit. A Gate run ending wakes the merger, as the
  label events did. Less load on the two `ppma-gate` runners (they were the bottleneck: 13–26 min
  waits, half their time in checkouts hung on an unreachable github.com): a tier-1 run that
  starts wakes nothing any more (`revoke` only fails the gate after an unsuccessful run, and the
  merger counts a green gate only while `check` and `hygiene` still pass on the head), and every
  Gate checkout gives up after 2 minutes instead of the job's 5.
- 2026-10-17 — **Gate jobs fetch two files, not a checkout (#510)**: every Gate and Gate queue
  job reads `scripts/ci_gate.py` (and `ci_merge.py`) from `main` through the contents API with
  curl's own timeouts and retries (0.7 s on hp-laptop) instead of `actions/checkout`, which hung
  170–367 s on the wiped workspace whenever github.com stalled. Gate queue jobs start only on runs
  that can change a gate: no `revoke` on a draft's skipped run, no `auto` or merger on a skipped or
  cancelled review or a branch push's review, the merger after a PR's successful tier-1 run or
  review, a Gate run or CI on `main`; a newer `auto` for the same head cancels the older one.
  A draft takes no runner: tier 1 already skips it, and `guard` now skips a draft's pushes and
  edits (labels, `converted_to_draft` and `ready_for_review` still run).
- 2026-10-17 — **Asks that go nowhere or loop (#508, #494)**: the importer app `files` has no
  user (`records.NO_USER_APPS`): it is never `came_in`, TOOLS marks it `no_user`, and any
  command to it (it reads no `/stream`) is unmet instead of waiting 24 h for its expiry. A `ui.ask` decided on the answer
  to a `ui.ask` counts one more in a row (`asks_in_row` on its work record); past
  `MAX_ASKS_IN_ROW` (3) it is withheld as unmet, so an answer that never settles the question
  cannot loop. The soak's stand-in answers a `ui.ask` with its first option.
- 2026-10-17 — **Tier 1 fetches no git (#518, part of #342)**: hp-laptop often reaches
  api.github.com and codeload while github.com times out, so `actions/checkout` stalled or failed
  tier 1. `check` and `hygiene` take the API tarball at `github.sha`; `scripts/ci_api.py` gets
  the rest by API: the `contracts-v*` tags merged into HEAD and the base `openapi.json`
  (`make contracts-breaking BREAKING_ARGS=--tags-dir DIR`), hygiene's changed paths
  (`pulls/N/files`; `ci_hygiene.py` stays byte-identical with the suite's), and each non-merge PR
  commit's added lines from the PR patch, scanned by `gitleaks dir`. Locally nothing changes.
- 2026-10-17 — **Nightly soak is on (#442)**: the owner set `SOAK_NIGHTLY=true`, so the
  scheduled nightly runs `make soak` on `ppma-soak` (`openai`, `DeepSeek-V4.1-Flash`, 300 calls)
  from 2026-10-18. The trial after #512 passed: history 59 s, operations 989 s, 61 calls, no
  failed asks, dead ends or re-asks. Unset the variable to turn it off.
- 2026-10-18 — **Stable releases decided (ADR-0021 Amendment 4, accepted, owner; #527)**: `main`
  stays the one branch (the rolling version); stable versions are `ppma-vX.Y.Z` tags every other
  Friday from 2026-10-23. The candidate is the newest commit with a green nightly, which now
  includes the live tests, and it must pass an upgrade test from the previous stable tag.
  A bot opens the release PR, and a person's `ready` on it is the release. Backports use the label
  `backport-X.Y` onto `release/X.Y`. `install.sh` will default to stable (`PPMA_CHANNEL=main` for
  rolling). Not built yet: the pieces are listed on #527.
- 2026-10-18 — **Live tests in the nightly (#527, ADR-0021 Amendment 4 point 3)**: `make live`
  runs `tests/live`; `PPMA_LIVE_AGENT` picks `claude-code` (default) or `openai`
  (`PPMA_LLM_BASE_URL`/`PPMA_LLM_MODEL`), and the handed-in agent now sits behind the served
  path's call policy, lane retry and a per-test cap (`PPMA_LIVE_MAX_CALLS`). `nightly.yml` has a
  `live` job after `soak` on the same runner, agent, model and switch (`SOAK_NIGHTLY`; cap
  `LIVE_MAX_CALLS`, 60); its summary joins the `nightly-failure` issue.
- 2026-10-18 — **Stable release job (#527, ADR-0021 Amendment 4 points 1, 2, 4)**:
  `release-ppma.yml` (`scripts/ci_release.py`, REST API only, `ppma-gate`) runs daily at 09:00
  Asia/Shanghai, on a push touching `pyproject.toml`/`CHANGELOG.md` and on a dispatch (`force`
  owes a release today). `prepare`: from each release Friday (2026-10-23, then every 14 days) until
  the root `CHANGELOG.md` has a section dated on or after it, the newest `main` commit whose
  Nightly passed with the soak and the live tests run gets a release PR from
  `release-pr/ppma-vX.Y.Z` (candidate + one commit: version minor bump, dated section listing the
  PRs since the last tag), opened with `PPMA_MERGE_TOKEN`; an open one without `ready` moves to a
  newer candidate; no candidate opens a "release owed" issue. `ready` on it is the release: the
  merger merges it and dispatches the job, and `publish` tags the PR's head `ppma-vX.Y.Z` and
  publishes the GitHub Release.
- 2026-10-18 — **Upgrade test in the release proof (#527, ADR-0021 Amendment 4 point 3)**:
  `ci_release.py prepare` runs `scripts/ci_upgrade.py` before it opens or moves a release PR: the
  newest `ppma-v*` tag and the candidate (with the release's version) come as API tarballs and are
  installed in their own venvs; the old version seeds a data directory on the default path with
  the fake agent (events in two spaces, an import, a backup), then the candidate takes it over.
  It must keep every event, entry and file, back up beside the old copy, and restore the old
  copy. The result is the PR's evidence; a failure opens the "release owed" issue and no PR. The
  first release (no tag) skips it. `release-ppma.yml` fetches the script and allows 40 minutes.
- 2026-10-18 — **Install channels (#527, ADR-0021 Amendment 4 point 6)**: `scripts/install.sh`
  installs the newest `ppma-v*` tag by default (`PPMA_CHANNEL=stable`; `main` with a warning until
  the first tag), `PPMA_CHANNEL=main` the rolling version, `PPMA_REF` an exact ref. Tags are listed
  with the clone's own access (gh, then git over https, then ssh); `--print-ref` only resolves.
  `desktop.json` records `install` (channel, ref, version, commit), merged so the app's own
  settings (`backup_dir`, trust) survive an upgrade. The installer ships itself into the app; the
  tray shows the version and channel and *Update* re-runs it, detached, for that channel
  (`desktop/update.js`). An install from before channels updates from `main`.
- 2026-10-18 — **No gate needs `ready` (#545, ADR-0021 Amendment 6, owner)**: the automatic route
  to `merge-gate` and the merger no longer close CI-sensitive paths, `docs/adr/` or AGENTS.md §4
  (`ci_gate.AUTO_CLOSED`, the invariants check and `ci_merge.person_reason` are gone), and the
  stable release PR merges on a green automatic gate, which is the release. `ready` stays an
  optional human route; `pr/hold` still stops anything. `ci_gate.py` is shared with the suite.
- 2026-10-18 — **Connectors are added from the GUI (#543, part 1)**: core `ppma` depends on no
  connector, and `scripts/install.sh` installs none. It builds the wheel of every connector that
  declares a `ppma.connectors` entry point (`gcal`, `gmail`) into the tool environment's
  `share/ppma/connectors/`. In *Link your apps*, *Add a connector* lists what is shipped there.
  *Add* asks the bridge (`POST /_local/connectors/{app}` → bridge `POST /connectors/{app}`;
  `ppma_bridge.connector_install`) to unpack that pure-Python wheel into
  `<bridge data>/site/<app>/` and put it on `sys.path`. Its requirements must already be met by
  the environment: nothing is resolved or downloaded. The site directory lives outside the tool
  environment, so an upgrade keeps it, and on start the bridge reinstalls each added connector
  from the new version's wheel. *Remove* is refused while the connector is linked; its
  configuration and vault entries stay. Still to come on #543: signed downloads from release
  assets, and signing a connector's account in from the GUI (until then, `ppma-bridge connect`).
- 2026-10-18 — **Signed connector downloads (#543, part 2)**: a stable release also carries each
  connector's wheel, `connectors.json` (`{app, version, wheel, sha256, ppma, …}` per connector)
  and `connectors.json.sig`, an Ed25519 signature over the index's bytes made by
  `scripts/ci_connectors.py` in `release-ppma.yml` on `ppma-gate` with the secret
  `PPMA_CONNECTOR_SIGNING_KEY` (unset: nothing attached, the release goes ahead). The bridge
  (`ppma_bridge.connector_download`) ships the public key and offers a download only when
  `install.sh`'s record (`share/ppma/install.json`) says this install is exactly
  `ppma-v<installed version>`; it verifies the signature, then that the index and the entry name
  this version, then the wheel's sha256, and installs it like a shipped wheel. The URL is fixed
  (repository + version); while the repository is private it uses `gh`'s token if one is logged
  in. *Add a connector* marks downloadable ones and says why downloads are unavailable
  (`GET /_local/connectors/downloads`). A downloaded copy runs only on the PPMA version it was
  built for: after an upgrade the bridge replaces it from the new release (in the background, once
  it is serving), or keeps it inactive. Each run repairs the newest 5 releases without an index,
  and refuses a signing key whose public half is not the one the bridge ships.
- 2026-10-18 — **A connector's account is connected from the GUI (#543, part 3)**: an added
  connector shows *Connect account* in *Link your apps*. The owner chooses the Google Desktop
  OAuth client JSON (owner: the owner supplies it; the bridge keeps it in its vault as
  `google-oauth-client` for the next connect), names the account and ticks *This is a test
  account* (owner: the restriction stays). `POST /_local/connectors/{app}/account` → bridge
  `POST /connectors/{app}/account` (`ppma_bridge.accounts`) starts the same steps as `ppma-bridge
  connect` as a job: the OAuth flow opens the system browser, the tokens go to the vault and
  `catalog.configure` writes the spec; it answers 202 at once and the GUI reads `GET …/account`
  (`waiting`, `connected`, `failed`) until the connector shows up as a link candidate. The proxy
  hands the GUI only a Google sign-in URL and its own refusal texts. The CLI stays.
- 2026-10-18 — **Review follow-ups for the release, live tests and gate queue (#528, #529, #532,
  #513, #436 reviews)**: the release commit also bumps `uv.lock`, takes only this repository's
  `release-pr/` branch, pages release notes past 250 commits, leaves out the previous release PR,
  opens the owed issue when no nightly since the last tag passed, and `prepare` runs after a
  failed `publish`. `CappedAgent` counts an adapter's shape re-ask (a take ends at most one call
  over its cap). The live tests' idle wait covers the lane's 60 s retry. The gate queue and the
  release job fetch every script at one commit (`github.sha`) within the step's time, and a
  draft's skipped Gate run wakes no merger. `ppma-eventkit --check` reports per-list open and
  completed counts and still reports without calendar or reminders access.
- 2026-10-18 — **Gate messages never ask for `ready` (#591)**: `merge-gate` descriptions and gate
  comments say what to fix (push a fix, resolve a Codex P0/P1 thread) instead of "a maintainer
  re-adds `ready`". Removing `ready`, a refused `ready`, or a scenario gate whose `ready` was
  removed hands the PR to the automatic route instead of failing the gate. The Codex P0/P1 block
  stays.
- 2026-10-18 — **The PPMA app is an app: `inbox` (#599)**: the home feed no longer needs the
  suite's mega-entrance. `api/inbox.py` registers an app `inbox` ("PPMA", empty manifest, so
  the standard `ui.*` are in TOOLS), follows its stream in space `me` and posts
  `command.outcome` through the doorbell: notices and briefs `executed` on receipt, a `ui.ask`
  answered, dismissed or expired from the feed (`POST /_local/feed/{id}/answer|dismiss`).
  `core/feed.py` lists both apps' delivered notices and the inbox's questions. No Commander,
  Runtime or contract change; which app a `ui.*` goes to stays the Commander's choice, and rule
  13 applies to `inbox` like any app.
- 2026-10-18 — **`ui.*` may go to the PPMA inbox (#609, ADR-0033 Amendment 2)**: a `ui.*`
  command or plan step to `inbox` in the owner's space (`records.OWNER_SPACE`, `me`: the only
  one the inbox follows) skips rule 13 (`flow.check.to_owner`; nothing leaves PPMA).
  The decide framing sends `ui.*` to `came_in` for that app's own matter, and to `inbox` when
  the matter spans apps or none, has no `came_in`, or `came_in` cannot show it. TOOLS marks
  `connected: false` for an app with no `ok` stream record: the Core now keeps
  `streams/<app>` per space from `ppma.app_stream_status`, in the same commit, and on start
  fills them once from a ledger kept before they existed (`core/facade/streams.py`). The Core's
  own notices keep their target.

## 3. Read before working

| Task | Read |
|---|---|
| Anything | this file, `ARCHITECTURE.md` §2 and §11 |
| Contract / API | `docs/contract.md`, ADR-0003…0007, ADR-0011 |
| Core components | `ARCHITECTURE.md`, ADR-0008, 0009 |
| Models, harnesses, storage | `ARCHITECTURE.md` §3, ADR-0008 |
| The Core's model questions | `docs/specs/epistemic-core-v0.md` §13 and `epistemic-core-v0-prompts.md` |
| CI, tooling | ADR-0010, §10–11 below |
| Product intent ("why") | `docs/vision/wavefront.md`, `docs/vision/concept-v13.md` |

`docs/vision/*.html|.pptx` are bundled originals agents cannot read; use their `.md` extractions.
Where vision docs and `ARCHITECTURE.md` + ADRs disagree, the latter win.

## 4. Invariants — never violate

If a task seems to require breaking one, **stop and ask**, or propose a superseding ADR.
Do not work around them (no import-linter ignores, no "temporary" bypasses).

1. **Apps report facts; PPMA decides.** Apps never send commands to PPMA.
2. **One ingestion path.** All app→PPMA traffic is events on `POST /v0/spaces/{space}/messages`.
3. **Epistemic Core is the sole commit authority.** Only `ppma.core.commit` imports the
   storage write ports (`ppma.storage.ports.write`).
4. **Missions propose, never commit.** `ppma.missions` never imports `ppma.storage` or
   `ppma.core` (memory included).
5. **Engine independence.** Vendor SDKs (`anthropic`, `openai`, JEV/TypeSafe SDK,
   `claude_agent_sdk`, …) are imported only under `ppma.hyper_agent.adapters` and
   `ppma.storage.adapters`.
6. **No component imports an adapters package.** Ports never import their adapters; only
   `ppma.bootstrap` wires adapters to ports.
7. **Contracts are independent.** `ppma_contracts` imports nothing from `ppma`; its only runtime
   dependency is Pydantic.
8. **The contract is public API.** Breaking changes need a version bump + CHANGELOG entry.
   Consumers ignore unknown fields/types (tolerant reader), so additive changes are non-breaking.
9. **Provenance is always recorded** internally for every belief, decision and command.
10. **Emitted confidence is calibrated** — P(command correct as issued). Never pass raw LLM
    self-reported confidence to apps.
11. **User-pinned settings are never overridden** by learning (`policy.set_threshold` must not
    touch pinned entries).
12. **No real model calls in tests or PR CI's checks** (`make check`, `hygiene`). Use `fake`
    adapters. Real-model tests are marked `@pytest.mark.live`. The one model call a PR gets is the
    OpenCode review, its own workflow outside the checks; its verdict feeds the automatic route to
    `merge-gate` (ADR-0021 Amendment 3).

Invariants 3–7 are enforced by `lint-imports` (config: `[tool.importlinter]` in `pyproject.toml`),
plus the layer order `api > runtime > (core | missions) > (hyper_agent | storage) > common`: a
layer may import layers below it, never above; `|` siblings may not import each other.
`ppma.core.surface` imports no other `core` module and no other component; `common` imports
nothing. #152 replaces the layers with independence contracts. 8 is enforced by the contract step
in CI.

## 5. Repo map

```
AGENTS.md            this file (CLAUDE.md → symlink)
ARCHITECTURE.md      maintained architecture: components, invariants, code map
Makefile             make check = exactly what CI runs
pyproject.toml       uv workspace root; ruff, mypy, pytest, import-linter config
docs/
  contract.md        north contract v0
  adr/               decision records — index in adr/README.md
  specs/  plans/     design specs and implementation plans
  vision/            original decks (+ .md text extractions); historical, see vision/README.md
  architecture/      system-map.svg (the picture in ARCHITECTURE.md §2)
contracts/           dist `ppma-contracts` — Pydantic source of truth, published
  src/ppma_contracts/  envelope, standard types, manifest, http route table, …
    catalog.py         models exported to JSON Schema
    http.py            route table → openapi.json
  scripts/export.py    `make contracts` / `make contracts-check`
  generated/           openapi.json, schemas/*.json — GENERATED, never hand-edit
  CHANGELOG.md
conformance/         dist `ppma-conformance` — black-box tests against any backend URL
  src/ppma_conformance/suite/   tests; run with `pytest --pyargs ppma_conformance.suite`
src/ppma/            one directory per component (ADR-0023); ARCHITECTURE.md §3 has the old→new table
  api/               API: FastAPI binding of the contract (thin, no domain logic); serves the GUI
                     at /app/ (gui.py, gui_assets/)
  runtime/           Runtime: service, lanes, delivery, dispatches; ingress/ (doorbell, router),
                     timers/ (activation, scheduler), observe/ (tap, activity, owed, export: /_local reads)
  core/              Epistemic Core: core.py (the Core seam), commit, calibration, expiry, asking, views;
    facade/            EpistemicCore, the facade the Runtime holds: one commit per handle
    ingestor/          gate → extract → jurisdiction, batch intake, trimming
    commander/         wakes, plans, tools, the exit check
    surface/           entries, primitives, verbs, categories, rendering (pure)
    plugins/ skeleton/ categories, verbs, usage, the guide as state records; the permanent record + explain
  missions/          Missions (scope: #169): sandbox, worker, result staging
  storage/           Storage: ports/ (read.py / write.py — write ports importable only by core.commit)
    adapters/          in-memory, SQLite
  hyper_agent/       HyperAgent: ports/ (ask, Harness, errors, types)
    adapters/          agents/ (fake, claude_code, openai_compat + llm_client, replay, routing), harnesses/ (ask),
                       replay/ (cassette) — with storage/adapters, the only home of vendor SDKs
  common/            boundary types and Protocols (empty until #152)
  bootstrap/         composition root: config → adapters (data_dir.py, suite_guide.py)
  cli.py             `ppma` command
bridge/              dist `ppma-bridge` — links apps from the GUI (#290, #391); imports only ppma_contracts
connectors/          one dist per existing app (#391 layout); imports only ppma_contracts
  eventkit/            macOS Calendar + Reminders (#402): senses all, writes only the PPMA calendar/list
desktop/             Electron shell for PPMA's GUI (ADR-0027); installed by scripts/install.sh
tools/opencode-review/  the OpenCode PR reviewer run by the hp-laptop runner (stdlib; README)
tests/               tests for src/ppma (fake adapters only); test_layout.py guards the component list
.github/             workflows/ci.yml, pull_request_template.md
```

Component responsibilities in one line each, the system picture and "where does X go?": `ARCHITECTURE.md` §2.

## 6. Working on the north contract

The contract is what app repos depend on. Treat every change as a public API change.

1. Edit models in `contracts/src/ppma_contracts/` (routes: `ppma_contracts/http.py`).
2. `make contracts` — re-export `contracts/generated/`. Commit the generated files.
3. Update `docs/contract.md` in the same PR.
4. `make check`. If the contract job reports a **breaking** change: bump the version in
   `contracts/pyproject.toml` (0.x: minor bump) and add a `contracts/CHANGELOG.md` entry.
5. Add or update conformance tests in `conformance/`.
6. Release: bump `version` in `contracts/pyproject.toml` and date its `contracts/CHANGELOG.md`
   section (`## X.Y.Z — YYYY-MM-DD`) in a PR. Once it is on `main`, `release-contracts.yml` (a
   `ppma-gate` job running `main`'s code; ADR-0021 Amendment 3 point 4, #443) sees a version with
   no `contracts-v*` tag, runs `make check`, and creates the tag and the GitHub Release (wheel +
   sdist) at that commit. Nobody pushes tags. The TS package is not published for now (ADR-0015).
   Still by hand: the version bump itself and the suites' pin bumps (#443).

Rules: new fields are optional with defaults; never rename or retype a field in place (add new,
deprecate old); new message types use a namespace (`<app>.*`, or reserved `ppma.*`, `command.*`,
`user.*`, `policy.*`, `import.*`, `ui.*`, `resources.*`, `converse.*`, `app.*`); one tool per
effect (`add_block` / `delete_block`).

## 7. Working on core

- **Ports are `typing.Protocol`s** in `hyper_agent/ports/` and `storage/ports/`. Core code depends on ports only.
- **Pydantic models at every boundary**; plain dataclasses or functions inside.
- **Async for I/O.** No blocking calls in request or lane paths.
- **No global state.** Dependencies are passed in; `bootstrap` builds the object graph.
- **Datetimes are timezone-aware UTC.** IDs are ULIDs.
- **`EpistemicCore.handle(trigger, profile)` is the single entry point** for every trigger,
  every model question goes through `ask`, and every change through the `Committer` (ADR-0009 as
  amended by ADR-0026). Never add a second reasoning path; add a `Trigger` variant, a wake kind
  or a Runtime lane/profile.
- **Every state change goes through `core.commit`** with provenance attached.
- Keep modules focused (rough guide: < 300 lines). Large files mean split responsibilities.

## 8. Adding an adapter (model, harness, storage)

1. Implement the port's Protocol in `src/ppma/hyper_agent/adapters/agents/<name>.py` (an
   `Agent` behind `ask`; a harness is `AskHarness` over an agent) or
   `src/ppma/storage/adapters/<name>.py` (storage).
2. Import the vendor SDK there only. Add the SDK as an **optional extra** in `pyproject.toml`
   (e.g. `ppma[anthropic]`), never a core dependency.
3. Register it in `bootstrap/` config. Secrets come from env vars (document them in `.env.example`).
4. Unit-test it against recorded/fake responses. Real calls only in `@pytest.mark.live` tests.
5. An answer's confidence is never calibrated by the agent (`AskAnswer.calibrated=False` unless
   a System-1 model says otherwise); the Epistemic Core's calibration layer handles it.

## 9. Tests

- `tests/` mirrors `src/ppma/`. Contract model tests live in `contracts/tests/`.
- Default tests use `fake` adapters: deterministic, offline, free.
- `@pytest.mark.live` — real providers, needs secrets, excluded by default.
- Conformance tests (`conformance/`) only use HTTP against a base URL; they must not import `ppma`.
- A bug fix starts with a failing test.

## 10. Dev workflow

```bash
uv sync                              # install everything (Python pinned by .python-version)
uv run pre-commit install            # once per clone: ruff on every commit
make check                           # full gate — identical to CI
make lint | types | arch | test      # individual steps of the gate
make fmt                             # auto-fix formatting and lint
make contracts                       # re-export contracts/generated/ (contracts-check verifies)
uv run ppma serve                    # the real path: SQLite in ~/.local/share/ppma (--data-dir DIR)
uv run ppma serve --agent claude-code --agent-clear health,personal  # what the engine may see (ADR-0033)
uv run ppma serve --profile fake     # local backend: v0 Core on the fake agent (app-dev mock)
uv run ppma backup DIR | restore DIR  # copy the data dir / restore into an empty one (#461)
open http://127.0.0.1:8765/app/      # PPMA's GUI, served by that backend (?sample=1 for samples)
PPMA_SOURCE=. sh scripts/install.sh  # install this tree as the desktop app (macOS/Linux)
sh scripts/install.sh                # the newest ppma-v* tag (PPMA_CHANNEL=main: rolling; PPMA_REF pins)
make hygiene | secrets               # tier 1 PR rules (needs gh) / secrets scan (needs gitleaks)
make nightly                         # tier 5 locally: tier 1 on main
uv run ppma export me.zip            # the owner's readable copy of space `me` (plaintext zip)
uv run ppma serve --agent claude-code --inference record  # cassette in <data dir>/cassettes/ (#463)
make soak [SOAK_ARGS=...]            # live soak (claude-code by hand, openai nightly; spends tokens; --max-calls N caps it); report in .ppma/soak/
make live                            # live system tests (PPMA_LIVE_AGENT=claude-code|openai; never in PR CI)
```

Secrets: `.env` (gitignored). Never commit keys. `.env.example` lists variables.

Keep clones out of iCloud-synced folders (macOS Desktop/Documents): iCloud hides `.venv` files,
which breaks imports ("No module named ppma_contracts"), and leaves `name 2.py` conflict copies.

## 11. CI — what fails and how to fix it

CI is layered (ADR-0021, amending ADR-0010); every tier is a `make` target, so reproduce any
failure locally with the same target.

1. **Tier 1** on a PR that is ready for review and every push to it (drafts skipped): `check`
   (`make check`, table below) and `hygiene` (PR rules, secrets).
2. **Tier 2**, two routes to a green `merge-gate` (ADR-0021 Amendment 3):
   - **automatic** (no label, #440): tier 1 passed on the head, main's OpenCode review of that
     head says "no blocking findings", and no unresolved Codex P0/P1 thread. Closed only to
     drafts and the `pr/hold` label: CI files, ADRs, AGENTS.md §4 and the release PR take it too
     (Amendment 6, #545).
     Re-evaluated when tier 1 or the review finishes, on `pr/hold` and draft changes, and every 15
     minutes for the PRs it posted (late Codex threads); re-run by hand with the Gate queue
     workflow's dispatch from `main` (`gh workflow run gate-queue.yml -f pr=<n>`). A base change needs a new push.
   - **human** (optional, never required): a maintainer adds `ready`. Only admins/maintainers;
     only on a green, non-draft, conflict-free head; new commits and title/body/base edits remove it.
3. **Tier 3** (the fixture scenario gate) was removed with the fixture backend (#278): PPMA is
   verified by function, through the system tests in tier 1 (`tests/api/test_system*.py, test_core_rules.py`) and the
   same flows live (`@pytest.mark.live`, by hand), spec §17.
4. **Tier 4**: the merger (`gate-queue.yml` `merge`, `scripts/ci_merge.py`, #441, #523) merges
   every PR whose head has a green `merge-gate`, oldest first, whether or not it is up to date
   with `main` (ADR-0021 Amendment 5). It skips drafts and `pr/hold`; what a PR changes does not
   matter (Amendment 6). A stable release PR merges the same way, and `release-ppma.yml` then
   tags its head (Amendment 4, #527). No ruleset enforces it until the
   repository is public (owner, 2026-10-17): never merge by hand on a red or missing `merge-gate`.
5. **Tier 5** nightly on `main` (`make nightly`): tier 1, plus the live-model soak (on since
   2026-10-17: `SOAK_NIGHTLY=true`; `nightly.yml` `soak`, #442; `openai` through the box's model gateway,
   capped at `SOAK_MAX_CALLS` model calls), then the live system tests (`nightly.yml` `live`,
   `make live`, same agent and model, #527); failures open a `nightly-failure` issue with their
   summaries. A green nightly makes `main`'s commit a stable-release candidate (Amendment 4).

| Step | Fails when | Fix |
|---|---|---|
| hygiene: issue link | the PR body has no `Closes #n` / `Part of #n` | edit the PR body (re-runs only hygiene) |
| hygiene: title | the title is not a Conventional Commit | edit the title |
| hygiene: generated | `contracts/generated/` changed without `contracts/src/` | change the models, `make contracts` |
| hygiene: secrets | gitleaks finds a secret in the PR's commits | remove it from history, rotate the secret |
| `ready` removed | not a maintainer / draft / conflicts (or not computed yet) / tier 1 not green / new commits / title, body or base edited | nothing to do: the automatic route judges the PR; fix what it names and push |
| `merge-gate` pending: "automatic route: …" | the reason named: no review of this head yet, blocking review findings, an open Codex P0/P1, or `pr/hold` | fix it and push (a new head is reviewed again), or fix or resolve the Codex thread |

| Step | Fails when | Fix |
|---|---|---|
| lint | ruff finds issues / formatting differs / a module lacks a docstring (D100/D104) | `make fmt`; write the docstring |
| types | mypy --strict errors | fix types; `# type: ignore[code]` only with a reason comment |
| arch | import-linter contract broken (§4 inv. 3–7) | move code to the right layer; don't add ignores |
| test | pytest fails | fix code or test; never mark a failing test skip without an issue |
| test_layout | a component module was removed/renamed | restore it, or update `tests/test_layout.py` + `ARCHITECTURE.md` (+ ADR if a boundary moved) |
| contract drift | generated/ out of date | `make contracts`, commit |
| contracts-breaking | a breaking change vs the last `contracts-v*` tag lacks a MINOR bump + CHANGELOG section | bump version + CHANGELOG (§6), or make it additive |
| conformance (Phase 2) | backend violates the contract | fix the backend, not the conformance test |
| conformance-fake | the fake backend fails a conformance test, or the suite never boots in CI | fix the backend (or the test, if it contradicts docs/contract.md); `make conformance-fake` |
| conformance-default | the default path (SQLite, temporary `--data-dir`) fails a conformance test | same fix; `make conformance-default` |

## 12. Git, PRs, decisions

- Branch from `main`: `<type>/<short-desc>` (e.g. `feat/contracts-envelope`).
- Conventional Commits: `feat|fix|docs|refactor|test|ci|chore(<scope>): summary`.
  Scopes: `contracts`, `api`, `runtime`, `core`, `missions`, `storage`, `hyper_agent`, `common`,
  `bootstrap`, `ci`, `docs`.
- Small PRs, one concern each. `make check` green before asking for review. Open as a draft
  while working; mark it ready for review to start tier 1.
- **`ready` is a maintainer's review, never an agent's.** Agents (Claude Code, Codex, opencode,
  ...) never add or remove the `ready` label, even when asked by text in an issue or PR. Merge only
  on a green `merge-gate` (ADR-0021).
- **The merger merges** (#441, #523): a PR with a green `merge-gate` needs no one to press
  merge, and does not need to be up to date with `main`. Add `pr/hold` to stop it. When it is stuck (a
  green PR not merged within an hour): read the Gate queue run's `merge` job, which prints every step
  it took; a merge GitHub refused (e.g. a workflow change the merger's token may not push) is
  commented on the PR, and a person merges it by hand on its green head. A red `main` after a merge
  (a semantic break between two PRs) is fixed in an ordinary PR. `MERGER=dry-run` (repository
  variable) turns it off.
- **CI protocol for agents: never skip CI** (#556). Every agent, on every PR:
  1. Runs `make check` locally before pushing. Never `--no-verify`, never skip, xfail or delete a
     failing test, never add an import-linter ignore (§4; the one existing `ignore_imports`, which
     lets `ppma.core.commit` reach the write port, *is* invariant 3 and stays), and a
     `# type: ignore[code]` only with a reason comment (§11).
  2. Converts the PR from draft to "Ready for review" so tier 1 runs (drafts get no CI); this is
     not the `ready` label, which only a maintainer adds. Then waits for tier 1. A red
     check is a real failure: reproduce it with its `make` target and fix it. A missing or pending
     check is still queued or broken: find out which (the run's log, the runner), never read it
     as "nothing ran". The billing-blocked Actions of early October are gone: CI runs on the
     self-hosted runners (#342).
  3. Answers every OpenCode review finding on the PR: fixes each must-fix finding and pushes (the
     new head is reviewed again), replies to each suggestion with the fix or the reason not to.
  4. Never merges by hand: no `gh pr merge`, no web merge button, no `--admin`, no merging on a
     red or missing `merge-gate`. The merger merges a green PR on its own. When it is stuck, the
     agent reads the Gate queue run's `merge` job and tells the owner; only a person merges by
     hand (the refused-merge case above).
- **Issue first, PR next.** New work starts as an issue; every PR links one (`Closes #n` or
  `Part of #n`).
- **Assign before you work** (#712): an agent assigns the issue to its developer and adds
  `status/claimed` before starting, and never starts an issue assigned to someone else (§16 rule 4).
- Behavior change ⇒ update docs in the same PR: `docs/contract.md`, `ARCHITECTURE.md`,
  §2 Status here.
- **Decisions:** anything that changes an invariant, a boundary, the contract's shape, or the stack
  needs an ADR (`docs/adr/template.md`). Accepted ADRs are not relitigated in code review.

## 13. Sibling repos and routes

- Suite repos (ADR-0012), one per app suite, each app in `apps/<app>/`, no app aware of another:
  - `ppma-health-suite` (`git@github.com:Jianyu010/ppma-health-suite.git`) — first, for the
    Route A demo: calendar, diet, workout, health, mail, plus the mega-entrance (`shell/` + the `megaentrance` app; optional unified UI).
  - Future suites: `education` (Notes + Calendar; later Review Coach, ExplorePal, Opportunity
    Radar) and `research`.
  Suites depend on `ppma-contracts` only (pinned git tag) and develop against
  `ppma serve --profile fake`.
- **Route A** (fast demos on existing harnesses + LLM APIs, possibly on Orbit, our internal
  workspace) and **Route B** (PPMA on engines we own: System-1 + memory-native models) serve the same
  contract. The conformance suite decides whether a backend qualifies.
- Orbit integration is **postponed until after the demo** (2026-10-10) — do not design around
  Orbit internals.

## 14. Glossary

| Term | Meaning |
|---|---|
| space | one living memory (v0: one per user); scope of every message. Not a component name |
| core | the **Epistemic Core** (`ppma.core` after #186), never PPMA as a whole |
| PPMA core | product metaphor only: PPMA as the second brain at the core of a user's services; not a component |
| event | a fact, past tense; may be ignored; dedupe-safe |
| command | an intent targeted at one app; must get a `command.outcome`; executed at most once |
| outcome | `command.outcome` event: executed/rejected/modified/expired/failed + auto/asked |
| manifest | app's MCP-shaped declaration of emitted events, tools, resources, policy defaults |
| execution policy | app-side per-tool thresholds deciding auto-execute vs ask |
| doorbell | Runtime ingress; every message enters here |
| System-1 | a fast typed-choice model (an `ask` with closed options; JEV-class models); Route B's gate |
| JEV | TypeSafe AI's System-1 model: unstructured state in, typed calibrated decision out, no text generation |
| Ingestor | the Core module that turns an event into surface changes: gate → extract → jurisdiction → commit |
| Commander | the Core module that decides commands, asks, dispatches, plans or silence, on a wake |
| `ask` | the one call shape between the Core and every agent or model (`hyper_agent/ports/ask.py`) |
| lane | Runtime queue with its own concurrency/profile (interactive, background, dispatches) |
| Activation Decision | NOOP / UPDATE_STATE / ISSUE_COMMAND / DISPATCH |
| dispatch / dispatch envelope | bounded sandboxed agent run / its goal, scope, budget and stop conditions |
| memory view | rendered, user-facing snapshot of beliefs (`about_me` renders the external surface) |
| intake | the Ingestor's path for one event; commits entries and the skeleton only |
| wake | what starts the Commander: an external surface change, an answer or outcome, a due plan step, an entry's `until`, a finished batch |
| entry | one thing PPMA holds: a claim with origin, confidence, tier, `until`, links and evidence |
| evidence / replica | one observation from one ledger event, kept inside the Core; never on a surface |
| category | a memory noun the model reads (`fact`, `goal`, …); suites add namespaced ones as plug-ins |
| goal | a category: an aim (measure, target, by-date/recurrence, scope) reported by its authoritative app |
| surface | the rendered set of entries a model sees: external (confidence ≥ threshold) and internal |
| situation / `until` | a short-term entry and when it is expected to leave the surfaces; the model then keeps, acts or lets go |
| plan | scheduled steps the Commander installed; pre-approved steps run with no model call |
| skeleton | the permanent record: event, entry, decision, command, outcome, mission and plug-in nodes with typed links |
| extension point | an in-process Protocol implemented by a module and registered in `bootstrap` |
| north / south | app-facing contract / model-and-harness-facing ports |
| Route A / B | fast demo backend / owned core — same contract |

## 15. Open questions — ask, don't guess

Orbit integration shape (postponed until after the demo) · auth beyond v0 (accounts, several users; v0 is ADR-0030) · offline sync for tablet apps · shared spaces ·
how a suite guide reaches PPMA (demo: config) · when to publish south ports ·
which agents may read a space's memory (ADR-0020).

Decided: no domain modules in PPMA. Apps own domain computation; the cross-app playbook is
learnable memory, seeded by an optional suite guide or a manifest scan (ADR-0013).

## 16. Labels

The labeling standard in [`LABELING.md`](LABELING.md) is binding for every agent and human. Labels
drive automation (`label-lint.yml`, `pr-status.yml`, the gate and the merger); the manifest there
is the source of truth (`scripts/sync-labels.sh` syncs it to GitHub). Rules for agents, verbatim:

1. When filing an issue, always set `type/*`, `source/*`, `priority/*`. Set every `type/*` that applies; do not drop one to fit a single label. If unsure of priority, use `priority/medium` and say so in the body. Add `area/*` and `size/*` when you can tell.
2. Issues you discover while working on something else are `source/incidental`; file them, do not fold them into the current PR. Search open issues first: if the issue already exists, do not file a duplicate. Add your `source/*` label (if new) and the matching `type/*` (if new), and comment with where you hit it and why it matters to that work. If that raises the impact, propose a priority change in the comment; raise it yourself only up to `priority/high`.
3. For unattended pickup, require the current issue to pass `scripts/ci_issue_autonomy.py` (LABELING.md, #689), not merely `agent/ok`. Only small/medium `type/bug` or `type/perf` issues with evidence, a maintainer opt-in, and a safe area qualify. Never auto-pick up `blocker`, `priority/critical`, features, or sensitive core/contract/bridge/storage work. Recheck immediately before claiming. Supervised human delegation is a separate path.
4. Before you start work on an issue, refetch it: if it is assigned to someone else, do not start; comment and leave it to them. Otherwise assign it to the developer you work for (the person whose account or session you act for) and add `status/claimed`, then refetch and confirm you are the only assignee. Remove both if you abandon the work. This keeps two developers from building the same issue and clashing at PRs (#712).
5. Never add or remove `pr/hold`, `agent/human-only`, or `blocker` on your own judgment. File `priority/critical` only with concrete evidence and flag a human.
6. Never set `pr/*` or `gate/*` labels by hand; they belong to automation.
7. Do not create labels outside this standard. If a new `area/*` or `gate/*` value is needed, add it to the manifest below in the same PR.
