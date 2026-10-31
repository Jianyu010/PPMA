# Status log

Status entries (`docs/status/`, AGENTS.md §2) as their authors wrote them, oldest first. Each
night they are folded into one summary in AGENTS.md §2 and moved here
(`scripts/ci_status_summary.py`, #731, #809). Each entry describes what was true on its date;
`ARCHITECTURE.md`, the ADRs and the specs say what is true now.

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
- 2026-10-12 — **Since the last nightly** (3 changes, in `docs/status-log.md`): The fixture-backed
  health demo profile (#54) was built: SQLite stores, committed timers with restart reconciliation,
  deterministic takes. The demo profile and its fixtures are gone since #278 and #113; the SQLite
  stores and committed timers remain.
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
- 2026-10-13 — **Since the last nightly** (16 changes, in `docs/status-log.md`): Real models behind
  one OpenAI-compatible adapter (ADR-0022; the client is now
  `hyper_agent/adapters/agents/llm_client.py`) with record/replay cassettes: the model proposes, the
  Core gates, calibrates and commits. Still true from this day: a transient engine failure is
  retried and a permanent one is recorded (`ppma.trigger_failed`, a NOOP decision);
  `StatementOrigin.app` marks a record its owning app reported and is set only from a verified app,
  never by a model; the Core itself pins a `user.correction` and acknowledges a `user.request`;
  commands record the memory they relied on. Layered CI drafted (ADR-0021). The package layout
  follows the component map (ADR-0023): `api/`, `runtime/`, `core/`, `missions/`, `storage/`,
  `hyper_agent/`, `common/`, `bootstrap/`; `ARCHITECTURE.md` §2 has the system map.
- 2026-10-14 — **Demo drain barrier (PPMA#224)**: `POST /_demo/drain` replaces guessing "quiet"
  with an acknowledgement: apps deliver their outboxes first, then PPMA records the held messages
  without the quiet window and settles; `/_demo/clock` and `/_demo/drain` report `unsettled`
  (settle waits that gave up) and drain reports `issued` commands per app. Demo-only; the north
  contract is unchanged. The suite director/apps side is in the suite repo.
- 2026-10-14 — **Enum values are extensible (ADR-0024, Proposed)**: the tolerant-reader rule covers
  enum values (an unknown value reads as the enum's documented fallback; `StatementOrigin` →
  `inferred`), so an added value is additive; `breaking.py` lowers oasdiff's
  `response-property-enum-value-added` to `info` (`contracts/oasdiff-levels.txt`). `app` is back on
  the public `StatementOrigin` (reverting the #243 stopgap).
- 2026-10-14 — **Since the last nightly** (2 changes, in `docs/status-log.md`): Enum values are
  extensible (ADR-0024): an unknown value reads as the enum's documented fallback, so adding a value
  is additive and `breaking.py` reports it as info. A demo drain barrier was added (gone with the
  demo since #113).
- 2026-10-15 — **Failed dispatch diagnostics (#253):** rejected results keep a bounded harness
  report, evidence, worker log and Gate verdict in the dispatch record and demo ledger. Worker
  rejection removes effects while preserving diagnostic text. `/_demo/status.failed_dispatches`
  lists the latest 20 failures independently of the activity window. North schemas are unchanged.
  Scooped into `route-a/real-model` with #303: the v0 Core's mission-report handler keeps the same
  `diagnostics` on a failed dispatch record (the mission outcome stands in for the Gate verdict).
- 2026-10-15 — **Since the last nightly** (1 change, in `docs/status-log.md`): A failed dispatch
  keeps bounded diagnostics on its record: harness report, evidence, worker log and verdict.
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
- 2026-10-16 — **Since the last nightly** (18 changes, in `docs/status-log.md`): One Epistemic Core
  (#278; ADR-0025 and ADR-0026 accepted, superseding ADR-0016–0019 and 0022): entries and surfaces,
  the Ingestor, the Commander, plans and missions, every model question through `ask` or the
  `Harness`. The legacy pipeline, memory kernel, six model ports and fixture adapters are gone;
  `--inference` is `live|record|replay`, and answers read `record:<agent>` or `replay:<agent>`.
  Names: `EpistemicCore` in `core/facade/`, `bootstrap/wiring.py`, system tests in
  `tests/api/test_system*.py`; every task comes from `hyper_agent/ports/tasks.py`. A dispatch waits
  for its decision's queries (#252). ADR-0028 (HyperAgent), 0029 (Missions) and 0030 (auth v0)
  accepted; contracts 0.3.0 released. The scenario gate is gone; `make soak` is the live-model soak
  (#330). PPMA serves its GUI at `/app/`, with the Electron shell in `desktop/` and
  `scripts/install.sh` (ADR-0027).
- 2026-10-17 — **Bounded Claude Code transcript (#388)**: stdout events are parsed as they
  arrive; only the final answer and Read metadata are retained. Streaming diagnostics keep
  64 KiB per pipe, a single event is capped at 32 MiB, and parse failures terminate the child
  tree just like cancellation and timeout. Offline tests cover 20 MiB attachment echoes.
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
- 2026-10-17 — **Since the last nightly** (56 changes, in `docs/status-log.md`): One real default
  path (#113, ADR-0031): `ppma serve` keeps everything in SQLite under `~/.local/share/ppma`,
  restarts model-free (missed steps and expiries caught up, imports and dispatches resumed), and
  observation is loopback, owner-only `/_local/*` (`ledger`, `status`, `settle`); `--profile fake`
  stays the mock. Auth v0 (#332): an owner token and app tokens bound to their app (contracts
  0.4.0); agent processes run sandboxed and cannot read the token or the data dir. Engines: one
  retry level (`CallPolicyAgent`), trust levels and clearances (`--agent-trust`, `--agent-clear`),
  flow policy rule 13 with sensitivity labels (ADR-0033), unplaced responses rule 12 (ADR-0032),
  pictures attached and described, decisions name the agent that answered. Missions run as sandboxed
  Claude Code processes with file tools. Data at rest (ADR-0035): automatic backup, `ppma
  backup|restore|export`, cassettes in the data dir. GUI: engines, Privacy, Backup and export, file
  import. First connector: `connectors/eventkit`. CI runs on hp-laptop's `ppma-ci` and `ppma-gate`
  runners without git fetches; the merger merges green PRs whether or not they are up to date
  (ADR-0021 Amendments 3 and 5); contracts release from `main`; the nightly soak is on.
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
- 2026-10-18 — **Since the last nightly** (38 changes, in `docs/status-log.md`): Stable releases
  (ADR-0021 Amendment 4): `ppma-vX.Y.Z` every other Friday from 2026-10-23 through
  `release-ppma.yml`, proved by a green nightly (soak and `make live`) and an upgrade test;
  `install.sh` installs stable by default (`PPMA_CHANNEL=main` for rolling), and an update runs the
  new version's installer. No gate needs `ready` (Amendment 6); `LABELING.md` is the label standard,
  new issues are labelled automatically, and the `ppma-gate` hook is `tools/ci/gate-job-started`.
  Connectors are added from the GUI, downloaded signed, and connect Google accounts from the GUI
  through the system proxy; standalone connectors (`eventkit`, `code`) install as their own tools
  and start at login (ADR-0037); `notify` is retired. The PPMA app is the `inbox` app: home feed,
  request box (`POST /_local/requests`), desktop notifications and question windows (ADR-0038);
  `ui.*` to `inbox` needs no flow clearance. Also: times in the user's timezone, intake reads an
  event's own pictures first (ADR-0036), a question answered, dismissed or left silent is not asked
  again, the user's newer word supersedes the older, a mission completes on its deliverable, CLI
  agents get the system proxy and never inherit a host Claude Code session.
- 2026-10-19 — **Who may take open work, in the app (#735, ADR-0039 point 7)**: *Link your
  apps* → an app's details show *Work in this app*: how PPMA appears there (`acts_as`: "PPMA acts
  as you" / "as its own account") and *Take open work* (teammate) or *Only what I hand over*
  (delegate), marked default or pinned. The page reads `GET /v0/spaces/me/holding` and pins with
  `PUT …/holding/{app}` as the owner; preview saves nothing. GUI only; no contract change.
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
- 2026-10-19 — **Gmail's first import reads 30 days (#749)**: the full snapshot's list query
  adds `newer_than:30d` (connector option `window_days`, 1–3650), so linking Gmail no longer turns
  the whole mailbox into `gmail.message_received` events and model calls (#677). The history
  cursor is unchanged: mail added after the snapshot arrives through `history.list` whatever its
  date, and a resync after history expiry reads only the window. eventkit reads 30 days back;
  gcal still reads the whole calendar. FakeGmail honours `-in:` and `newer_than:Nd` against its
  own `now`. No contract change.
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
- 2026-10-19 — **A Google rate limit is a throttle, not a sign-in (#747)**: Google answers its
  per-user rate limit with a 403 (`RATE_LIMIT_EXCEEDED`, `rateLimitExceeded`,
  `userRateLimitExceeded`) as well as a 429. `GoogleHTTP` now raises those as
  `ProviderError(429)`, so the link is `degraded` ("Google is rate-limiting this account") and
  backs off, instead of `disconnected` "needs renewed consent". A throttled Gmail page keeps the
  mail it read in order before the throttle. Before, it dropped the whole page and re-read the
  same burst every poll, so a first import stalled for good (the owner's stopped at 300
  messages). No contract change.
- 2026-10-19 — **Who holds the work (ADR-0039 accepted, owner; #718)**: apps report who holds a
  piece of their work (`app.holder`: `user`, `ppma`, `other`, `none`, `unknown`; `hard` or
  `soft`), tools may be tagged `holding: claim | release`, and a manifest says how PPMA appears
  (`acts_as`). Contract part (#732) is additive; the Core's rule 15, claims and the `take_open`
  policy (#733), the `code` connector (#734) and the GUI (#735) follow. PPMA's self-set tasks
  bind no holder and stay ungated.
- 2026-10-19 — **Rule 15: PPMA does not do work someone else holds (#733, ADR-0039)**: an
  `app.holder` report sets the holder record (`Entry.hold`) of the source app's `commitment`
  for that `work` URI with no model call (`core/ingestor/holding.py`; only the Core or the
  entry's own app sets it; `work` identifies a commitment alone). A report caused by PPMA's claim
  reads as `ppma`, a released claim's does not. The Commander (`core/commander/holding.py`)
  withholds an effect bound to work the user or someone else holds (`holder_hold` basis ref, no
  notice), asks once about a user's soft hold, and claims open or handed-over work first through
  the app's `holding: claim` tool, holding the effect until the claim's outcome; no claim tool:
  an internal claim and a notice. A failed or cancelled dispatch releases its work. Owner-only
  `GET /v0/spaces/{space}/holding` and `PUT …/holding/{app}` read and pin `take_open` (teammate
  by default, delegate when pinned off); contract additive (Unreleased). Self-set work that binds
  no held commitment is not checked. The decide framing says to bind held work in `about`, so a
  cassette recorded before misses.
- 2026-10-19 — **The code connector reports holders and claims issues (#734, ADR-0039)**:
  after each poll `connectors/code` sends an `app.holder` per open watched issue or PR on change
  (assignee, a PR's author or an open PR that closes it, `status/claimed`, a local branch named
  for it or the user's comment in the last 24 h as `soft`, `agent/ok` as `offered`, closed), with
  PPMA's claim command as `causation_id` on the holds its claims made. Its first public writes:
  `code.claim_issue` (`holding: claim`, 0.8; a marked comment + `status/claimed` with the user's
  token, or self-assignment with PPMA's own account; the earliest claim wins, a lost one is undone
  and fails) and `code.release_claim` (`holding: release`). `--set-acting-token` gives
  `acts_as: own_account`. No contract change.
- 2026-10-19 — **Privacy questions say which way data flows (#812)**: "Allow financial details in Git & GitHub?" is now "Let PPMA use your financial information when acting in Git & GitHub?", with the held action types; a target's pending labels are one question (per-label Allow/Never, Allow all). The clearance API is unchanged.
- 2026-10-19 — **No dangling claims; held work keeps one entry (#792)**: a won claim the
  wake on its outcome leaves unused (no command, dispatch or plan bound to the work, no other
  open work or plan on it) is released (ADR-0039 point 6). A commitment that carries a holder
  changes only by its own app: the model's verbs may add evidence but never supersede, replace
  or retire it, and an `observe` naming its `work` reinforces it; a request that hands the work
  back reaches the Commander, which releases.
- 2026-10-19 — **Calendar events are labelled (#813)**: `gcal.*` declares `personal`, as `code.*` and `eventkit.*` already did. `gmail.*` stays unlabelled on purpose: a mailbox mixes financial, health and personal mail and a manifest carries one label. The suite apps are still unlabelled.
- 2026-10-19 — **Windows gets a native PPMA desktop executable (#336)**: `scripts/install.ps1`
  installs PPMA's backend and checksum-verified Electron runtime as `PPMA.exe`, with Start menu
  and desktop shortcuts; the app owns the GUI and starts the backend sidecar.
- 2026-10-19 — **Desktop has a skippable startup screen (#680)**: an interactive launch shows a short animated PPMA intro while the backend starts; Skip opens the GUI immediately, startup errors replace the intro, and login/background launches stay hidden.
- 2026-10-19 — **Extract answers without deliberating (#688)**: `EXTRACT_FRAMING` (and so the
  outcome, `ui.ask`-answer and batch variants) says "extract without deliberating", and both
  `ingest.extract` passes ask with `EXTRACT_BUDGET` (`max_tokens` 4096, effort `low`, a runaway
  bound). On DeepSeek-V4.1-Flash live extract output fell p50 638 → 435, max 1,141 → 883 tokens,
  with the same commitments.
- 2026-10-19 — **A hand-over reaches the model (#718 live check)**: a commitment the user handed
  to PPMA (`handed_over`) is rendered with a note that PPMA may take it, and the decide framing
  says what `handed_over` means; before, the model read `holder: user` and stayed silent on work
  handed to it.
- 2026-10-19 — **Copied-content provenance (#448, #578)**: command arguments/rationale,
  effect plans and dispatch goal/context inherit matched visible entries' transitive sources.
  Dispatch engine sensitivity and mission sources include copied entries; optimistic validation
  tracks them. Matching avoids apostrophes inside words and short generic structured values,
  normalizes surrounding punctuation and digit/letter spacing; semantic paraphrases remain out
  of scope. The owner-inbox exception is preserved; the waking event's app exception (ADR-0033
  Amendment 1) covers the declared binding, so another app's copied facts are still held out of
  a `ui.*` to the app the event came in.
- 2026-10-19 — **Experimental early Commander wake (#405; `PPMA_FAST_EVENTS=on`, default off):**
  a digest gate may commit an early `fast_event` wake plus `ingest/<event>` with its gate
  checkpoint and owed full ingestion. The existing Commander receives the original event (bounded
  text plus normal attachments), with its source's privacy labels; a reserved response worker
  runs independently of intake. The continuation uses the saved gate and commits entries plus an
  owed-hooks version; another continuation pays announcement/size hooks after a crash. Receipts
  atomically link issued effects to events, survive settled work and follow query answers. The
  Core allowlist permits only `ui.notify`, `ui.ask`, `resources.read` and manifest `effect: none`;
  plans and missions wait for full ingestion. Fast confidence uses an explicit fixed prior
  (`fast` in calibration TOML, default 0.25), never an empirical-confidence claim. Imports and
  protected user/outcome handling retain the full path. Recovery continues pending work even
  when the switch is off. ADR-0026 Amendment 1 is proposed. This is the first opt-in rollout;
  broader intent amendments, admission/backpressure, shadow classification and adapter-specific
  p50/p95/p99 measurements remain part of #405/#407.
- 2026-10-19 — **Rule 13 lets PPMA give work back (#791, part of #718)**: a claim or release
  (a tool tagged `holding`) whose args are only the URI of work its target app reported is not
  flow-checked, so the Commander's `code.release_claim {work}` on a request from the unlabelled
  `inbox` issues; one with any other arg is checked as before, and copied content still is.
- 2026-10-19 — **ADR-0038 Amendment 1 accepted (owner, #738)**: every message PPMA sends the
  user reaches the feed and Notification Center, and a question also opens the question window,
  with one answer kept in sync across them (#740, #743, #746).
- 2026-10-19 — **Prompt-cache tokens are measured (#776, part of #677)**: `Usage` carries
  `cache_read_tokens` and `cache_write_tokens` (`None`: not reported, not zero); `input_tokens`
  still counts all prompt tokens. Filled from the Claude Code result, OpenAI-compatible
  `prompt_tokens_details.cached_tokens` (or DeepSeek's `prompt_cache_hit_tokens`), Codex
  `turn.completed` and opencode `step_finish`; Codex and opencode now also report their input and
  output totals (were 0). A malformed count, or a run where not every report carries it, is
  unknown. The `core ask completed` log line and the `/_local/status` inference tally
  (`cache_unreported` counts asks that did not report) show them.
- 2026-10-19 — **Shorter reasoning for jurisdiction and decide (#688)**: `NOW` is
  `{"time", "weekday"}` (the weekday in the user's zone), and both framings say "decide without
  deliberating"; on replays this halved the reasoning tail with the same decisions.
  `AskBudget.effort` added; jurisdiction asks with `max_tokens` 4096 and effort `low`, decide
  with 6144 and `medium`. OpenAI-compatible endpoints get `max_tokens`/`reasoning_effort` (dropped
  after a 400), Codex `model_reasoning_effort` over the user's config, Claude Code `--effort`. An
  answer cut off at the cap is re-asked once, shorter, then fails as a shape error.
- 2026-10-19 — **The soak answers the PPMA inbox (#758)**: a stand-in user (`tests/soak/apps.py`
  `InboxUser`) reads `/_local/feed` and answers each open inbox question (first option, else a
  short reply) through `POST /_local/feed/{id}/answer`; the settle waits for its answers too.
- 2026-10-19 — **Actionable requests advance work (#685)**: when the Commander is asked which work
  is actionable, its prompt directs it to take a safe next step for clearly actionable items,
  dispatch multi-step work, and explain blockers instead of only returning a list.
- 2026-10-19 — **HyperAgent hardening (#754)**: JSON answers reject non-finite numbers (including nested/structured values and overflowing exponents); unresolved local schema references fail closed.
- 2026-10-19 — **HyperAgent hardening (#755)**: Status observers cannot alter inference results or mask typed failures; stale in-flight adapters cannot update the new slot's health.
- 2026-10-19 — **Feed Why reasons and reply lifecycle (#683, #686)**: the Feed de-duplicates
  identical explanation evidence while showing distinct refs, uses a growing multiline answer
  with guarded sends and dismissals, preserves errors when a timed-out card leaves the stream,
  and does not turn a chosen option into a free-text retry. No backend contract change.
- 2026-10-19 — **The About you panel is four cards that open (#778)**: *What PPMA knows* shows its
  four sections (what you told PPMA, what it worked out, work at hand, work done) as compact
  cards in a grid, each with its title, count and a one-line preview. Clicking a card — a keyboard-
  accessible button — opens that section's full list with a Back control; counts match the lists, and
  a growing section no longer pushes the others out of view. Loading and `?sample=1` are unchanged.
- 2026-10-19 — **A request is answered once (#810)**: on the wake of a request from the PPMA
  inbox, `WOKE_BY` carries `answered_in_feed`, the reply the feed already gave it from memory
  (ADR-0040), and the decide framing says not to answer again. When every waking event is such an
  answered request, a decision whose only issued moves are a `ui.notify` or `ui.deliver_brief` to
  the inbox is not sent and is recorded as unmet. A reply that could not answer is no answer, so
  the Commander may still tell the user then.
- 2026-10-19 — **App events gate and extract before the ingest lock, one jurisdiction per burst
  (#859)**: a plain app event's gate and extract run before the space's ingest lock (spec §6.3a,
  ADR-0026 Amendment 3), and the ready events of a space — every one whose ledger `seq` is below
  the lowest still preparing, at most 8, in order — are judged by one `ingest.burst_jurisdiction`
  ask and one commit, which writes a decision naming every member as its trigger plus each
  member's progress record, so a restart owes nothing. A burst of one asks exactly today's
  `ingest.jurisdiction`; a permanent failure of a burst ask judges each member alone on today's
  path; noise from the gate is committed alone and never joins. The lock is unchanged (urgent
  work first) and user events never join a burst (#858's path is untouched); the background lane
  grows to 4 workers so app events prepare in parallel. Measured offline
  (DeepSeek-V4.1-Flash): 22.4 s vs 41.5 s for three events arriving together.
- 2026-10-19 — # 2026-10-19 — Re-reading engine-refused app events (#560)

  - A `NotClearedError` during ordinary app-event ingestion now records a structured `refusals/<event_id>` marker in the same commit as its failure: original decision id, engine name, missing labels, and timestamp.
  - The home warning continues to direct the owner to Privacy first. Once no engine remains blocked, it offers *Read again* for both import files and the bounded backlog of app events.
  - `GET /_local/events/refusals` returns `{"available": N}` and `POST /_local/events/read-again` returns `{"queued": N}`; both require owner authentication and a loopback connection. Only events refused in the last seven days are offered, up to 25 per request.
  - Core commits `queued` intent before Runtime submits the original ledger message using an explicit reread trigger. A restart requeues these claims. Their next decision cites the original failure; completion and `done` are atomic, and another clearance change or duplicate click never reprocesses a completed event.
  - A renewed trust refusal remains `refused`, with refreshed eligibility time. After exhausted transient lane retries the event is offered again for **owner action** (no automatic loop or restart required); other permanent errors become `done`. An evicted original ledger event is marked `gone` before claim, not queued forever. Re-read provenance survives optimistic re-apply. The original event is never appended twice, and engine trust remains enforced.
- 2026-10-19 — **The connection light reaches Connected (#531)**: the home status counted every
  GUI area, including ones only probed when their ☰ page opens (imports, flow, backup, …), so it
  read "Partly connected" forever. Only checked areas count now: all live is "Connected", any broken
  one "Partly connected"; the model-disconnected suffix and orange light are unchanged.
- 2026-10-19 — **Dispatch picks a checked-in agent (#855)**: the engine manager detects the CLI
  agents on the machine and every slot configured as an openai engine, and the owner checks agents
  in or out (`GET`/`PUT /_local/engines/dispatch`, persisted as booleans only; the GUI lists them
  next to the Main agent). The Core judges a dispatch's `difficulty` (`easy`/`medium`/`hard`, a
  tolerant answer field); HyperAgent's `RosterHarness` picks the checked-in, available, trusted
  engine by it — model and reasoning effort per difficulty, workspace-capable CLIs before URL
  engines — and records `engine: <kind>[:<model>] effort=<e>` on the dispatch result, with the
  agent in its provenance. With nothing checked in the main agent answers in text, as before;
  `--agent claude-code` counts as checked in implicitly. ADR-0028 Amendment 2 is proposed.
- 2026-10-19 — **A rate limit no longer disconnects the configured engine (#852)**: the call
  policy now runs per slot inside the runtime agent, so a 429, timeout, 5xx or dropped connection
  is retried (2, 4, 8, 16 s) before it can count as an outage; only a failure that outlasts the
  retries, or a refused key or provider, parks work and marks the slot failing. Test connection
  asks with `max_tokens` 1024, so a reasoning model has room to answer.
- 2026-10-19 — **JiuwenSwarm A2A offline groundwork (#807)**: `ClearedHarness` guards
  `Harness.run` with fail-closed sensitivity checks. An isolated `JiuwenSwarmA2AHarness`
  now builds text-only `SendMessage` requests and accepts only bounded completed text artifacts
  through an injected fake/async transport; it never automatically resubmits ambiguous requests.
  Offline regression sources cover refusals, identity, state, reasoning, budgets and concurrency.
  Draft #831 remains unwired: no real HTTP gateway, remote tool permissions or production backend.
- 2026-10-19 — **Emitted confidence is learned from outcomes (#821)**: `LearnedCalibrator`
  moves each command's prior (the `--calibration` per-type value, or `fast`) by the space's
  judged labels, per (phase, origin, app, type) and raw-confidence band, with a beta-binomial
  update that keeps the prior exactly below `min_labels` (10) labels. Judged = `path: asked`;
  `executed` is correct, `rejected`/`modified`/`dismissed`/`failed` are not; `expired`,
  `no_outcome` and `auto` outcomes are left out. Plan effect steps (`origin: plan`) and the fast
  phase learn only from their own labels. Each learned command commits
  `calibration/issued/<command_id>`; `[learning]` in the TOML tunes it; `/_local/status` has a
  `calibration` reliability summary (Brier, reliability table, per bucket).
- 2026-10-19 — **Linked-app orbit sits to the right of the Feed (#675)**: The connected-app desktop home layout displays the Feed on the left and linked-app bubbles on the right; narrow windows retain the stacked layout.
- 2026-10-19 — **The live meal test dates the lunch to today and checks the command it causes
  (#595, #596)**: `diet.meal_logged` carries `logged_at` 30 minutes before the test starts (UTC,
  timezone-aware), so every nightly covers "a lunch today leaving ~450 kcal"; after the run
  settles the test re-reads `/stream?app=diet` from the ledger start until the last decision's own
  command arrives (its `commands/<id>` records carry `decision_id`), asserts it targets `diet` and
  matches the issued id/type — conditional on the decision not being a noop — and `about_me`
  hold a statement naming the lunch (lunch/cheeseburger/fries/1450), not a merely non-empty view.
- 2026-10-19 — **Model outages keep observations pending (#679)**: a configured engine's
  connection, authentication or provider failure parks its trigger while ingress keeps recording.
  Reconnection resumes with a fresh Core view; a restart uses the existing ledger recovery.
  The home dot turns orange without ripples and says it is waiting for its model. A successful
  `/models` probe no longer clears a failed generation; System-1 outages fall back to main.
- 2026-10-19 — **Configure your model reads back saved settings (#780)**: a saved slot shows a
  read-only summary of its backend, URL, model and key state, and Save becomes Update until the
  fields are reopened and saved again (Cancel leaves them unsaved); unsaved slots stay editable. The
  provider selector is renamed Backend with an API choice, and the usage warning threshold is a
  free-form number field (any non-negative integer, decimals round, 0 = Off) with quick
  10k/20k/50k/100k buttons that fill it, persisting arbitrary values under the same browser key.
- 2026-10-19 — **A bogus link id no longer sinks an observation (#764)**: an `observe` whose
  `links` name an entry that is not there creates the entry anyway, leaving the unknown link out
  and naming it in the decision explain (`ignored link to unknown entry '<id>'`); before, the
  whole application was dropped (`create_entry: unknown entry`), losing the event silently.
- 2026-10-19 — **The Commander's plans reach Work at hand (#781)**: the owner-only `GET
  /v0/spaces/{space}/plans` reads a space's plans as `PlanView`s — a human title from the
  `about` entries and next step, the due time and step count, never raw ids. The About you panel
  lists active plans next to in-flight dispatches and sends stopped/ended ones to Work done.
- 2026-10-19 — **A proactivity dial (#820)**: Settings → *Proactivity* sets how readily PPMA
  acts on its own, in five levels (Off, Quiet, Balanced = today's behavior and the default,
  Active, Eager; `core/proactivity.py`, `/_local/proactivity`). A level sets which wake kinds
  reach `command.decide` (the rest are held with no model call and counted), one framing line,
  and the most asks in a row; at Off a plan's effect step is held. A user request is answered
  at every level. Auto-execute vs ask stays the app's (ADR-0006); moving it waits for #821.
- 2026-10-19 — **Raw command confidence helps during calibration cold start (#865)**: normal model-origin commands form an effective prior as `prior + raw_weight * (raw - prior)` with `raw_weight` defaulting to and capped at 0.5, so the uncalibrated self-rating never outweighs the configured per-tool prior; human-judged outcomes then move that same prior through #821 calibration and increasingly dominate it. Fast-phase commands and plan steps keep their configured priors.
- 2026-10-19 — **Resuming a session pays only for the same work (#784)**: a live experiment
  (`scripts/session_experiment/`, GLM-5.3, 5 lanes × 4 relevance grades × 3 arms × 2 reps)
  found that resuming a session costs about half the input of a fresh session on the same task
  and two thirds on the same project. A fresh session plus a short handoff note matches it on
  the same task (0.44–0.47 of fresh). On another project or an unrelated task, resuming costs
  1.2–1.5× fresh. Success was 118 of 120 with no difference between arms.
- 2026-10-19 — **Offline session-routing comparison (#785)**: a synthetic, deterministic harness
  compares skeleton links, fake summary/latest embeddings and a skeleton-first hybrid, reporting
  precision, recall, fresh-session abstention and drift sensitivity. No production routing changes
  or claims about live embedding quality.
- 2026-10-19 — **A shown notice no longer makes the Commander ask again (#834)**: a
  `ui.notify`/`ui.deliver_brief` the Commander saw open and that is answered `executed` while
  it decides no longer discards its answer as a relied-on change; `failed`/`expired` still do.
  Live (#688 scenario B) the thrown-away decide was 7.7–36 s, 19% of all measured request time.
- 2026-10-19 — **A user's own words take one intake call (#858)**: a `user.*` event that answers
  no command and resumes from no checkpoint is asked once (`ingest.intake`: the event, both
  surfaces, verbs and categories; records plus applications/deviations, never `unplaced`)
  instead of `ingest.extract` then `ingest.jurisdiction`; records of unknown categories are
  dropped and each application's `record` index remapped; app events, outcomes, continuations
  and imports keep the two calls, and rule 2 still surfaces a request whose intake failed;
  measured 6.8 s vs 12.7 s p50 offline (ADR-0026 Amendment 2, spec §6.2a).
- 2026-10-19 — **SQLite shutdown drains completed work (#825)**: closing a store explicitly
  removes the futures it has awaited, so a delayed completion callback cannot leave shutdown
  spinning on already-finished work. Cancellation shielding and connection ownership are unchanged.
- 2026-10-19 — **Status entries are files (#809)**: a PR records its status entry as a new file
  `docs/status/YYYY-MM-DD-<slug>.md` (one bullet, `docs/status/README.md`), never by editing
  AGENTS.md §2, so parallel PRs no longer conflict after every merge. The nightly
  `scripts/ci_status_summary.py` folds the files (and any dated entry still in §2) into §2's
  summary, moves them to `docs/status-log.md` and deletes them.
- 2026-10-19 — **Token usage shows session vs total with a dismissible warning (#779)**: a small
  display fixed bottom-right always shows tokens and calls for Session and Total; a saved change to
  the main Backend starts a new session, while an unsaved edit or an identical save does not. The
  warning sits beside the centered greeting and reads "Usage warning: token usage passed threshold
  of 20k"; dismissing it waits for the next whole multiple (2×, 3×, …), and a new session resets it.
- 2026-10-19 — **Usage warnings live by the counters (#870)**: the dismissible token-usage
  warning appears above the fixed bottom-right Session/Total readout, not beside or below
  the greeting. The threshold and dismissal behavior are unchanged, and the warning remains
  operable without blocking the rest of the page. The feed reserves extra bottom space on
  desktop and narrow screens, keeping its last card visible even if the warning wraps or the
  counts become stale.
- 2026-10-19 — **Git & GitHub connector runs on Windows (#851)**: Windows installs the standalone
  connector from `scripts/install.ps1`, stores its token with the OS keyring, uses cross-platform
  file locks for repository settings, and can run saved repositories through a per-user Scheduled
  Task. The PPMA contract and draft-only GitHub tool behavior are unchanged.
- 2026-10-19 — **Windows installation handles Unicode profile paths (#823)**: uv tool paths are
  captured as UTF-8 before PowerShell uses them, avoiding mojibake under Windows PowerShell 5.1.
- 2026-10-19 — **ADR-0041 proposed: Workers are checkpoints, not live sessions (#786)**: one
  Worker per exact work ID keeps an append-only transcript (a base surface, then change-stating
  committed deltas, inputs, reports and the Core's verdicts), replayed in a fresh call so it gets
  a session's cache hits as data; compacted in batches, one mission at a time per Worker. Nothing
  is built yet.
- 2026-10-19 — **Since the last nightly** (11 changes, in `docs/status-log.md`): ADR-0039
  (#718/#733/#735) lands: manifests carry `acts_as` and `ui_commands`; apps report `app.holder`;
  tools tag `holding: claim|release`. Rule 15 in `core/ingestor/holding.py` and
  `core/commander/holding.py` blocks work others hold. Owner-only `GET /v0/spaces/{space}/holding`
  and `PUT …/holding/{app}` pin `take_open`; the GUI’s *Work in this app* reads `GET
  /v0/spaces/me/holding`. `connectors/code` reports holders and adds
  `code.claim_issue`/`code.release_claim`; `--set-acting-token` sets `acts_as: own_account` (#734).
  Gmail’s first import now adds `newer_than:30d` (`window_days` 1–3650) (#749). Feed #738 syncs
  question windows with `/_local/feed/{id}/answer` and `Asker.notify(ref=)`, lists every
  `ui.notify`/`ui.deliver_brief` (`FeedItem.app`), routes space `me` `ui.ask` to `inbox`. Google 403
  `SERVICE_DISABLED` raises `ServiceDisabledError`; rate limits raise `ProviderError(429)`
  (#741/#747). Request box #662 answers from memory.
- 2026-10-20 — **ADR-0041's defaults are measured (#786)**: the proposed Workers ADR now says a
  cached prefix lives 10–15 minutes, renewed by use (no keep-alive calls); compaction at 2× the
  base (1.5× or fresh for Workers whose inputs mostly miss the cache), with a handoff note that
  carries no superseded values; a base of linked entries plus one hop; transcripts only for the
  same work ID, tool output stripped; idle timeout 7 days, cap 512 evicting the longest idle;
  retirement on `app.holder{closed: true}`; and a roster that prefers the Worker's engine and
  model without downgrading a hard dispatch. Still Proposed; no code changes.
- 2026-10-20 — **An ask can replay an ordered history (#913, part of #910)**: `AskRequest.history`
  holds `HistoryMessage`s (role, text, labels, sources); `openai_compat` sends each as its own
  chat message before the request's own, CLI agents join them into their prompt as
  `### HISTORY n (role)`, and the cassette key covers them. `DispatchEnvelope.transcript` is
  replayed by `MissionHarness` after the framing and effects, the newest input with `NOW` last.
  Engine and harness clearance count every message's labels (unstamped: every sensitive label).
  No caller sets a transcript yet; a request without history is byte-identical to before.
- 2026-10-20 — **Claude-compatible gateways keep PPMA's CLI isolation (#888)**: Claude Code asks copy only allowlisted provider variables from the user's settings while hooks, tools and MCP configuration stay disabled; non-Claude model families use PPMA's prompt schema and validation instead of the CLI's native `--json-schema` option.
- 2026-10-20 — **Switching the model backend and back keeps its settings (#904)**: each slot
  remembers every backend's last saved settings (`engines.json` `remembered`; `EngineView.remembered`),
  and a slot's API key stays in the keychain while the slot uses a CLI backend, for the URL it was
  saved with. Picking a backend in Configure your model refills its unsaved edits, else its
  remembered model, base URL and key state. Another URL, a cleared key or *Not configured* still
  deletes the key.
- 2026-10-20 — **OpenAI-compatible HTTP responses are bounded (#759, #760)**: Chat-completions transport reads at most 8 MiB plus a one-byte overflow probe, regardless of `Content-Length`. Oversized, invalid UTF-8, malformed JSON, or non-object envelopes fail as sanitized permanent inference errors; existing transient HTTP/transport classifications remain unchanged.
- 2026-10-20 — **The nightly fetches no git (#892)**: `soak` and `live` take the API tarball at `github.sha` (as `ci.yml`, #518), and `report` fetches `scripts/ci_nightly.py` through the contents API (as the gate, #510), so a github.com stall on hp-laptop no longer kills them. When the report cannot run, its last step fails the run with an error and a job summary saying no `source/nightly` issue was filed.
- 2026-10-20 — **Nightly results are readable without the CI machine (#900, ADR-0035 Amendment
  1)**: each nightly run uploads `soak-<run id>-<attempt>` (the soak report, `soak.log`, and the
  night's cassette) and `live-<run id>-<attempt>` (`live.log`) as CI artifacts, kept 30 days; a
  night whose cassette is not marked `synthetic` uploads nothing, so no real data leaves the
  machine. Every run, on or off, writes a summary of each job's result and artifact to the run
  page. Upload and summary steps are `continue-on-error`, so they never turn a green night red.
- 2026-10-20 — **Concurrent OpenCode reviews queue instead of failing (#927)**: each `opencode run`
  takes one of `REVIEW_SLOTS` (6) host-wide slots on hp-laptop (flock on
  `~/opencode-review/slots/<n>`), so reviews stay under the gateway key's 10 parallel requests.
  A 429 waits (until a near "Limit resets at", else backs off) and retries without spending an
  attempt, for at most `REVIEW_RATE_LIMIT_WAIT` (900 s). A review that still cannot run posts
  nothing and succeeds with a "not run yet" warning, so `merge-gate` reads "no OpenCode review of
  this commit yet", and the 15-minute sweep re-runs that review run 10 minutes after it ended (up
  to attempt 3; the Gate queue's auto job now has `actions: write`).
- 2026-10-20 — **An SDK app can reset sensing state when linked to another PPMA (#554)**:
  pairing remembers the last PPMA URL across unlink, and an optional transactional
  `on_new_install` callback resets app-owned sensing state while the SDK drops the previous
  install's pending command records, outbox and stream cursor. Initial links and reconnects to
  the same URL preserve sensing data; a same-URL reinstall still needs a stable PPMA install id.
- 2026-10-20 — **Plain shown notices no longer trigger an empty decision (#721)**: An auto-executed `ui.notify` or `ui.deliver_brief` without result or detail keeps its work answer, outcome label and skeleton evidence but creates no `answer` wake; the next substantive wake settles the answered work. All other outcomes retain their previous wake behavior.
- 2026-10-20 — **The nightly status fold keeps §2's text (#731)**: a bullet owns only its
  indented lines, so text that is not an entry (the §2 intro, a note) stays in §2 even below an
  entry placed above it; the night of 2026-10-20 would have moved the intro into the log (#880,
  closed). The new summary goes just above the older ones, summaries are kept by list order, and
  a new one is never dated before the newest held (a fix of #736's review that missed its merge).
- 2026-10-20 — **Surface overwrites retain intent (#697)**: user contradictions keep their
  links for rule 14 instead of being folded into same-identity evidence. Profile and situation
  entries remain distinct; situation expiry can refresh. Held work still reinforces its original
  holder-bearing entry (#792). Ordinary benign duplicates continue to reinforce.
- 2026-10-20 — **Commander explains missing capabilities before asking for preferences**: when no
  available app can perform a requested outcome, it distinguishes that capability gap from
  unanswered preferences and offers a useful next step.
- 2026-10-20 — **An oversize surface shrinks even when the trim ask times out (#835)**: when
  `ingest.trim` fails (it ran out of its 120 s budget on every attempt once the surface passed
  ~130k tokens) or leaves the surface over the threshold, the Core retires the stalest entries
  itself with no model (`core/ingestor/shrink.py`) down to 90% of the threshold: overdue
  situations, then situations, then extracted profile episodes; never stated, lasting or held
  entries, nor entries with open work. On a copy of the owner's data it took 162k → 74k tokens
  in 0.2 s; the remaining 74k is mostly held GitHub work.
- 2026-10-20 — **The layered delta track (#912)**: with `PPMA_WORKERS=on` and a live Worker,
  `Committer.apply` adds one `workers/track/<version>` record per commit that changes the
  external surface, in the same transaction: the change-stating text, the trigger, the entry ids
  and their sources (rule 13 resolves labels per ask). Reinforcement writes nothing; the same
  commit prunes what every live Worker's watermark is past. Off by default; no Worker exists yet.
- 2026-10-20 — **The dispatch roster refreshes when an engine changes (#934)**: the settings page
  re-reads the roster on `ppma:engines-changed` (and after a rejected check-in), so a slot that
  stops being an openai engine loses its "API engine" checkbox instead of sending an id the
  backend rejects. The API engine stays a real, checkable dispatch agent, as #855 intended.
- 2026-10-20 — **Missions hand over; dispatches name their work (#914, part of #910)**: `DispatchResult` gains optional `report_for_worker`, `handoff_note` and `handoff_applied` (ADR-0041 point 2), which the `mission.run` framing asks for; `DispatchRequest.work` is the exact Worker key, derived by the Core from the bound entries (one commitment's work URI, else one goal or commitment as `entry:<id>`, else none) and kept on the dispatch record. Nothing routes on it yet.
- 2026-10-20 — **Refusals are durable (#559)**: a refused ask commits an `ask_refusals/<decision_id>` record with its engine, level, missing labels, task and concerned event/import (named in the failed decision's basis too); `/_local/status` `flow.refused.recent` reads the newest 50 per space from committed state and marks each still blocked or now cleared against the current engine trust, so the home screen's "set aside" list survives a restart while the tally keeps the per-process counters.
- 2026-10-20 — **What an engine may see survives a backend change (#789, #769)**: a trust pin
  belongs to the slot's provider (kind and base URL), so another model keeps it; each remembered
  backend keeps its own pin, so switching back restores it; a switch to a provider with no pin of
  its own keeps the previous pin, marked `trust_kept_from` until the owner presses *Keep* or
  changes it in Privacy. Before, any such change fell back to cloud, `general` only, and PPMA
  refused every sensitive event without saying so.
- 2026-10-20 — **The gate reads a slice, not the whole surface (#950)**: `ingest.gate` renders a
  deterministic, model-free slice of the entries closest to the event under `GATE_SLICE_TOKENS`
  (about 4k tokens, `core/ingestor/gate_slice.py`), keeping the external/internal split and the
  sensitivity labels; shared words and ids, the source app and linked or held/open work rank the
  entries. A surface that fits the budget is returned whole, so small spaces and replays are
  unchanged; extract and jurisdiction still read the whole surface. Targets `ingest.gate`'s average
  input tokens (about 118k on the owner's install) falling below 10k (#677).
- 2026-10-20 — **The desktop app checks that its notifications reach you (#908)**: Settings ›
  Notifications sends a test notification and asks whether you saw it; on No it opens the
  system's notification settings. A home card and the tray offer the check until you say yes (the
  answer is kept in `~/.local/share/ppma-desktop/notify-check.json`). The OS can hide PPMA's
  notifications while Electron reports them shown (#891); detecting that without asking is still
  open on #908.
- 2026-10-20 — **The code connector can search public GitHub repositories (#941)**: the
  read-only `code.search_repositories` command returns bounded repository metadata by query,
  minimum stars and sort order, so existing PPMA plans can call it on a cadence. It does not
  evaluate technical merit or provide general web search.
- 2026-10-20 — **Refusals are pruned as they are committed (#559)**: the commit that adds an `ask_refusals/<decision_id>` record also deletes the oldest ones so at most 50 remain per space, through one `refusal_prune_deltas` helper reused by `Committer.record_failure` and the Commander's failed wake, so a long backlog no longer grows state or what `/_local/status` reads.
- 2026-10-20 — **Read again re-reads every missed app event (#902)**: one click claims all
  eligible refusals durably (no more 25-at-a-time count mismatch) and queues them on the
  background lane in bounded waves, so incoming app events keep flowing; a claimed event is
  `pending`, not missed, until its re-read ends. `GET /_local/events/refusals` now returns
  `{available, pending}` and the home card is replaced by its receipt while a re-read runs,
  returning only for events still refused afterwards.
- 2026-10-20 — **The nightly fold keeps headed entries and wrapped titles (#899 review)**: an entry file that opens with `# <date> — title` folds as one dated bullet, and the fallback summary names entries whose bold title wraps across lines.
- 2026-10-20 — **Google sign-in reads Windows static system proxy**: with
  `PPMA_GOOGLE_PROXY` unset, the Google-only bridge consults the current user's Windows
  WinINET proxy registry (including bypass) as well as macOS system settings. It does not
  inherit general `HTTPS_PROXY`, resolve PAC scripts, proxy non-Google/local traffic or
  disable TLS verification; PAC users can explicitly configure `PPMA_GOOGLE_PROXY`.
- 2026-10-20 — **Dispatches run on Workers (#915)**: with `PPMA_WORKERS=on`, the DISPATCH
  commit routes the mission by its exact work key, then by a unique link from its bound
  entries, otherwise fresh. A work key with no Worker creates one with a base of the linked
  external entries plus one hop. A busy Worker takes the dispatch as a pending input instead of
  a second mission, and an idle one appends the track deltas its labels cover. The runner
  replays the transcript as `DispatchEnvelope.transcript`. Keep the switch off: until the review
  step (#916) a Worker stays running after its first mission, so later dispatches on it wait.
- 2026-10-20 — **ADR-0041 accepted; Worker types and change-stating deltas (#911)**: the owner
  accepted ADR-0041 (mission Workers as transcript checkpoints, built under #910). New
  `core/workers/` holds the Worker record, partition, transcript messages and the `workers/live/`
  and `workers/track/` state keys; `core/surface/delta.py` renders a committed surface change as
  "field is now Y (was Z)", deterministic and blind to bookkeeping (confidence, counts, times).
  `PPMA_WORKERS` (default off) is read by nothing yet; no behaviour change.
- 2026-10-20 — **PR relevance review gate (#924):** after five merged PRs
  or a material linked Issue/dependency change, an old PR requires a fresh
  maintainer `pr/still-relevant` attestation. Gate auto, the merge planner and
  the pre-merge verification check current evidence; the 15-minute sweep
  deduplicates repeated evaluations while each preflight reads fresh facts.
  Body edits use GraphQL `lastEditedAt`, and declared same-repository
  dependency chains have bounded cycle-safe traversal. New Issues receive model-ranked,
  allowlisted candidate links only as nonbinding suggestions.
  See ADR-0043 and LABELING.md. The label is provisioned by the existing
  label-lint workflow on manifest push or maintainer dispatch.
- 2026-10-20 — **Since the last nightly** (58 changes, in `docs/status-log.md`): Privacy questions
  say which way data flows (#812); No dangling claims; held work keeps one entry (#792); Calendar
  events are labelled (#813); Windows gets a native PPMA desktop executable (#336); Desktop has a
  skippable startup screen (#680); Extract answers without deliberating (#688); A hand-over reaches
  the model (#718 live check); Copied-content provenance (#448, #578); Experimental early Commander
  wake (#405; `PPMA_FAST_EVENTS=on`, default off); Rule 13 lets PPMA give work back (#791, part of
  #718); ADR-0038 Amendment 1 accepted (owner, #738); Prompt-cache tokens are measured (#776, part
  of #677); Shorter reasoning for jurisdiction and decide (#688); The soak answers the PPMA inbox
  (#758); Actionable requests advance work (#685); HyperAgent hardening (#754); HyperAgent hardening
  (#755); Feed Why reasons and reply lifecycle (#683, #686); The About you panel is four cards that
  open (#778); A request is answered once (#810); owner action; The connection light reaches
  Connected (#531); Dispatch picks a checked-in agent (#855); A rate limit no longer disconnects the
  configured engine (#852); JiuwenSwarm A2A offline groundwork (#807); Emitted confidence is learned
  from outcomes (#821); Linked-app orbit sits to the right of the Feed (#675); Model outages keep
  observations pending (#679); Configure your model reads back saved settings (#780); A bogus link
  id no longer sinks an observation (#764); The Commander's plans reach Work at hand (#781); A
  proactivity dial (#820); Raw command confidence helps during calibration cold start (#865);
  Resuming a session pays only for the same work (#784); Offline session-routing comparison (#785);
  A shown notice no longer makes the Commander ask again (#834); A user's own words take one intake
  call (#858); SQLite shutdown drains completed work (#825); Status entries are files (#809); Token
  usage shows session vs total with a dismissible warning (#779); Usage warnings live by the
  counters (#870); Git & GitHub connector runs on Windows (#851); Windows installation handles
  Unicode profile paths (#823); ADR-0041 proposed: Workers are checkpoints, not live sessions
  (#786); ADR-0041's defaults are measured (#786); An ask can replay an ordered history (#913, part
  of #910); Claude-compatible gateways keep PPMA's CLI isolation (#888); Switching the model backend
  and back keeps its settings (#904); OpenAI-compatible HTTP responses are bounded (#759, #760); The
  nightly fetches no git (#892); Concurrent OpenCode reviews queue instead of failing (#927); An SDK
  app can reset sensing state when linked to another PPMA (#554); Plain shown notices no longer
  trigger an empty decision (#721); The nightly status fold keeps §2's text (#731); Surface
  overwrites retain intent (#697).
- 2026-10-21 — **Core CLI asks share one stable working dir (#951)**: codex and opencode ran
  every Core ask in a fresh `tempfile.mkdtemp(prefix="ppma-cli-")`, so codex's environment
  context (which carries `cwd`, sent before PPMA's prompt) changed each time and the provider's
  prompt cache could never reach #804's ordering. A Core ask now runs in one stable, empty
  directory per agent kind, model and PPMA instance (under `$TMPDIR/ppma-cli-<uid>`, or an injected `workdir_root`),
  cleared before each ask; missions keep their own workspace. Isolation is unchanged: the
  directory is outside the hidden config and data dirs, and the sandbox still hides the owner
  token and the data dir.
- 2026-10-21 — **Every click shows at once (#739)**: the clicked button spins with an "…ing"
  label until PPMA confirms the step (`js/pending.js`; inventory in
  `docs/specs/gui-click-feedback.md`). Ask keeps its text until `POST /_local/requests` returns,
  then shows the "Received" card at once and how far PPMA is with it; a send unconfirmed in 15 s
  says so. Gmail/Calendar connect, connector add, linking and model tests outlive the panel: the
  home screen spins "Signing in to Gmail…" until it can be linked. Question windows spin
  "Sending…", say "Received" and close, or say why PPMA did not take the answer.
- 2026-10-21 — **Repeated failures are one ledger run (#955)**: every failed or refused trigger
  still commits its own explainable decision, but identical failures (same space and reason, no
  30-minute gap) append `ppma.trigger_failed` only at the run's 1st, 10th, 100th, … failure, with
  `repeats` and `since` (shown on the tap's `failure`). A live install had 20,869 identical
  clearance refusals as separate events while a Gmail backlog drained.
- 2026-10-21 — **Fake HTTP Engine rejects non-finite JSON (#161)**: The offline OpenAI-compatible test server returns HTTP 400 without consuming scripted replies for `NaN`, `Infinity`, `-Infinity`, and finite-token numeric overflow; finite JSON numbers remain accepted.
- 2026-10-21 — **The feed shows a window answer at once (#954)**: answering or dismissing a
  question in the desktop window now updates every open feed panel immediately, from the inbox's
  memory of the closing, instead of waiting for the Core to commit the outcome and the next
  two-second tick.
- 2026-10-21 — **PPMA holds back noise before the gate, and lets it in again (#952)**: the gate's
  verdicts are counted per event pattern (app, type, sender, list, label, repo, kind); once a
  pattern has 20 noise verdicts at 90% or more, the Commander may install an intake filter on it
  (`filters[]` beside `plans[]`, ADR-0042, proposed), and the Runtime then holds matching app
  events with no model call (a decision names the filter; 1 in 25 still goes to the gate as a
  probe). The Commander lifts a filter when the surface shows those events matter, and a lift
  re-reads up to 50 held events, durably. `GET /_local/filters` lists every filter and what it
  held; Gmail facts now carry their labels and List-Id.
- 2026-10-21 — **A plan follows what it is about (#909)**: before each decide the Core checks
  the woken entries against the plans about them (and user commitments with nothing keeping
  them) and shows the gaps as `WOKE_BY.must_answer`; an unanswered gap gets one `plan_check`
  wake and then an unmet record, keyed on the entry's `last_changed` and the plan's version. A
  decision that amends a plan past its entry's `until` wakes the same way.
- 2026-10-21 — **A trim works on a surface of any size (#953)**: a surface over
  `TRIM_SLICE_TOKENS` (32k) is trimmed in slices, one `ingest.trim` ask each (at most 4 at a
  time): categories kept whole where they fit, an oversized one split by `last_seen`. Each ask
  sees only its slice, is labelled for it, and a failed slice no longer stops the rest (spec §10,
  prompts doc §7).
- 2026-10-21 — **Surface growth is measurable (#953)**: `GET /_local/surface?days=N` (loopback,
  owner-only) reads the `size` refs every creating framing and trim records into UTC daily
  cohorts, empty days included: the last and largest surface size, entries created and changed
  with each resistance level's add share, the trims with their before and after, and the current
  size, level and next trim trigger (`runtime/observe/surface.py`). Malformed refs are counted,
  not raised.
- 2026-10-21 — **The surface has no size limit, only soft forces (#953)**: a trim names no size
  to reach and compresses as much as it can; the Core's own trim retires only situations past
  their `until`, never stalest-first to fit 90% of the threshold. The trigger moves: the base
  (64k) or what the last trim left plus 25% (`surface/size`), so a surface of lasting entries is
  no longer trimmed on every commit. Jurisdiction, burst, batch and intake framings resist new
  entries at 50% and 100% of the base (update, merge or supersede first; a "new:" reason at the
  last level); adding is never refused. Each proposal's basis records `size` with created/changed.
- 2026-10-21 — **The Worker lifecycle retires and archives (#917)**: with `PPMA_WORKERS=on`,
  the commit that closes a Worker's work (a goal or commitment entry retired or reached, an
  `app.holder` report closing the commitment its `work` URI names) retires it: a `worker`
  skeleton node keeps its key, status, handoff note, verdicts, partition and missions, and the
  live record with its transcript is deleted, so it holds no delta back. A retirement that
  falls due while a mission runs is owed to its review, which retires it and hands its pending
  inputs back to the Commander as a wake. A Worker with no input for 7 days
  (`PPMA_WORKERS_IDLE_DAYS`, a committed `worker_idle` timer reconciled after a restart) is
  archived with its whole record on the node, and revives by its exact key — compacted in the
  same partition, reset into another. At most 512 live Workers per space
  (`PPMA_WORKERS_CAP`); over the cap the longest idle is archived, ties by fewest missions,
  never a running or pending one. A Worker still `running` a dispatch whose record is final
  (its review commit cut off by a restart) is settled once on start, its next mission resumed.
  `workers/stats` counts retirements and archives by UTC date.
- 2026-10-21 — **A mission's review settles its Worker (#916)**: with `PPMA_WORKERS=on`, the
  Core reviews each mission on its Worker in its own commit: the input, the mission's report and
  a verdict (accepted, modified, rejected, and why) join the transcript, and only a mission it
  did not reject replaces the handoff note. Inputs that waited start one next mission, in ledger
  order. A transcript past 2× its base (`PPMA_WORKERS_COMPACT_AT`) is compacted onto a new base
  with the dated note; a clearance or partition change, or drift, resets it (model and trust resets wait for the roster's engine preference, ADR-0041 point 7).
  Anything that falls due while a mission runs is owed until its review, applied as retire >
  reset > compact > next mission, and counted in `workers/stats`. Keep the switch off until the
  lifecycle (#917) retires and archives Workers.
- 2026-10-21 — **ADR-0042 accepted (owner, #952)**: intake filters are PPMA's own state, earned
  from the gate's noise verdicts (20 at 90% or more), installed and lifted by the Commander, and
  applied by the Runtime before any model call, as built in #966.
- 2026-10-21 — **PPMA asks only answerable questions, in plain words (#1046, #1048)**: every
  decide sees `RECENT_FAILURES` (the failed and rejected commands and dispatches of the last
  14 days), the framing has the model name the tool or dispatch that will act on an answer
  before asking (never asking for material PPMA could not use, and writing `ui.ask`/`ui.notify`
  text without internal names or jargon), and fixed rule 17 withholds an ask that repeats one
  the user answered when its follow-up failed on the same entry, until a newer successful
  outcome of the same tool; rule 15's ask now says what the user is working on in the app's own
  words instead of echoing the entry's claim text.
- 2026-10-21 — **A similar question offers the user's past answers as quick choices (#1045)**: an answered ask keeps the user's answer (shown in `ASKED`), and from the second similar `ui.ask` on the window carries up to three buttons with the user's own earlier answers — ranked by question overlap times a 30-day-half-life recency decay, not raw counts; the framing tells the model to offer them, and the Core fills them in when the model sends none, keeping free text.
- 2026-10-21 — **An unattended question window goes away by itself (#1043)**: a desktop question
  window with no interaction closes after 3 minutes (`PPMA_ASK_IDLE_MS`) — neither a dismissal
  nor *Ask me later*: the question stays pending in the feed, answerable there, and its window
  never opens again; typed-but-unsent text keeps it open. Every window also closes at its
  question's `expires_at` (the feed item now carries it) even while the feed cannot be read, and
  the Core caps a Commander-set `ui.ask` deadline at the expiry policy's lifetime (ADR-0038
  Amendment 2).
- 2026-10-21 — **Incremental backups detect budget-only changes (#157 B4)**: the
  snapshot fingerprint now includes budget limits, reservations and terminal/unknown
  liabilities, so periodic copies cannot be skipped merely because no Core event or
  space version advanced. No production S2 hard-cost admission is claimed.
- 2026-10-21 — **Stage B4 budget backup revision tracking (#157):** a
  transactionally maintained SQLite budget revision counter and nine mutation
  triggers avoid rescanning all historical reservations at every periodic backup.
  The marker advances atomically with budget ceiling/reservation INSERT, UPDATE
  and DELETE; idempotent and rolled-back work cannot advance it. Existing files
  without the complete revision schema continue to use the previous full-row hash
  until the budget adapter's atomic upgrade, so untracked liabilities are not
  silently dropped. This is storage/backup work only: real B2 provider cost
  admission, end-to-end money caps, and full application schema versioning
  remain open.
  The budget portion of the fingerprint is now O(1), but the existing Core
  event COUNT(*) and space_version SUM remain O(events + spaces), tracked
  separately rather than making an incorrect end-to-end O(1) claim.
  Repairing absent budget revision triggers rotates a durable generation and
  advances the revision before enabling the fast path; recreating a missing
  tracking table assigns a fresh generation. Both cases prevent a stale
  pre-gap backup marker from hiding writes made while tracking was disabled.
- 2026-10-21 — **The connectors run on the App SDK without its old workarounds (#630)**: the
  eventkit, code and outlook connectors use the SDK's plain `ContractClient` (it skips an
  unreadable stream frame itself, #550), answer domain refusals with `Refused` so PPMA sees
  `rejected` instead of `failed` (#551/#898), and reset their sensing state through the SDK's
  `on_new_install` hook when linked to another PPMA (#554) instead of their own `linked_to`
  tracking. EventKit's writes stay `local_tool` (EventKit has no marker field a `reconcile()`
  hook could find a create by, #935), the code connector's GitHub writes stay `tool()` without
  reconcile hooks (a pending review's comments cannot be read back), and the per-connector
  confirmation loops stay (the SDK exposes `pending_confirmations()`/`confirm()` but no loop
  that asks, #552); eventkit's migration still records the earlier install's outcomes as
  terminal rows so a redelivered command cannot run twice.
- 2026-10-21 — **Every ingest and command ask names its reasoning effort (#677)**: `ingest.gate`
  and `command.exit_check` ask with effort `low` and a 4096-token runaway cap (`GATE_BUDGET`,
  `EXIT_BUDGET`). `ingest.trim`, `ingest.batch_extract` and `ingest.batch_jurisdiction` ask with
  effort `low` and no cap (`TRIM_BUDGET`, `BATCH_BUDGET`). `converse.reply` keeps the engine's
  default. Before this they
  ran at the engine's own default, which on the owner's Codex install was `xhigh` from
  `~/.codex/config.toml`, for the most frequent ask of all.
- 2026-10-21 — **Oversized data URI attachments fail before engine egress (#992)**: Base64 and percent-encoded `data:` references now enforce the existing 20 MiB inline cap with typed zero-call preflight errors and offline boundary tests.
- 2026-10-21 — **A request's feed item is done only once its Commander ask has run (#1040)**:
  `Views.decided_on` read the wake records before the event's node, so a poll whose reads
  straddled the intake commit saw the node with no wake yet and called the request done before the
  Commander was asked; the nodes are read first now. Each event of a batch intake also waits for
  the wake (its `events`), not only the batch's first.
- 2026-10-21 — **The default model is DeepSeek-V4.1-Flash-1017 (#1036)**: `DEFAULT_LLM_MODEL`
  (`PPMA_LLM_MODEL` unset), the OpenCode review (`tools/opencode-review`), the nightly status
  summary and the `AUTOLABEL_MODEL` fallbacks moved from `DeepSeek-V4.1-Flash`, matching the
  hp-laptop box's default. Measurements in earlier docs were taken on the old model.
- 2026-10-21 — **The desktop app speaks the GUI's language (#1042)**: the tray, the notifications
  the shell composes, question windows, the startup screen and native dialogs follow Settings →
  Language. The page reports the pick over `ppmaShell.setLanguage`; the shell keeps it in
  `~/.local/share/ppma-desktop/language.json`, so the tray is right before a window opens, and
  follows the system when nothing was picked. Strings go through `desktop/i18n.js`'s `t()`,
  keyed by English as in the GUI; the Chinese is `desktop/i18n-zh.js`. PPMA's, models' and apps'
  words are shown as they came; English is unchanged.
- 2026-10-21 — **E2E closure inventory is read-only (#988)**: a manual main-only workflow reports open Issues as implementation remaining, not run, disabled, skipped, failed, blocked, stale or verified; Stage A accepts no evidence files, a later producer must independently verify Issue/SHA/fingerprint/route-bound receipts, and the inventory never mutates Issues.
- 2026-10-21 — **A slot's API key is bound to its base URL in the keychain (#936)**: the keychain entry stores `{"base_url", "key"}` and the key is handed out — on load, for draft probes, for the health probe and for `has_api_key` — only when the entry was saved for the URL the request targets; a plain pre-#936 entry is bound once, on first load, to the URL `engines.json` names for its slot and rewritten right away.
- 2026-10-21 — **A near-miss entry id no longer drops the user's words (#961)**: before an intake
  verb applies, an entry id that is a near miss of exactly one existing entry (a stripped `:n`
  suffix, case, or edit distance at most two) is repaired to the real id and the repair is named
  in the rationale; an ambiguous near miss is still dropped as before.
- 2026-10-21 — **Gate replies wake immediately (#943)**: PR conversation comment changes now re-evaluate the automatic `merge-gate` directly; the scheduled sweep remains a fallback for inline review replies and thread resolutions, whose Actions events do not run trusted main code.
- 2026-10-21 — **The gate no longer crashes on a queued check run (#1019)**: `ci_gate.py` orders
  the runs of one check by GitHub's check run `id` (`latest_runs`), so a queued re-run of a green
  check keeps tier 1 pending ("`check` is still queued") instead of raising `TypeError`, and a
  run that has not started is never read as having run before the PR's base changed (#1021).
- 2026-10-21 — **Gmail and Calendar import again after a move to another install (#1060)**: both
  connectors register an `on_new_install` hook that clears the old install's cursor and every
  seen/thread/holder/write table inside the SDK's switch transaction, so the next sync is a first
  import again; a sync that overlapped the switch is discarded by a generation guard.
- 2026-10-21 — **Gmail's events are personal (#1034)**: `gmail.message_received` is declared
  `sensitivity=personal` (ADR-0033), so an incoming message is no longer treated as health,
  financial and personal at once; a manifest test keeps every emitted type labelled. The other
  connectors (code, eventkit, gcal, outlook) already declared `personal` and were left as they
  were.
- 2026-10-21 — **Gmail reports `app.holder` per mail thread so mail Workers retire (#1007)**: the
  connector keys a thread as `gmail://thread/<threadId>` (the same URI its message events now
  carry) and reports it once when its state changes — open as `holder: none`, `closed: true` when
  the thread is archived (INBOX gone from every message) or trashed, while a reply, a read or
  silence never closes it. The history sync now requests `labelAdded`, `labelRemoved` and
  `messageDeleted` beside `messageAdded`, and a small per-thread memory keeps repeat syncs silent;
  a close is reported only once Gmail's whole thread (`threads.get`, metadata) confirms it, and a
  thread it cannot read stays as last reported. After history expires every known thread is read
  whole again, so an archive or a restore in the gap is seen; an install upgraded from before
  thread state reads the import window's threads once.
- 2026-10-21 — **The GUI speaks Chinese (#946)**: Settings → Language picks English or 简体中文
  (first run follows the browser; the choice is kept in the page's local storage). Every string
  the GUI writes itself goes through `t()` in `gui_assets/js/i18n.js`, keyed by its English
  text, so an untranslated string shows in English; catalogs live in `js/i18n/<code>.js`, and
  `python -m scripts.i18n_report` lists what is untranslated. Dates and numbers follow the chosen
  language. What PPMA, its models and apps write stays in the language it was written in.
- 2026-10-21 — **Unverifiable hard-money requests stay local (#157 B3)**: The live OpenAI-compatible, Claude Code, Codex and OpenCode adapters refuse `AskBudget.max_cost_usd` before any HTTP POST or CLI spawn (`UnverifiableBudgetError.calls=0`). OpenAI-compatible HTTP 400 fallback cannot remove an unverified monetary bound. This is only a zero-egress safety guard; production Space/day plus Dispatch monetary admission and verified provider ceilings remain open on #157.
- 2026-10-21 — **An HTTP 400 compatibility resend counts as another model call (#157)**: OpenAI-compatible asks report both physical HTTP sends on success, error, shape re-ask and CallPolicy retry; the tally and take cap reconcile the same counts. A request with an explicit monetary ceiling raises `UnverifiableBudgetError(calls=0)` before OpenAI-compatible HTTP egress until a trusted provider cap and Space/day/Dispatch reservations exist. This does not complete #157 B2–B4.
- 2026-10-21 — **HyperAgent shape validation (#155)**: blank non-truncated text is re-asked
  once in plain text, then rejected; JSON arrays with `items: false` reject every uncovered
  element even without `prefixItems`. Offline regressions cover parsing and HTTP adapters.
- 2026-10-21 — **Minimal HyperAgent protocol semantics (#412)**: documented existing Core ask
  and Mission harness field ownership, untrusted output context and no hidden continuation;
  added offline Core/Missions contract regressions without introducing another port.
- 2026-10-21 — **HyperAgent physical re-ask conformance (#161)**: Offline OpenAI HTTP and Claude Code runner probes independently assert exactly two physical invocations on repaired and terminal double-invalid answers, so a misleading `AskAnswer.calls` cannot conceal extra engine work.
- 2026-10-21 — **The inbox is a tool only in the space it reads (#646)**: the PPMA inbox
  follows one stream, the owner's space `me`; in any other space TOOLS leaves it out and a
  `ui.*` to it (a command, a plan step, or a Core notice) is unmet with a reason naming the
  space, instead of a command nobody follows waiting unseen for its expiry.
- 2026-10-21 — **The inbox's space rule neither misdirects nor hides a reason (#646)**: in a
  space the inbox does not read, the TOOLS note sends a `ui.*` its app does not take to an app
  that takes it (never to the absent inbox), a command to the inbox there reports its type or
  payload problem first with the space note appended, and `space` is a required argument of
  `check_command`, `render_tools` and `validate_op`, so no caller silently skips the check.
- 2026-10-21 — **Unbindable and malformed keychain entries fail closed (#936)**: a plain pre-#936 entry that no load can bind (its slot names no openai URL) is deleted on load, on a save that supplies no key and on Disconnect, never left in the vault to be bound to a later saved URL; a keychain value that is a JSON object but not the bound shape is malformed — never a key, never rewritten; and the once-only bound-form rewrite is best-effort, so a keychain that refuses it still hands out the key for the session and retries on the next load.
- 2026-10-21 — **A follow-up mission's request extends the previous one verbatim (#1009)**:
  DeepSeek-V4.1-Flash caches whole earlier requests and hits only when a new request starts with
  an entire one, but a Worker's transcript kept a re-rendered `Mission:` summary instead of the
  body the harness sent, so every follow-up mission got 0 cached tokens. `DispatchResult` now
  carries `sent_input` — the exact text of the last user message of the mission's request (the
  rendered body, `NOW` included; `None` when not known, e.g. attachments or a recovered review) —
  set by `MissionHarness` on completed and post-request failures alike, and the Core's review
  appends it as the mission's INPUT message (same kind, labels and sources), so mission n+1's
  wire request extends mission n's byte for byte; with a transcript the answer schema rides in
  the stable instructions (`AskRequest.shape_in_instructions`) and the body closes with a short
  pointer to it, so a kept input is only the mission's own sections (ADR-0041 Amendment 1).
  Pending inputs that never ran keep the rendered text. No contract change.
- 2026-10-21 — **Mission timeout regression waits for process readiness (#843)**: the process-tree cleanup test now expires its injected timer only after both the stand-in CLI and its child have started, so loaded machines no longer spend the test's wall budget waiting for process scheduling.
- 2026-10-21 — **Invalid model usage is normalized (#991)**: HTTP and Claude Code adapters treat non-finite provider token counts as invalid usage rather than raising `OverflowError`; offline regressions cover malformed usage and physical-call accounting.
- 2026-10-21 — **A relink during a poll still reimports (#630)**: the `on_new_install` hooks no
  longer lose a history reimport to a poll that is mid-read — the code connector bumps its
  existing generation counter and the eventkit and outlook connectors gained one their `sync`
  checks like the existing `writes` check, so an in-flight poll discards its result instead of
  committing `first=False`/`imported=True` over the reset. Each hook only writes the reset inside
  the install-switch transaction and marks it pending; the next poll re-reads the saved state, so
  a switch that rolls back after the hook leaves memory and the database as they were.
- 2026-10-21 — **A request gets the action or a question, never PPMA's reasoning (#1008)**: the
  live request test got a `ui.notify` "Request received" whose body was the Commander's review
  ("Nothing else is open, so no dispatch or plan is needed"): the model issued nothing for the
  request and rule 2's fallback sent the review as the answer. The fallback now writes its own
  words ("About your request": looking into it, or could not act yet), never the review, and
  adds nothing when the requesting app's own tool answered (`diet.suggest_meal` in diet). The
  decide framing says a `user_request` is answered in the decision: the action, a sensible value
  from the request, or a `ui.ask` for the one missing input; `review` is never shown to the user.
  A second cause showed live (3 of 5 answers on DeepSeek-V4.1-Flash): the model wrote
  `suggest_meal` for `diet.suggest_meal`, the Core dropped it as an unknown tool, and the request
  went unanswered; a bare tool name is now read as the target app's own declared tool. The live
  test now requires `diet.suggest_meal` or `ui.ask` and prints the decide answer. No contract
  change.
- 2026-10-21 — **Required CI parity (#163)**: Tier-1 `check` now executes the reviewer-tool, connector-linking, and offline connector-upstream gates already required by local `make check`; structural negative tests reject omitted or nonblocking steps.
- 2026-10-21 — **PPMA no longer needs the health suite (#1028)**: `tests/native_app/` is a
  minimal native App on the bridge SDK. `make conformance-linking` always starts it, so the
  native-app link, fact and unlink test runs in every `make check` instead of being skipped
  without `--suite`. `scripts/bridge_smoke.py` runs on it with no suite checkout. The suite-only
  user demo (`scripts/bridge_demo*.py`, `start-demo.cmd`) and `ci_hygiene.py`'s suite photo
  rules are gone. The suite repo is archived, its hp-laptop runners are removed, and its four
  still-relevant issues moved to PPMA (#1031–#1034).
- 2026-10-21 — **A Worker's roster keeps its engine and model (#1006)**: a dispatch carries the Worker's partition engine, model and trust generation as an opaque `DispatchEnvelope.preferred_engine`; the roster keeps it when it is checked in, available, trust-cleared, at its old generation and at or above the difficulty's tier (a hard dispatch is never downgraded), so a follow-up stops paying a cross-model cache miss. The engine the mission actually ran is written back to the partition at review, so a differing engine or model resets with reason `model` and a changed trust generation with reason `trust`, counted in `/_local/status.workers.resets`.
- 2026-10-21 — **S1 engine-version cassette key foundation (#158)**: An opt-in replay key combines complete canonical ask identity with explicit engine identity and immutable version, so different engines, revisions, trust contexts and legacy S2 cassettes cannot silently reuse the same recorded answer. Missing versions are rejected. Runtime S1 selection, complete scenario zero-network replay and ledger equality remain open on #158.
- 2026-10-21 — **Full-surface asks render an append-only layout, so the prompt cache hits
  (part of #677)**: `core/surface/layout.py` keeps one rendered base per `(space, surface,
  task)` and sends it byte-for-byte, then a fixed separator and an append-only log of the lines
  that changed since (a later line for an id wins). A rebase is plain `render_surface`: when an
  entry shown in the base or log left the surface, or answered open work a shown line carried settled
  (the ask's sensitivity labels must cover every line sent, ADR-0033),
  on the first render, after 10 idle minutes, when the log outgrows the base, or once re-sending
  the log at the cached price has cost one rebase at the uncached price
  (`PPMA_CACHE_PRICE_RATIO`, default 10 for OpenAI; about 50 for DeepSeek). One registry per
  Core, shared by the Ingestor and the Commander (`bootstrap/wiring.py`), serves jurisdiction,
  burst and batch jurisdiction, intake, whole-surface trim, decide and exit check; the gate's
  slice, sliced trims and size measurement stay plain. Framings and block sets are unchanged;
  replay cassettes recorded before this re-record once a full-surface ask extends a base.
- 2026-10-21 — **A reconnected command stream retires its "disconnected" entry (#603)**: a
  confirmed outage still goes through ordinary memory intake (the entry is the model's), but the
  Core now records the entries a disconnect event created under `outages/<app>` and
  retires them deterministically, as the Core actor with the reconnect event as provenance, when
  an `ok` stream status for that app is ingested — in the same run as the disconnect, or at once
  when the ok was ingested first — never by deleting rows, and without trusting the model to do
  it. A repeat disconnect merges what the previous record still names into the new record.
- 2026-10-21 — **The usage panel splits cached and uncached tokens (#677)**: each row of the
  GUI's usage dock reads `<uncached> new · <cached> cached · <output> out · <calls> calls` in
  compact numbers (`/_local/status`'s `input_tokens` includes the cached part; the uncached
  part is `input_tokens - cache_read_tokens`, clamped at zero), with a line saying why cached
  input is cheap and
  a note line for asks whose engine did not report cache use. The warning threshold now
  applies to billable-equivalent tokens — uncached input plus output; cached input is
  excluded — and the threshold setting in the GUI says so. A session baseline stores the
  per-field counts (`input`, `output`, `cache_read`, `calls`); a tokens-only baseline (an
  older browser) shows the session total only until the next session begins, and a backend
  without the cache fields falls back to today's single total. Restart detection covers the
  new fields.
- 2026-10-21 — **A Worker only compacts from a floor, not a tiny base (#1010)**: the size
  threshold is `factor × max(base_tokens, floor)`, floor `COMPACT_FLOOR` = 2000 tokens
  (`PPMA_WORKERS_COMPACT_FLOOR`), so a base near 250 tokens no longer compacts after every mission
  and the next mission reuses its transcript.
- 2026-10-21 — **Mission Workers are on by default and visible (#918)**: `PPMA_WORKERS` defaults
  to on (`off` runs every mission fresh, as before). `/_local/status` has a read-only `workers`
  block per space, present with zeros when no Worker exists: live counts by status, pending
  inputs, retired and archived today, compactions and resets by reason, routing by rule (each
  routed dispatch is counted in `workers/stats`), the delta track's length and size, how far the
  oldest live watermark trails, and the prompt-cache read/write tokens of `mission.run` calls
  (the tally now counts cache tokens per task). The soak report carries the block and prints a
  `workers` line. ADR-0041's eight steps under #910 are all in.
- 2026-10-21 — **E2E evidence is SHA-bound and budgeted (#988)**: a manual trusted-main workflow cold-installs the locked tree on the registered executor and routes existing offline or synthetic-soak tests; it refuses unsafe/unavailable live, health and Windows lanes, caps real-model calls at 60, and publishes redacted PASS/FAIL/BLOCKED/NOT_RUN evidence whose tested commit, source inputs, assertions, runner and artifact digest can be revalidated. It never verifies an Issue's acceptance or closes one.
- 2026-10-21 — **The reply's language follows the user's turn (#931)**: A converse reply (the
  request box's answer included) is now asked for in the language of the turn itself: an
  explicit request (`请用英文回答`, `Please respond in Chinese`) wins, else the turn's own
  language (Han characters carry the sentence; code, URLs and numbers show none, and such a
  turn falls back to the conversation's last clear turn in the space's newest ledger window,
  then English), with Traditional detected from Traditional-only characters and "Chinese"
  without a script inheriting the turn's. The framing carries one instruction to write the
  whole reply in that language whatever the rest of the request is written in, never
  translating identifiers, code or quoted text. The Commander's `ui.*` commands are tracked
  separately.
- 2026-10-21 — **Record/Replay preserves prompt-cache usage (#158)**: Version 1 cassettes now
  store reported cache read/write token counts for replay hits and inference tallies. Older
  cassettes still load with unknown (`None`) counts; zero stays distinct from unknown.
- 2026-10-21 — **Since the last nightly** (28 changes, in `docs/status-log.md`): With
  PPMA_WORKERS=on, Workers now have ADR-0041 foundations (#911), dispatch routing (#915),
  per-mission review (#916), and retire/archive lifecycle (#917); Committer.apply writes
  workers/track (#912). Surface handling changed: ingest.gate reads a deterministic slice under
  GATE_SLICE_TOKENS (#950); trims slice at TRIM_SLICE_TOKENS=32k with soft forces and GET
  /_local/surface?days=N (#953); filters[] can hold noisy events (#952); when ingest.trim times out,
  core/ingestor/shrink.py retires stalest entries (#835). Refusals persist in ask_refusals and prune
  to 50 (#559); Read again re-reads all missed events via GET /_local/events/refusals (#902); trust
  pins survive backend changes (#789, #769); #951 gives Core asks one stable working dir; #739/#954
  give immediate UI feedback. DispatchResult handoff fields and ppma:engines-changed roster refresh
  also landed (#914, #934).
- 2026-10-22 — **Old PRs are re-checked by the AI review, not a person (#1027, #1057, #1063)**: the relevance
  gate waits for twenty merges (was five) or a linked Issue change, then the sweep asks main's
  OpenCode review to re-judge the head against what merged since and the Issues' current text.
  "Still relevant" clears it; "may be stale" fails `merge-gate` with the reason and a PR
  comment saying what to do (#1063). The maintainer `pr/still-relevant` label is an optional override (ADR-0043 Amendment 1).
- 2026-10-22 — **A question window's close mark dismisses it at once (#1043)**: every desktop
  question window has a × (top right; the Escape key and the OS close button mean the same) that
  posts the feed's dismiss route once — the person's immediate ignore signal, so PPMA never asks
  that question again and its window never opens again — while the unattended close, the expiry,
  a question closed in the feed, *Ask me later*, "Received" and the app quitting are not
  dismissals (ADR-0038 Amendment 3).
- 2026-10-22 — **The merge-gate sweep comes from hp-laptop's timer (#943)**: the 15 minutes that
  AGENTS.md §11 promises are now dispatched by a systemd user timer (`tools/ci/gate-sweep.timer`,
  running `tools/ci/gate-sweep`) that issues `gh workflow run gate-queue.yml -f sweep=true` from
  `main`, one dispatch at a time; GitHub's `schedule` of the same workflow fired only every few
  hours and is now the fallback (ADR-0021 Amendment 8). Inline review replies and thread
  resolutions no longer wait on GitHub's scheduler; PR conversation replies still wake the gate
  directly (#986).
- 2026-10-22 — **Missions routing and lifecycle ADR drafted (#1030)**: ADR-0044 is Proposed,
  recording scoped subscriptions, Core-owned state, confirmed pause, event fan-out and typed
  reporting; interface details and project acceptance remain open. No runtime behavior changed.
- 2026-10-22 — **HyperAgent completion redirects are refused (#1062)**: the standard-library
  OpenAI-compatible HTTP POST transport no longer follows any 3xx redirect, preventing a provider
  endpoint from forwarding a stored API key or request body to another URL. Offline tests cover
  cross-origin host/port, TLS downgrade, same-origin redirects, and direct completion responses.
- 2026-10-22 — **Stream observations land in a fixed order (#1047)**: the liveness observer
  walks its streams sorted, so the first `ppma.app_stream_status` events of streams observed
  together no longer take an order — and ULIDs — that follow the observer's insertion history.
  The record/replay night pins that one observation before the history import, so both takes
  ask the same gate questions and carry the same entries in the same places.
- 2026-10-22 — **The operations begin on settled work (#1047)**: a commander wake that closes a
  finished command or dispatch can still be due when the operations are posted; the gate's
  `open_work` slice would then differ between the two takes. The night now waits until no work
  record is owed a closing decision before the first operation, so both takes compose the same
  gate question.
- 2026-10-22 — **The OpenCode review can read linked Issues (#1095)**: `opencode-review.yml`
  grants `issues: read`, so the relevance judgement from #1069 sees the PR's linked Issues
  instead of getting HTTP 403 and answering "Relevance: not judged". PRs blocked only by
  staleness get a real `current`/`stale` verdict again, without a maintainer label.
- 2026-10-22 — **A stored attachment refused before egress spends no call (#1085)**: a
  `files://` attachment whose file is gone or over the inline cap now raises `AttachmentError`
  with `calls = 0`, like the `data:` preflight failures in the same module. A capped take keeps
  the call it never sent, and a failed mission records no `sent_input` for a body the engine
  never received.
- 2026-10-22 — **ADR-0045 accepted: execution-policy defaults and the interruption budget
  (#1031)**: defaults by effect (create 0.6, reversible update 0.7, delete and external 0.85,
  `send` (#1108) always asks); thresholds stricter at once after a wrong auto and looser only
  slowly; one screen in PPMA's app to see and pin every app's policy; a missing confidence asks
  whatever the threshold; quiet hours plus a daily cap as an owner setting the Core enforces.
  Code follows in #1102–#1105.
- 2026-10-22 — **A slow model can be given a longer per-ask limit (#564)**: `--agent-timeout`
  sets the wall bound of every ask that names none (120 s when unset), through the call policy
  rather than each task's budget, so a dispatch envelope keeps its own bound. `AskBudget` now
  leaves `max_seconds` unset by default, and the adapters fall back to 120 s only when no call
  policy applies. `PPMA_LLM_TIMEOUT` stays the transport timeout; `build_llm_client` raises it
  when the configured ask limit is longer, so the transport never cuts an ask first. The soak and
  both nightly jobs pass `SOAK_LLM_TIMEOUT`: the soak as `--agent-timeout` (whose stall guard now
  follows the limit instead of staying at 600 s), the live tests as `PPMA_AGENT_TIMEOUT`, and each
  summary records the limit. The soak's phase and drain guards follow the limit too, and both
  nightly job caps are derived from it — every guarded unit the job runs, not one (soak: both
  phases' phase and drain; live: every test's outer waits) plus setup — so a slow night fails its
  own guard with a report instead of being cancelled by GitHub first. Tests show a configured
  limit replacing an unset bound, a task's
  own bound surviving, a deadline still winning, the CLI flag reaching `build`, the derived bounds
  and job caps at 120 s and 600 s, and infinite or non-positive values refused.
- 2026-10-22 — **Answering PPMA's question about an unplaced response lets it act (#1117)**: an
  entry PPMA marked unplaced (rule 12, ADR-0032) counts as accounted for once the user picks an
  option of a `ui.ask` about it, and the answered ask is a valid premise (ADR-0032 Amendment 2).
  Before, the user chose "move the tennis match" and every move was withheld. Free text, a
  denial, or a dismissed or unanswered ask still places nothing.
- 2026-10-22 — **An app's record stays until its app changes it (#1122)**: primitives rule 10
  (ADR-0025 Amendment 1, proposed): neither the user's words nor another app retires an
  `origin: app` entry, and the Core (a let-go, a trim) retires it only once its `until` has passed;
  only the app gives it an `until` or brings one forward. A user's `supersede` of an app's record
  is applied as a `contradict`. A trim can no longer retire a calendar event the user wants moved
  as "stale", so the Commander keeps the `event_id` it needs for `eventkit.move_block`.
- 2026-10-22 — **The ask prefix share is measured offline (#783)**:
  `scripts/report_ask_prefix.py` plays the synthetic soak night in process on the fake agent (no
  model call) and reports, per task, the share of each repeated ask's wire text that repeats the
  start of an earlier ask of the same task — what a provider's byte-prefix cache can serve at its
  cached rate. It takes `--runs` nights and reports the median, because the night's concurrency
  changes how often a task is asked, and it compares two refs with `--before`. Run at the first
  parent of #804 and on `main`, three nights each: 11.3% before, 41.1% after (`ingest.gate`
  5.5% → 45.0%, `command.decide` 18.5% → 55.8%). It writes only lengths and ratios, never prompt
  text.
- 2026-10-22 — **The ask timeout and attachment rules are written down (#601)**: one ask has one
  wall bound (`AskBudget.max_seconds`, 120 s by default, or its `deadline` when set), and every
  attempt gets what remains, so its retries, backoff and shape re-ask share the bound instead of
  multiplying it; a deadline may exceed 120 s and then `max_seconds` caps one attempt. A spent
  budget is permanent (`BudgetExhaustedError`), so the lane's two attempts are for an unavailable
  engine, never for a timeout. What adds up is the number of asks — a photo's gate, each extract pass (one or two if
  extract names additional categories), and jurisdiction have separate bounds — so the bound
  covers one ask, not the wait for one meal. §13.3 and
  the prompts doc now name which asks carry an event's bytes: gate, extract, `ingest.intake`,
  batch extract and the Commander, never jurisdiction, a burst or batch jurisdiction — an ask
  that shows the event without the bytes renders the resource `not attached`, and batch
  jurisdiction's chunk names no resources at all. Five tests lock the boundary. The 9-minute
  photo meal is not reproduced offline; a live run on a provisioned machine remains.
- 2026-10-22 — **The one-time `until` backfill is bounded (#1178)**: episodes already past their
  natural end leave one a minute instead of all at once; the migration checks its marker before
  reading any entry; and the rule-10 exemption accepts only the one fixed migration actor
  (`primitives.BACKFILL_ACTOR`) and only an end still ahead.
- 2026-10-22 — **A report that nobody holds a piece of work is a bare hold, on no surface
  (#1107)**: the `commitment` a `holder: none` or `unknown` report creates stays active, so rule
  15 still gates and claims the work first. No surface shows it, it wakes no one and trimming never
  sees it, until anything else is true: an ordinary event about the work reinforces it, someone
  holds it, it is offered or handed over, or PPMA claims it (ADR-0039 Amendment 1). On the
  owner's install this takes 729 bare holds (633 inbox threads, 96 unassigned issues) off every
  jurisdiction and decide ask: the surface goes from about 294k to about 152k tokens, with
  nothing retired.
- 2026-10-22 — **Concurrent budget processes wait instead of failing (#1078)**: opening the
  monetary budget ledger takes SQLite's write lock up front (`BEGIN IMMEDIATE`), so the busy timeout
  applies; a read-then-write upgrade failed at once with `database is locked`.
- 2026-10-22 — **PPMA can be allowed to change events in chosen calendars (#1094)**: Settings →
  Privacy has a card "What PPMA may change" listing the Mac's calendars by account, each off until
  you switch it on. A switched-on calendar lets PPMA move and add events there through
  `connectors/eventkit`; PPMA's own calendar stays always writable and a write anywhere else is
  still refused (`NotPpmaItem`). The switch lives in PPMA (owner-only
  `GET /v0/spaces/{space}/write-scope`, `PUT …/write-scope/{app}/targets[/{target}]`, ADR-0037
  Amendment 1) and the connector reads it every few seconds; events now carry `writable`.
  Deleting still asks first. Live Apple Calendar behaviour is not covered by tests.
- 2026-10-22 — **A challenge survives a merge, either link side lets a correction give way, rule 19 reads only what changed (#1162)**: rule 14's `merge_restatements` hands the retired entry's `contradicts` link to an app's record over to the entry kept; `give_way` accepts the link held on the app's record (or one it replaced) as `challenges` does; and `yield_to_app` takes the run's `Surfaces.changed_ids()` instead of scanning every entry per event.
- 2026-10-22 — **A contradicted app record is marked `challenged` by the claim stated last
  (#1143)**: rule 10 stays (only its app retires an app's record). Of the user's correction and
  apps' records the newer claim (`times.stated`) prevails, and every surface marks the other
  `challenged` (`core/surface/challenges.py`); an app's changed report takes the user's entry back
  (spec §14 rule 19), an unchanged one does not. *Forget this* is offered on app records again, as
  a challenge; `Statement.challenged_by` (additive) lets *What PPMA knows* hide the overridden
  record and say the app itself is unchanged. ADR-0025 Amendment 1 revised and
  accepted by the owner.
- 2026-10-22 — **A code report says how many folded changes it left out (#1160)**: a report's
  `also` list keeps the newest 20 folded changes and now carries `also_omitted` (declared in the
  manifest) counting the older ones, and `ppma_code.replay` counts the omitted ones in its totals.
- 2026-10-22 — **A re-folded code report's omitted changes count once (#1213)**: `ppma_code.replay`
  counts an already-settled report's own `also_omitted` in its "left out of `also`" column and
  names urgent changes the cap left out next to the dropped ones, and a re-fold drops the lead
  settled report's stale `also_omitted` before setting its own.
- 2026-10-22 — **The `code` connector reports a round of activity once (#1147, part of #677)**:
  after its history import, each GitHub issue or pull request and each local worktree holds its
  changes until it has been quiet for 15 minutes (an hour at most) and goes out as one event:
  superseded updates, check results, same-reviewer reviews and branch switches are dropped, new
  comments merge into one `commented`, and the rest ride in an additive `also` list under the
  most telling change's type. Opened, merged, closed, reopened, assignments and review requests
  go out at once. Replayed over the owner's 2026-10-22 ledger (`python -m ppma_code.replay`):
  831 `code.*` events become 282 reports, about 2,180 Core asks become about 740, nothing urgent
  dropped.
- 2026-10-22 — **Codex Core asks resume one session per task and send only what changed
  (#1199)**: with codex as the main engine, every ask was a new `--ephemeral` session and so a
  new prompt-cache key, and only Codex's own ~15k preamble was ever cached (jurisdiction and
  decide 3%, against 85–92% on an OpenAI-compatible URL). A Core ask now resumes its partition's
  session (working-directory slot, task, model, effort, sensitivity labels) and sends each
  section as unchanged, continued at its end, or whole. A surface rebase, half-again growth, 64
  asks, 10 idle minutes or a failed turn starts a fresh one. Usage is charged per turn and retired
  rollout files are deleted. Core codex asks run with `--disable plugins`: the owner's skills
  list changed run to run and broke every resume. Live: four resumed asks over a ~97k-token
  surface were each 100% cached. The mode is saved with the codex backend (`same` by default,
  `fresh` to opt out) and shown in the GUI only for codex. Spec: `hyperagent-runtime-settings.md`.
- 2026-10-22 — **The owner sees and stops intake filters in *Configure app* (#1149)**: Settings →
  *Link your apps* is now *Configure app*. Under the app tiles it lists what PPMA holds back, each
  filter under its app (and an app's details list its own): in plain words, its exceptions,
  reason, *Set by you* or *Learned by PPMA*, when, and how many events it held; stopped ones
  collapsed. *Stop filtering* calls `POST /_local/filters/{id}/lift` `{reread}` (0–50), which the
  Core commits as one decision with no model call; `explain` names the owner's action, and the
  held events chosen are read again like a Commander lift's. ADR-0042 Amendment 2 is accepted
  (owner).
- 2026-10-22 — **A correction of an already corrected statement applies to its replacement
  (#1144)**: Rule 18 follows the chain of replacements it made for user corrections, so a second
  Edit or a *Forget this* sent while the first correction's intake is still running (or naming
  the statement the view showed before) acts on the user's newest statement instead of being
  declined as "not a statement PPMA holds". Other `replaced_by` links are never followed.
- 2026-10-22 — **E2E closure evidence is reconciled without automatic closing (#988)**: trusted-main events validate bounded Stage-B artifacts and update one Issue summary; only current, complete acceptance can be recommended for maintainer closure, while labels, PR gates and Issue state remain untouched. Evidence problems are tracked per required route, a re-run's newest attempt wins, unparseable run titles and non-string receipt fields fail closed, `SKIPPED` receipts reach Stage A as skipped rather than invalid, one unreachable Issue no longer aborts a sweep, the page bound matches Stage A's own window, and a completed evidence run scopes itself to the Issue in its title.
- 2026-10-22 — **Evidence redaction and receipt binding are stricter (#988)**: the published log
  and soak report now redact compound credential keys (`auth_header`, `token_value`,
  `password_hash`, `secrets`, `tokens`), quoted values that contain spaces, and any URL scheme's
  userinfo, while whole words such as `tokenizer` stay readable; a receipt verifies against its
  issue and route, so one lane's PASS is never another's evidence; and the bootstrap fallback
  keeps working on an executor whose system Python is 3.10.
- 2026-10-22 — **A credential inside a quoted value is still redacted, and the log tail is read
  under a lock (#988)**: `env="API_KEY=…"`, `detail='password=…'` and a URL query secret inside a
  quoted value of an ordinary key are redacted now that the quoted and plain passes run one after
  the other; and when the output stream never closes after the process is killed, the evidence
  step snapshots the tail it has under the drain lock instead of racing the abandoned thread.
  A credential nested in an ordinary key's value (`env=OPENAI_API_KEY=…`,
  `url=…?token=…`, `detail='password="…"'`, and the JSON-escaped `"API_KEY=\"…\""`) is redacted
  too: a value that is not itself a credential is searched in turn, innermost first. A pair
  written with JSON escapes (`{"headers": "{\"Authorization\": \"Bearer …\"}"}`) is found as
  well, so a serialized payload logged as a field does not publish its credential. Any depth of
  escaping is read, including the doubled form a `repr()` of such a payload produces, and a
  closing quote is never taken from the end of a backslash run, so an escaped inner quote cannot
  end its enclosing value early.
- 2026-10-22 — **Existing app episodes get one `until`, once (#1148)**: by the owner's decision,
  a startup migration (`core/facade/episode_until.py`, marker `migrations/episode-until-v1`)
  gives each active app `episode` with no `until` and no holder one end, as a situation, at
  first seen + 7 days (never sooner than an hour after the start) and arms its timer. It is
  recorded as one decision whose basis names the migration. It is the only exemption from rule 10
  (`primitives.owner_backfill_until`); the rule is unchanged otherwise. On the owner's install
  that covers about 650 episodes (~147k tokens) that could never leave the surface.
- 2026-10-22 — **An exit check reads the entry's neighbourhood, not the whole surface (#1169,
  part of #677)**: `command.exit_check` carries the external entries closest to the expiring one
  (its links either way, its open or held work's other entries, the same app's entries, shared
  words) within `EXIT_SLICE_TOKENS` (6k), instead of the 150–226k-token surface; a surface that
  fits goes whole, and rule 13 labels only what is shown (`core/commander/exit_slice.py`).
- 2026-10-22 — **The exit check sends the expiring entry once and ignores common words (#1187)**:
  the shared stoplist behind the gate's and the exit check's word matching
  (`ingestor.gate_slice.content_words`) now covers the common grammar words — auxiliaries
  (`has`, `were`, `would`, …), pronouns, prepositions, negations, degree and time adverbs — and a
  contraction or possessive counts as its stem (`it's` → `it`, `john's` → `john`), so one shared
  common word no longer admits an unrelated entry to a slice. The exit check's `SURFACE_EXTERNAL`
  leaves the expiring entry to the `ENTRY` block that already shows it with its open work, so an
  oversize line cannot blow `EXIT_SLICE_TOKENS` by being sent twice; the entry's labels still
  count for rule 13.
- 2026-10-22 — **The exit-check slice ignores filler words and always keeps the expiring entry
  (#1177, part of #677)**: `exit_slice` shares the gate's stoplist (`gate_slice.content_words`, now
  also dropping "about" and "its"), so common words no longer pull unrelated entries and their
  labels into `command.exit_check`, and the closest entry stays in the slice even alone over
  `EXIT_SLICE_TOKENS`.
- 2026-10-22 — **No notice claims an effect before it ran, and a failed user-chosen command is told (#1091)**:
  in a decision that issues an effect command, the Core withholds a model-written `ui.notify` or
  `ui.deliver_brief` about the same work, so a notice can say something is done only after its
  `command.outcome` says `executed`. When a command the user chose (its decision woke on an
  answered ask, `WorkRecord.answers_to`) comes back `failed` or `rejected`, the Core sends one
  plain-words `ui.notify` that names the user's own answer and the app, says the app did not confirm it and how to go on, even when
  `RECENT_FAILURES` keeps the model from asking again; a later command nobody chose is not told.
- 2026-10-22 — **A flood from one app no longer delays another (#1093)**: the lanes queue
  round-robin between source apps, so a mail or calendar event waits behind at most one event of a
  noisy app (`code.*` PR/CI traffic) instead of all of them. Live, the mail waited 10+ minutes.
- 2026-10-22 — **A feed notification clicked with no window does nothing (#1180)**: after a failed
  start or during the quit grace period, `openFeedItem` in `desktop/main.js` returns once
  `showWindow()` leaves no window, as `openNotifyCheck` does, instead of throwing a TypeError in
  the main process.
- 2026-10-22 — **A user's filter whose exceptions together keep its whole match is refused
  (#1138)**: for an `app:*` match, the app's declared event types are checked; when every one is
  held by some exception the install is unmet with that reason, instead of a stored filter that
  holds nothing.
- 2026-10-22 — **The What PPMA holds back folds keep their open state, and a hung filter read no
  longer stops the polls (#1188, #1190, #1192)**: each app's fold in Configure app carries its
  own ▸/▾ chevron and a redraw reads the groups' open state from the DOM before rebuilding, and
  every `GET /_local/filters` read is bounded by `FILTER_READ_TIMEOUT_MS` (30 s), so `reload()`
  polls again once a hung read is abandoned. The filters GUI test's stub answers with the filter
  active until the owner's lift, so its final assertions can fail.
- 2026-10-22 — **A hung filter lift lets go, the stopped fold keeps its state, and a timeout reads
  in PPMA's words (#1214)**: *Stop filtering* now carries its own 30 s bound
  (`FILTER_LIFT_TIMEOUT_MS`, threaded through the client like the read's #1190 shape), so a lift
  that never answers clears `busy` instead of freezing the section — polls resume and buttons work
  again — and its message says the stop may or may not have landed before the filters are read
  again. The stopped-filters fold reads its open state from the DOM at the top of `draw()` like the
  app groups, so a redraw between the owner's click and the queued toggle event no longer folds it
  back (#1188's race); and a timed-out read or lift is described as "PPMA did not answer in time"
  instead of the browser's raw `DOMException` text.
- 2026-10-22 — **Configure app's filter poll keeps one read in flight (#1167)**: *What PPMA
  holds back* skips its 3 s poll while its last `GET /_local/filters` is still pending, so a slow
  route no longer stacks reads. A lift's own read still starts at once and is the one shown; once
  it answers, polls resume even if an older read never does.
- 2026-10-22 — **A timed-out filter lift lets go of the section at once (#1225)**: `lift()` in
  `filters.js` now redraws right after its bound clears `busy`, before the forced re-read, so a
  hanging re-read no longer keeps the buttons disabled with "Stopping…" or hides the timeout
  message for up to the read bound.
- 2026-10-22 — **Each app's filters fold under the app tiles (#1176)**: in Configure app, What PPMA
  holds back lists each app's filters in its own fold, closed until the owner opens it (an opened
  app stays open across redraws), with the app's name and filter count on the fold; the section
  sits 28px below the last row of tiles.
- 2026-10-22 — **An answer posted in the conversation wakes the gate at once (#943)**: every open
  OpenCode finding, thread or not, can now be answered with a PR conversation comment starting
  `F2: <fix or reason>`, and that comment's `issue_comment` event re-evaluates `merge-gate`
  directly (ADR-0021 Amendment 9); an inline reply or a resolved thread is still accepted but
  waits for the 15-minute sweep. The gate's pending status now names that route inside its
  140-character limit, so the instruction an author reads first no longer sends them to the slow
  path (observed on #921).
- 2026-10-22 — **The gate retries every GraphQL read and lists open PRs once per run (#1218)**:
  `scripts/ci_gate.py`'s `_graphql_is_read` treats a document as a read after stripping leading
  whitespace and `#` comment lines, so an anonymous `{ viewer { login } }` POST is retried on a
  transient 5xx like any `query`; `open_pulls_with_head` caches its `/pulls?state=open` fallback
  listing on the GitHub instance, so one run reuses it however many commits lose the cheap
  `/commits/{sha}/pulls` route; the check after a success write still lists afresh
  (`fresh=True`), since a PR may have opened meanwhile.
- 2026-10-22 — **A transient 5xx no longer turns a PR's checks red (#1208)**: `GitHub.call`
  (`scripts/ci_gate.py`) retries an idempotent read GitHub answers with HTTP 500/502/503/504 —
  every `GET`, and a GraphQL `query`, never a `mutation` — four tries in all with a 1, 2 then
  4 s backoff, and `open_pulls_with_head` lists the open PRs when `/commits/{sha}/pulls` keeps
  failing. Writes (statuses, labels, comments, merges) and 4xx answers still raise at once,
  and a backoff that would pass the sweep's deadline raises `BudgetSpent` instead of sleeping
  past it.
- 2026-10-22 — **A skipped duplicate check run no longer hides a passing one in the gate (#1219)**:
  `latest_runs` in `scripts/ci_gate.py` never lets a completed skipped run supersede a non-skipped
  run of the same name, whatever their check-run ids, so two `pull_request` workflow runs fired a
  second apart (draft→ready) cannot revoke a gate the earlier run earned; among non-skipped runs the
  newest still wins, and a check that only ever skipped still reports skipped.
- 2026-10-22 — **A PPMA block can be rescheduled, and only a PPMA block (#1001)**: the Google
  Calendar connector gains `gcal.move_block` (`UPDATE`, reversible), the first half of the
  education domain's study-block output (#182, M5). The handler reads the event first and refuses
  with `Refused` — an explainable no-write outcome — unless this install's `ppma_instance` tag
  says PPMA created it, so a personal meeting is never trampled. A conditional `PATCH`
  (`If-Match` with the etag just read) names only the new instants, keeping the block's title and
  the tags that link its echoes, and a block the user changed meanwhile is an explainable no-write
  conflict (412 → `Refused`) rather than an overwrite; a lost response or a crash after the write
  is reconciled by reading the block back, checking ownership again and comparing its instants, so
  a retried command moves it once. Each PPMA-written revision keeps its own receipt, so an
  incremental sync that replays an older one is still the block's own echo rather than a user
  edit, and the move holds the sync lock across its read, write and receipt so no sync can see
  the new revision before it is recorded. A block with no etag has no conditional write and is
  refused rather than patched unconditionally, and a block deleted before the write can be
  verified — or before it was even read — is an explained no-write refusal instead of the
  provider's bare 404. Recovery
  serializes the same way, and neither a read-back after a lost response nor crash recovery
  records a revision as the move's write when the block also changed beyond its instants since
  the write was prepared (the record the move read is kept as its baseline) or since sensing
  last saw it (title, status, recurrence) — a time zone changed without changing the instant
  counts too — so such an edit still becomes `gcal.event_changed`. The baseline outlives its
  handler until the SDK has committed that move's outcome, which is what makes it unnecessary,
  so a crash in that window cannot fall back to the weaker sensed fact; a sweep at startup and at
  the start of each move drops the decided ones, so a long-lived process does not accumulate
  them. A 410 from a recovery read — the move's or the add's — is the same explained failed
  outcome as a 404.
  A later user edit still becomes `gcal.event_changed`.
  The offline `FakeCalendar` accepts `PATCH` (honouring `If-Match`) over both its transport and
  loopback modes and can drop its response or crash after applying it. Tests cover the move, the
  refusal, a concurrent user edit, a sync racing a move, a replayed pre-move revision, lost
  responses, crash recovery, the unchanged earlier behaviour, and the declared effect.
- 2026-10-22 — **HyperAgent JSON shape checks compose referenced and sibling constraints and compare nested boolean/numeric constants and enums correctly (part of #155)**: Offline regressions cover conflicting `$ref` siblings, chains and `const` equality; no provider calls or north-contract change.
- 2026-10-22 — **The import lock-order test is synchronized, not timed (#1191)**:
  `test_a_finish_that_gets_the_lock_first_still_closes_the_session` no longer delays
  `import.started` with an `asyncio.sleep` to let `import.finished` take the ingest lock first;
  the start now waits on an `asyncio.Event` that the finish sets once it holds the lock (set from
  a wrapped `Imports.finished`, which `EpistemicCore._event` calls under the lock), so a loaded
  CI runner can no longer let the start slip in first and lose the `LATE_OPEN` rationale.
- 2026-10-22 — **The user corrects what PPMA knows (#1032)**: each editable statement in *What
  PPMA knows* offers Edit, That's wrong and Forget this. `POST /_local/corrections` has the
  `inbox` app post a `user.correction` with `statement_id` and the new optional `action`
  (`replace | wrong | forget`, contracts Unreleased); the Core applies it itself after the
  model's verbs, and when the model fails (spec §14 rule 18, `core/ingestor/corrections.py`):
  the statement is retired and replaced by the user's own (`origin: user`, which rule 5 keeps
  from every later app event), or by nothing. `about_me` statements are `editable` unless they
  are held work. ADR-0025 Amendment 2 records it, accepted by the owner.
  An app's own record stays (rule 10): the user's statement stands beside it, linked
  `contradicts`, and Forget this is not offered on it.
- 2026-10-22 — **The live meal test accepts a second extract pass (#1110)**: the Ingestor asks
  `ingest.extract` again when the model names other categories; the test now expects gate, one or
  two extracts, then jurisdiction, so a valid answer no longer fails the night.
- 2026-10-22 — **A long filter name wraps inside Configure app (#1172)**: a stopped or active
  intake filter whose match is one long unbroken token (a sender domain, a query) wraps inside the
  panel instead of running past it (`.filter-text` in `styles.css`).
- 2026-10-22 — **Missions first implementation contract proposed (#1030)**: ADR-0044 now proposes
  identity, pause/resume, reliable delivery, ownership and configurable limits; a two-developer
  module plan records file ownership and independent offline acceptance. No runtime behavior changed.
- 2026-10-22 — **Missions boundary protocol drafted (#1030)**: a Proposed v0 message spec defines
  three async ports, typed payloads, receipts, ordering and fake-peer acceptance cases; ADR-0044
  and the parallel plan link to it. No executable interfaces or runtime behavior changed.
- 2026-10-22 — **Missions route boundary and message shapes clarified (#1030)**: Deferred route
  approval starts at the approval commit; task-scoped revoke and queued-input messages have
  explicit envelopes, and rejected route results omit uncommitted fields.
- 2026-10-22 — **The newest `writable` report wins (#1123)**: once EventKit reports a calendar
  item `writable: true` again, the Commander reads it as changeable at its next wake, even while
  the background lane has not taken the report in yet, so it moves the original
  (`eventkit.move_block`) instead of adding a copy. The Core keeps the newest changeability
  report per app item in `SYSTEM_SPACE` (`changeability/<space>/<app>/<item id>`, the id
  case-folded) the moment the event is recorded; the Commander's view and intake both apply it,
  so an older report reached later never wins, in either direction.
- 2026-10-22 — **The nightly files its own findings, and they never gate (#594)**: after the
  report, an opt-in step (`FINDINGS_NIGHTLY=true`, off by default) makes one model call over the
  night's published soak report, `soak.log` and `live.log` (with the live tests' `explain` texts)
  and files what looks wrong although every check passed. Each finding is a `source/nightly` issue
  with a severity, its evidence and a fingerprint: at most 5 new issues a night, and a fingerprint
  seen again comments on its open issue instead. `critical`/`high` need a concrete symptom or are
  lowered to `medium`; a finding a test could catch says which assertion to add. A finding never
  changes whether the night is green or the commit a release candidate: only a job failure does
  (ADR-0021 Amendment 4), and the whole step fails soft as a warning. That warning is public, so
  a model answer or gateway error inside it is flattened to one line and rendered as literal
  prose (no link, image, HTML or ping), and a failure to extract JSON never echoes the answer.
  The findings script is fetched into its own step whose failure removes the file, and the
  findings step only runs a script that is present and non-empty: a truncated body never reaches
  `python3`.
- 2026-10-22 — **Work in progress takes no runner and no review tokens (#1217)**: OpenCode Review
  no longer runs on `push`, so a branch with no PR is not reviewed and a push to a draft takes no
  `opencode-review` runner job; the first review comes with `ready_for_review`, the
  `opencode-review` label or a dispatch. PR status skips a draft's events except
  `converted_to_draft` (which drops `pr/ready`) and skips skipped upstream runs. CI, PR hygiene
  and the Gate already skipped drafts.
- 2026-10-22 — **Opted-in Obsidian vaults report read-only knowledge changes (#1000)**:
  a standalone App SDK connector watches explicitly selected local Markdown roots, honors
  privacy markers and ignore rules, never writes notes, and reports stable create/edit/rename/
  delete events with source-backed link/tag provenance. Its SQLite cursor and outbox commit
  atomically; optional excerpts are redacted and every event is labelled `personal`. Windows
  real-Obsidian acceptance still requires a SHA-bound throwaway-vault run.
- 2026-10-22 — **The home orbit's moving dots follow real traffic (#1137)**: a dot now travels
  out to an app only when PPMA has issued it a command, and one travels back only when an event
  from it has been recorded, so a link with nothing happening shows none instead of the old
  always-on, one-way shimmer. The `Liveness` observer projects each app's newest traffic stamps
  (`last_event_at`, `last_command_at`) from the ledger — a command counts as outbound traffic,
  an event from a non-PPMA source as inbound, and PPMA's own records (stream status, trigger
  failures) count as neither — and the local apps seam overlays them onto the card beside
  `last_seen_at`. The orbit fires one dot per newly seen stamp per direction (first sight is
  history, not traffic; reduced motion keeps the line still), its poll dropped from 10s to 2.5s
  so a dot lands soon after the traffic it stands for, and the poll's dedupe key carries the
  stamps so a traffic-only change still redraws. The bridge's own cards keep reporting metadata
  only, and a preview or sample home shows no fake traffic. A degraded ledger read serves the
  bridge's stamp-less card, which the orbit treats as "unknown", not "no traffic": it fires
  nothing and the last known stamps stand, so a hiccup or its recovery never animates a quiet
  link, and only the newest poll's answer may draw — a refresh is in flight on the timer and
  on ``ppma:apps-changed`` at once, and an older answer landing late (success or failure, a
  sequence token makes each a no-op) would regress the stamps into duplicate dots or flip a
  still-loading home to its empty state (PR review F1, F2, F4). The card carries
  ``traffic_known`` so the orbit can tell the two apart: an overlaid card's stamps are the
  ledger's truth even when null, which seeds a quiet app's baseline — its first message is a
  delta and fires a dot, where before it was swallowed as first sight (PR review F3). Only a
  card the ledger vouches for may fire a dot at all, and only a command PPMA itself issued
  counts as outbound traffic — another source's command record is not PPMA sending (PR review
  F5, F6). A refresh already in flight is not started again: a /_local/apps slower than the
  poll interval would otherwise always answer stale and the orbit would never draw — the
  request asked for while one runs is remembered and replayed when that one finishes, so a
  ``ppma:apps-changed`` during a poll redraws at once instead of waiting for the next tick
  (PR review F7, F8), and each poll is bounded by a ten-second abort timeout threaded
  through the client's list read, so one request that never settles cannot stop the page
  polling (PR review F9). A timed-out poll is cancellation, not "PPMA is not reachable": the
  client rethrows a TimeoutError like an AbortError, so a slow read keeps the orbit's last
  cards instead of flipping the page to its preview sample apps, and the bound exists even in
  a browser without ``AbortSignal.timeout`` (a plain controller aborted on a timer stands in)
  (PR review F10). A timer tick that lands while a poll runs is dropped rather than replayed —
  the running poll's answer is drawn and the next tick reads again — so a slow ``/_local/apps``
  keeps the poll's 2.5 s cadence instead of running back-to-back; only a
  ``ppma:apps-changed`` is remembered and replayed (PR review F11).
- 2026-10-22 — **The replay night's coalescing races hold still (#1083)**: the record/replay
  night compared every decision ID strictly, including the NOOPs that only record how a surface
  change joined a running wake (`SCHEDULING_NOOPS`); whether one is written at all, and which ID
  it takes, follows the lanes' interleaving, so under load the two takes recorded the same text at
  adjacent IDs and the night went red with no behaviour change. Those rows are now left out of the
  ledger bag, the `decisions/` state and the strict ID set. A scheduling NOOP's *slot* still moves
  every later ID, so the remaining decisions are paired by content (surface version aside, and
  including `decisions/` records the tap's snapshot missed) and renamed consistently rather than
  compared by ID; a burst is named by the events it took in for the same reason.
  The other race was the dispatch worker's report: it closes the dispatch's work record, which a
  running wake may have read as open, so the facade re-asked with the report folded in — but only
  when the report landed inside the wake's ask, which the record take's cassette writes and the
  replay's faster hits settled differently. The night now pins the answer to the time between
  wakes (its dispatch closed, no wake record due), folded under the command lock so no wake can
  start in between; a record a joined change left due is folded there instead of waiting for a
  surface change this night never makes. The facade, the scheduler and the cassette's strict
  matching are unchanged.
- 2026-10-22 — **The code replay report shows every type it counted (#1247)**: its table has a row
  for every type any column counted — one only a settled report's omissions named, and an older
  report's unrecorded ones as `type not recorded` — and a new line names every type left out of
  `also` with its count, so the per-type rows add up to the **all** row.
- 2026-10-22 — **The request-before-burst test waits instead of sleeping (#1164)**:
  `test_a_request_goes_before_queued_background_intake` now waits for the second event's
  preparation, the request's ask and the burst jurisdiction itself before asserting, so a loaded
  runner no longer fails it (under CPU load the old test failed 5 of 90 runs, the new one none).
  The ordering it checks (#688, #859) is unchanged.
- 2026-10-22 — **A Read again behind live work keeps going (#1131)**: the re-read drain hands
  claims back when the background lane handles nothing for `REREAD_WAVE_TIMEOUT`, or when a wave
  finishes nothing for `REREAD_MAX_WINDOWS` windows in a row while a worker holds one of its
  re-reads; a wave none of whose re-reads a worker has taken waits its turn behind live app
  events. `Lane.handled` counts items handled without error and `Lane.queued` says whether an
  item still waits for a worker.
- 2026-10-22 — **A refused ask is retried once with less context (#447)**: a `NotClearedError`
  no longer ends the gate, intake, jurisdiction (single, burst and batch) or Commander decide ask
  when the uncleared material is surface entries. The Core asks again over a rendering of the
  permitted entries alone (built from per-entry provenance and their links, never a text edit or
  a lower stamp), recomputes the retry's labels from exactly what it carries and puts them
  through `ClearedAgent` again, retries at most once, and records the withheld entry ids and
  labels in the decision's basis as "decided with less context". Anything the Core cannot prove
  safe — an uncleared event, an attachment, history, a sensitive wake ref or open-work answer,
  an unstamped ask, a wake's model-written receipts, the Commander's stable layout — keeps the
  zero-egress refusal. An Ingestor stage wired with a stable layout re-renders the permitted
  entries plainly (never through the layout), so the retry neither inherits nor extends its base.
  Model text is stamped with
  what wrote it: a gate reason carries the `FILTERS` rows its ask read, and a resumed checkpoint
  records its gate's labels (an older checkpoint without them counts as every sensitive label).
  ADR-0033 Amendment 3 (proposed) records the activation; the negative matrix is
  `tests/core/ingestor/test_reduction.py`, `tests/core/commander/test_reduction.py` and
  `tests/core/test_asking.py`.
- 2026-10-22 — **Review slots follow the gateway key's time of day (#1132)**: the key behind
  every OpenCode review on hp-laptop allows 10 parallel requests before 17:00 and 20 from 17:00
  (box local time, UTC+8). `REVIEW_SLOTS_SCHEDULE` (e.g. `00:00=4,17:00=10`) in an install's
  `settings.env` sets its slot count per window, read at every slot acquisition and capped by the
  key's window instead of a fixed 10; `slots/` ships 20 files and each acquisition logs
  `got review slot n of count`. A held slot is kept when the count drops at 00:00, so in-flight
  runs may briefly exceed the morning limit and rely on the 429 retry. PPMA's install runs
  `00:00=4,17:00=10`, novel_to_rpg's and tweakie's `00:00=2,17:00=4` (8 before 17:00, 18 after).
- 2026-10-22 — **Rule 19 indexes challengers once per run (#1170)**: `yield_to_app`
  (`core/ingestor/prevailing.py`) builds one index per app event, of who replaced into whom and
  who contradicts whom, and looks each record stated anew up in it, instead of scanning every
  entry for each record. Which user entries give way is unchanged.
- 2026-10-22 — **PPMA never sends in the user's name without asking, and health copy suggests a
  doctor (#1033)**: the contract adds `effect: send` (a message to other people, such as mail or
  chat). `should_auto_execute` always asks for it, whatever the confidence, a learned threshold or a
  pinned entry (ADR-0006 Amendment 1, accepted by the owner). `external` stays threshold-routed. The
  Commander's decide framing, and the converse and request-box framings, tell the model that text
  about the user's health describes what was seen, suggests a doctor, and never diagnoses or names a
  condition. `tests/api/test_system_health_copy.py` checks the framing reaches the model; a
  `tests/live` test checks a real model's copy.
- 2026-10-22 — **A re-folded settled code report keeps its omissions and their types (#1234)**:
  folding a settled report again no longer nests its `also` bookkeeping inside a parent's `also`
  item or drops its recorded count, and the new optional `also_omitted_types` payload field says
  which types were left out, so the replay's "left out of `also`" column counts and names them.
- 2026-10-22 — **Settings sheets dock beside the home on a wide window (#885)**: From 820px wide,
  opening *Configure app* (or any settings sheet) puts the sheet in a left column
  (`clamp(380px, 42vw, 540px)`) and moves the home into the rest of the window, so the feed and
  "PPMA is listening." stay visible and usable beside it: no dimmed backdrop, and the sheet is not
  modal. Up to 1440px the right pane stacks the feed over the linked-app orbit. Closing restores
  the full-width home. Below 820px the sheet still slides over a dimmed home.
- 2026-10-22 — **No home window appears while PPMA quits (#1174)**: `showWindow()` in
  `desktop/main.js` returns early while quitting, not only after a failed start, so a tray click,
  a second launch, a clicked notification or a Dock activation during the quit's grace period no
  longer shows or focuses the home window.
- 2026-10-22 — **A SQLite open waits no longer than busy_timeout and rolls back a failed COMMIT
  (#1216)**: the WAL-switch retry sleeps in `_sqlite_common` now stop once their cumulative total
  would exceed the connection's configured `busy_timeout` (0 means no retry sleep; the default
  5s keeps the full ~1.6s schedule), and a schema COMMIT that fails is inside the rollback path,
  so the constructor raises with its transaction rolled back instead of leaving the connection
  mid-transaction. One deadline covers the whole open: the schema's `BEGIN IMMEDIATE` waits only
  what the retries left, so constructing a store blocks about `busy_timeout` in total.
- 2026-10-22 — **A SQLite store opening while another process writes waits instead of failing
  (#1133)**: the open path installs its busy timeout at `connect`, applies the schema inside one
  `BEGIN IMMEDIATE` (the write lock is taken through the busy handler before any schema read, not
  upgraded per autocommit statement), and retries a BUSY `journal_mode = WAL` — the switch ignores
  `busy_timeout` — with a bounded backoff instead of dropping it, so a contended first open no
  longer stays in rollback mode, where concurrent opens starved the schema statements past the
  timeout and raised `database is locked`.
- 2026-10-22 — **The startup animation has no Skip; PPMA loads behind it (#1146)**: the desktop
  shell builds the home window hidden while the startup screen plays and shows it once the page
  reports its first paint settled (`ppmaShell.pageReady`, the feed and app list both answered), or
  8 s after it loaded; `startuppreload.js` and its skip IPC are gone.
- 2026-10-22 — **The startup reveal waits out stray failures and quits (#1161)**: only a main-frame
  load failure that is not a cancellation (-3) reveals the home window early, and a reveal while
  quitting or after a failed start clears itself without showing or focusing anything.
- 2026-10-22 — **Tier-1 CI runs on the model-free CN host (#1163)**: `check` and `hygiene` (and
  the nightly's `check` call) use the CN host; the soak, live, review, gate and manual perf jobs
  keep their pools, so PR code never reaches the host that holds the model gateway (ADR-0021
  Amendment 11).
- 2026-10-22 — **Tier-1 pools split per stage (#1163)**: `check` targets
  `[self-hosted, ppma-ci-cn-check]` and `hygiene` `[self-hosted, ppma-ci-cn-hygiene]`, six runner
  instances each on the CN host, so the two stages no longer queue behind each other (ADR-0021
  Amendment 12).
- 2026-10-22 — **A failed trim no longer raises the trim trigger (#1148, part of #677)**: Only a
  trimming pass whose every ask answered records the size it left in `surface/size` and so moves
  the next trigger. A pass with a failed ask keeps the last complete pass's result and records
  `retry_at`, and no trim runs until an hour later (`TRIM_RETRY`). Before this, each timed-out
  pass raised the trigger, from 64k to 337k on the owner's install in one day; a record from
  before this has no `complete` mark, so the trigger falls back to the base once. Trim slices are
  16k (`TRIM_SLICE_TOKENS`, was 32k) and a trim ask has up to 240 s, because live Codex slice
  answers ran 13–22k output tokens and the ones still writing at 120 s timed out; the whole pass
  is bounded at 240 s (`TRIM_PASS_SECONDS`), since it holds the space's ingest lock. The trim framing now
  names rule 10, so the model stops proposing retirements of app records that get dropped.
  Jurisdiction is stricter about leaving `until` out: every situation gets one, and no episode
  moves to `profile` only to stay. `until` is still the only way an entry leaves (owner): there
  is no age-out.
- 2026-10-22 — **Read-only calendar items are planned around (#1092)**: an `eventkit` event
  outside PPMA's own calendar now reaches its entry with the plain fact that PPMA can read but not
  change it and `changeable: false` in its data; the Commander is told never to issue
  `move_block`/`remove_block` for such an item or offer it as a `ui.ask` option, and a
  deterministic guard drops either with the reason, leaving `eventkit.add_block` and the user's
  own edit as the way forward.
- 2026-10-22 — **A user's filter refuses an exception that covers its whole match (#1130)**: an
  install such as `code:code.pr_updated` except `code:*` is unmet with the reason, so the Core no
  longer tells the user events are off while the filter holds nothing; narrower exceptions such as
  `code:*|label=nightly-failure` still install (ADR-0042 Amendment 1, point 1).
- 2026-10-22 — **A user's request to stop hearing about app events sets a real filter (#1116)**:
  on a request or answer, the Commander installs an intake filter with `requested: true`
  (ADR-0042 Amendment 1): no root, `app:*` allowed, exceptions such as
  `code:*|label=nightly-failure`. It is pinned (only the user's word lifts it), has no probe,
  shows as `set_by: user` in `FILTERS` and `GET /_local/filters`, and the Core tells the user
  what it will no longer and will still tell them. `code` events now carry `labels`.
- 2026-10-22 — **Windows connector installs tolerate a missing scheduled task (#1074)**: The connector installer checks for the Task Scheduler executable and treats an absent per-user task as a normal first-install case, suppressing localized stderr through `cmd` while relying on the process exit code.
- 2026-10-22 — **A fallback run names its engine (#1054)**: with nothing checked in, the roster's
  fallback now records the engine it ran as (`FallbackEngine`: `fallback`, or the main agent's
  engine and model), so the Worker writes it back and a switch between the fallback and a roster
  engine resets with reason `model`. The trust generation now travels beside the engine identity
  (`preferred_trust_generation`, ADR-0041 Amendment 2) instead of inside it, so an engine switch
  is never misreported as a `trust` reset; `reset_reason` compares engine and model first. A
  Worker stored with the older ` trust=<n>` suffix keeps its engine through the Core's write-back,
  and the configured main engine's fallback identity is read before each run, so its runtime model
  or trust changes are recorded and a change made mid-mission cannot rename the engine that
  answered. A queued dispatch record from before the change still gates the roster's keep on the
  generation inside its stored engine string. An engine manager with no `main` view reads like an
  unconfigured slot: the fallback run goes on with the bare identity instead of failing the
  mission on an identity lookup.
- 2026-10-22 — **The 1-vs-2-worker trial ran on the runner (#814)**: six green runs on
  `[self-hosted, ppma-ci]` (`main` @ `7fa0044a`) measured a median 259.7 s → 153.2 s wall
  (−41.0%) for 196.1 s → 202.6 s CPU (+3.3%) and 600.4 MB → 742.6 MB peak tree RSS (+23.7%),
  with the same test-case fingerprint in every run. The numbers are in
  `docs/plans/2026-10-22-xdist-ab-814.md` and on #814. No default worker count changed: the
  RSS condition and the adoption change stay separate decisions.
- 2026-10-22 — **The xdist 1-vs-2-worker question is measurable (#814)**: `scripts/ci_xdist_ab.py`
  runs the whole suite in AB/BA/AB rounds and reports true wall time, child CPU seconds and
  sampled peak resident memory of the process tree (PSS where available, else `VmRSS`), plus a
  JUnit fingerprint of case identities and skip placement that invalidates a faster run covering
  different work. Each run is isolated (HOME, temp, caches, credential-shaped variables removed),
  a timed-out run and an interrupted harness (Ctrl-C or SIGTERM) kill the whole process group,
  and `summary.json` is replaced atomically after every run, and written once more from the
  runs that finished if the harness is interrupted, so a cancelled job keeps its evidence. A manual `Perf xdist A/B` workflow runs it on the
  self-hosted runner; it is not a required check, not part of `make check`, and no default worker
  count changed. `pytest-xdist==3.8.0` is installed by `uv run --with` for that run only, so no
  lockfile or default environment changes either. Adoption still needs the documented green
  trial.
- 2026-10-22 — **The suite runs on the two tested xdist workers on Linux (#814)**: `make test`
  passes `-n 2` on the self-hosted Linux runner and only there — the count that trial measured
  (wall 259.7 s → 153.2 s, CPU +3.3%, peak tree RSS 600.4 → 742.6 MB across six green runs with
  the same test-case fingerprint) — and `pytest-xdist==3.8.0` is pinned in the dev group. `-n
  auto` stays out. Other platforms stay single-process: Windows because the hang watchdog's
  `os._exit(124)` leaves an xdist master waiting there, macOS and the rest because no trial
  measured them. The Linux runner still fails a hung test closed, and the decision and both
  limits are recorded in `docs/plans/2026-10-22-xdist-ab-814.md`.
- 2026-10-22 — **Missions can talk to the Core (#1030)**: the version-0.1 message protocol and
  the Core/Host half behind it — mission tasks, scopes, routes decided by a deterministic
  subset proof, attempts, controls, input progress, decision requests and a durable outbox as
  Core records; one commit that writes a change and its receipt together; a model-free restart
  survey with one ordered resume commit; and the Host transport that bridges submissions, fans
  recorded envelopes out before the intake filter, and sends the outbox with a per-operation
  egress recheck, a 30 s retry ladder and a durable 120/hour budget. A control result only
  effects what it can prove, so a pause becomes `paused` only on a verified stop of an attempt
  that result names, and every record a message addresses must belong to the sending task, so no
  peer can write or resolve another task's attempt, input, control or route. A reused message id
  with different content is answered `idempotency_conflict` while the first receipt stands, a
  restart's resume commits the new execution pair it binds before anything is delivered, and the
  Host sends a message on the lane its work needs — `missions` for what commits with no engine,
  `background` for what may wait on one, so a parked report never holds a stop confirmation. The
  route-scan worker that copies ledger events to Missions is still to come.
- 2026-10-22 — **Missions reconciles the fenced epoch on revoke (#1152)**: Local task controls
  distinguish the old fenced epoch from the current committed snapshot epoch. Verified revoke
  intent references remain actionable after epoch/revision advances, stop only old-epoch attempts,
  and report their original epochs. Recovery preserves attempt ownership; missing targets remain
  unknown and block replacement. ADR-0044 and the protocol document the matching Core/Host
  commit/ACK obligations; their production wiring is still pending.
- 2026-10-23 — **About PPMA reports more accurately (#1324)**: the copied bug report is in English whatever the page's language. Install shows the release tag or branch with the channel (`stable (ppma-v0.2.0) @ 4f2c9e1`), and a record naming nothing reads as no record. Windows 11 reads as 11. An engine slot reads *Not configured* only when PPMA listed it with no kind, and *unknown* otherwise. `GET /_local/about` runs off the event loop, so its first git call from a checkout blocks no other request.
- 2026-10-23 — **ADR-0032 Amendment 3 accepted (owner, #1278)**: rule 12 drops `unplaced`
  items that name nothing, marks nothing for an event type declared `responds_to_ppma: false`,
  and tells the user in plain words ("A reply PPMA can't connect").
- 2026-10-23 — **ADR-0046 accepted: an entry keeps each app's handle (#1319)**: when several apps report one item (Google Calendar and EventKit, GitHub and Reminders), the entry carries one Core-set handle per app (its item id, container and changeability), so the Commander sees every tool that can act on it. The owner accepted it as proposed in #1323; the implementation follows in its own PR.
- 2026-10-23 — **A newer correction of an app's record replaces the earlier one beside it
  (#1205)**: Rule 18 never retires an app's record, so a second Edit or a *Forget this* naming
  it used to add another user entry beside the first. The user's earlier entries against the
  record now give way to the newest (retired "corrected by the user", `replaced_by` it), so one
  user entry stands beside the record and the edit the user asked to forget is gone.
- 2026-10-23 — **An app's record survives a model's bad verb (#1318)**: spec §14 rule 20: when every application binding an app event's record is dropped (e.g. a `reinforce` of an entry id that does not exist), the Core observes the record as its own entry with the app's origin and `data`, and says so on the rationale. In the live run of 2026-10-23 a burst dropped EventKit's report of a writable calendar event this way, and PPMA told the user to move the event themselves. Held work still keeps one entry; a record the model bound to nothing stays out.
- 2026-10-23 — **Every `main` commit has a growing build version (#1262)**: a rolling build is a
  dev build of the next release, `X.(Y+1).0.devN` (`0.2.0.dev137` after `ppma-v0.1.0`,
  `0.1.0.devN` before it), `N` the commits since the newest ancestor stable tag `ppma-vX.Y.0`
  (`git rev-list --count`, the compare API's `ahead_by`), computed by `ppma.common.version` and
  never written in a PR; `pyproject.toml` keeps the floor only the release PR sets.
  `scripts/install.sh` records it in `desktop.json` and `install.json` (the tray shows it), and
  `ppma --version`, `/_local/status` (`version`), provenance and the backup and export manifests
  report it (`+dirty` for a checkout with local edits, `<floor>+unknown` without history);
  restore orders dev builds by PEP 440. Release notes name the dev builds they cover. ADR-0021
  Amendment 13 (Proposed) retires Amendment 4's backport patch for 0.x. Windows' installer still
  records the floor. Its format was superseded the same day by #1303 (Amendment 14).
- 2026-10-23 — **Codex runs prompts over its 1,048,576-character limit (#1261)**: Codex refused
  every full-surface decide prompt (`input_too_large`), so decide always failed on Codex and the
  failures marked the engine down. In same-session mode, a fresh prompt over the limit is now sent
  as turns of at most 1,000,000 characters cut at line ends, the last one carrying the question;
  later asks resume with only what changed. Outside a session, an over-limit prompt fails before
  any run as a request error naming the limit, never as an engine outage. Live: a 1.26M-character
  prompt went as 2 parts, and the next ask was 99.9% cached.
- 2026-10-23 — **Codex never compacts a PPMA session (#1238)**: Codex summarised every
  ~390k-token jurisdiction or decide session at its default 272k window before the next turn.
  That turn missed the cache (3–10% live), and later `unchanged` sections meant a summary. Sessions
  now run with the model's largest window from Codex's `models_cache.json` (872k for
  `gpt-6-luna`) and no compaction below it. A resumed turn whose input still shrank retires the
  session and is answered again fresh. Live: a 324k-token session's next turn was 99.96% cached
  with no compaction, against a compaction at the default window.
- 2026-10-23 — **PPMA has a read-only board of its own (#1299)**: `dashboard/` vendors the
  `agent-CI-Infra/dashboard` single-repo template (collector, static site, unit tests) and maps
  PPMA's `CI`, `Gate`, `Gate queue`, `Nightly`, `Release PPMA` and `Release contracts` workflows to
  its lanes. Because the repository is private, collection requires `GSB_ALLOW_PRIVATE=1` and never
  publishes: `make dashboard` serves it on loopback, and the new read-only `Dashboard` workflow
  uploads `dashboard/dist` as a run artifact. `make dashboard-test` joins `make check`; the
  vendored tree keeps its own style and is excluded from ruff and mypy. The gate card stays empty
  until PPMA emits `ci-gates-reports`. See `docs/dashboard.md`.
- 2026-10-23 — **The E2E closure coordinator runs on the trusted self-hosted pool (#988)**: the coordinator's first real run failed without starting because hosted runners are billing-blocked, so the job now uses `[self-hosted, ppma-gate]` like the gate and PR status workflows, keeping the same trusted-main-only guarantee, skipping routine bot labelling, and running single-flight at the job level so a skipped bot event never joins the queue and no two runs race on one Issue's summary; every run reconciles the same full scope from a fresh per-run script directory because GitHub keeps only one pending run per group and a dropped narrowed run would lose its Issue, while an unchanged summary is not rewritten, and each run is capped at ten minutes so labelling cannot crowd out the gate.
- 2026-10-23 — **E2E evidence redaction closes its remaining escapes (#988)**: a quoted value
  that ends in an escaped backslash is redacted instead of published; run-together and
  environment spellings (`PASSWD`, `PASSPHRASE`, `PGPASSWORD`, `MYSQL_PWD`, `DB_PASS`,
  `AWS_ACCESS_KEY_ID`, `accessKeyId`) count as credentials; an `Authorization` header printed as
  a tuple/list or a bare `Bearer` token is redacted, while `monkey`, `keyboard` and `tokenizer`
  stay readable; a non-sensitive quoted pair earlier on a line no longer hides a later credential,
  the recursion depth no longer decides whether one is published, an unquoted value is redacted to
  the end of its line and a private-key block is redacted whole; the source digest ignores
  `__pycache__`, `.pyc` and other local caches, so one commit digests the same in a fresh tarball
  and a warmed checkout; and a malformed model-gateway reply becomes `BLOCKED` instead of crashing
  the coordinator.
- 2026-10-23 — **An entry keeps each app's handle (ADR-0046, #1319)**: when several apps report one item, its entry carries one Core-set handle per app (`Entry.handles`: item id, calendar or list, `changeable`). A handle joins the entry the app's report landed on (`core/ingestor/handles.py`), stays on one entry, and goes on a removal report; an app restating its item reinforces the entry holding its handle, and rule 20 lands a dropped record there or on an entry of the same identity. The Commander sees every handle; the read-only guard (#1092) reads the target app's, so a move through a writable app goes out and one through a read-only app is withheld, naming the app to use. The read-only sentence leaves the claim while another app may change the item. Old entries read as one handle derived from their data, never rewritten.
- 2026-10-23 — **A sliced exit check renders the whole surface once (#1228)**: `exit_check`
  measured the whole external surface with `exit_slice.fits` and then `select` measured it
  again at its top, so every sliced check paid the surface twice; the check now picks the
  neighbourhood through `exit_slice.slice_neighbours`, which assumes the surface does not fit
  (`core/commander/exit_slice.py`).
- 2026-10-23 — **The gate's every success check reads open PRs fresh, and a run stops trying a failed commit route (#1231)**:
  `finish` now passes `fresh=True` to `open_pulls_with_head`, like `_post`'s check after a
  success write, so a PR opened with the same head since the run's fallback listing is seen;
  once `/commits/{sha}/pulls` has failed with a 5xx in a run, later reads go straight to the
  listing instead of paying the route's 1+2+4 s backoff per PR.
- 2026-10-23 — **The gate can ask for a relevance re-check again (#1255)**: Gate queue's `auto` job
  has `issues: write`, so the request comment the re-check posts before re-running a stale PR's
  review no longer fails with 403; a PR whose relevance verdict went stale (20+ merges since its
  review) gets a new verdict instead of a `merge-gate` that stays pending.
- 2026-10-23 — **The relevance re-check can comment on a PR (#1255)**: `issues: write` (#1257) was
  not enough; GitHub also wants `pull-requests: write` for a comment on a pull request, so Gate
  queue's `auto` job now has both. A re-check that still fails logs which call failed (checkpoint,
  request comment or the review re-run) and GitHub's own message, not a bare `403: Forbidden`.
- 2026-10-23 — **The merge gate looks again before doubting a review (#1220)**:
  `scripts/ci_gate.py` looks up the review run up to twice more (1 s, then 2 s, never past the
  sweep's deadline) when GitHub lists none for a head with a clean review, and a read that times
  out or cannot connect is retried like a 5xx one (#1208). After that it fails closed as before:
  pending, never a false green.
- 2026-10-23 — **The gate's stoplist drops modals and other common function words (#1215)**: the
  shared stoplist behind the gate's and the exit check's word matching
  (`ingestor.gate_slice.content_words`) now also covers `can`, `may`, `cannot`, `also`, `only`,
  `such`, `nor`, `off`, `out`, `yet`, `again`, `here`, `same`, `own`, `once`, `ever` and `even`,
  so two claims that share only such a word no longer score as close.
- 2026-10-23 — **Four handle edge cases closed (#1333)**: an entry holds one handle per app, so an item an app reports under a new id replaces its stale id; the read-only sentence leaves the claim whenever any stored handle may change the item, whichever app stamped it; a `ui.ask` may offer a change any app's handle can make, whatever app it is sent to; and the handle redirect keeps an observe that links `contradicts`, so rule 11 still marks the challenge.
- 2026-10-23 — **Hint lines are no tighter than body text (#1242)**: GUI hints use line-height
  1.55 (body text is 1.5; #1235 had set 1.45), and the spacing test reads selectors and values
  independent of how `styles.css` is formatted.
- 2026-10-23 — **Hints keep space from buttons and boxes (#1235)**: a GUI hint no longer pulls up
  into the control above it; under a button or a row of buttons it starts 10px below, and its lines
  are set at 1.45.
- 2026-10-23 — **A failed relevance re-check never stops the sweep (#1270)**: reading GitHub's
  error message for the log no longer raises on a body it cannot read (a truncated one raises
  `IncompleteRead`); the log then shows the bare error and the sweep judges the next PR.
- 2026-10-23 — **A human-filed issue is marked "no bot" and handed to the maintainer (#1260)**:
  `.github/workflows/issue-triage.yml` runs on `issues: opened` and, when the author is not a bot,
  applies `agent/human-only` and `status/review-needed` together in one call (repairing an issue
  that carries only one of them), assigns the owner `.github/CODEOWNERS` names for a catch-all
  rule when nobody is assigned, and posts one marker comment that @-mentions them. A re-run is
  idempotent — the labels and assignee are kept and the comment is edited in place — so a
  maintainer who deliberately removes one label is not overridden; dispatching the workflow again
  is what repairs the pair, and the search for the reminder comment pages through an issue's
  comments, so a busy issue does not grow a second one. Bot-authored issues (dependency bumps,
  nightly/CI failures, review follow-ups) are left alone, as is an issue already carrying
  `agent/ok`: a maintainer's grant outranks the automation, which neither contradicts nor revokes
  it: the issue is read again just before the writes and the assignees once more just before the
  assignment, so an `agent/ok` grant or a claim landing in the meantime is honoured. Only a 422
  (a login GitHub will not assign) is tolerated, announced as a warning with the reminder left in
  place; any other assignment failure fails the run once the reminder has landed.
  This is the one
  automation allowed to set `agent/human-only`, which
  `scripts/ci_issue_autonomy.py` already treats as a veto, and `scripts/ci_autolabel.py` no longer
  reads that label as "a human labelled this", so a person's issue still gets its type, source and
  priority from the labeller.
- 2026-10-23 — **JiuwenSwarm is a selectable engine (#807)**: the main backend offers
  **JiuwenSwarm (A2A)** beside OpenAI and the CLIs. One `SendMessage` per ask, a fresh context
  per attempt, only the final `response` artifact read; the endpoint is owner-configured, the
  token lives in the OS keychain bound to that URL, and Save requires attesting a read-only or
  tools-disabled gateway with reasoning hidden. The dispatch roster runs the slot as a text-only
  `jiuwenswarm-a2a@main` engine and never sends it a tool scope or workspace. Health reads the
  Agent Card; Test connection makes one bounded synthetic ask. The pinned gateway's streamed
  reply (one part per token plus the assembled text) is reported once, and its recorded wire
  reply is an offline regression fixture. Live acceptance against a loopback gateway passed;
  task reconciliation and cancellation proof remain open. Review fixes the same day: the reply
  allowance follows the echoed request and measures only the artifacts; a picture, binary or URI
  attachment is refused before rendering; the roster also drops A2A for a stop condition or a
  hard token/cost budget; save refuses what the transport would refuse, without DNS; a draft
  probe matches the URL across every remembered keyed backend; and the in-flight ceiling is
  shared by the transport built for each send. Merged the same day as #1297.
- 2026-10-23 — **A bounded HTTP transport exists for the JiuwenSwarm A2A harness, still unwired
  (#807)**: `adapters/harnesses/jiuwenswarm_http.py` resolves the gateway host once, classifies
  every answer and connects to the admitted address while TLS still verifies the host name, so a
  later DNS answer cannot move a dispatch; remote endpoints must be `https` and public (plain
  `http` only for an all-loopback gateway behind an explicit switch), embedded credentials,
  queries, fragments and zone ids are refused, a 3xx is a refusal rather than a second request
  to a `Location` host, environment proxies are ignored, responses are read to a fixed cap under
  a monotonic deadline that also guards the overflow probe, and the bearer token never enters an
  error. Each dispatch owns its worker thread for the blocking POST, so a cancelled dispatch can
  neither hold the loop's shared pool nor delay the next dispatch; the number of workers is
  capped and a dispatch beyond the cap is refused unsent.
  `DeploymentAttestation` refuses to construct the
  transport or probe the Agent Card unless the owner attests tools disabled/read-only and
  reasoning not exposed; `fetch_agent_card` admits only a same-origin card naming the pinned
  protocol version, and every request carries that version in the required `A2A-Version`
  header. An opt-in live check (`tests/live/test_live_jiuwenswarm_a2a.py`, run as
  `make live`, never in PR CI) admits a real gateway's card and runs one dispatch, and records
  what that gateway served so its fixtures come from the wire. Nothing in `bootstrap` builds it
  and no test in the default run opens a non-loopback socket; live server-side verification,
  task reconciliation and usage accounting remain open.
- 2026-10-23 — **A green nightly is a tagged version; stable is X.Y.0 (#1303)**: ADR-0021
  Amendment 14 supersedes Amendment 13's format. A `main` commit reads `X.Y.(Z+1).devN`, `N` the
  commits since the newest ancestor `ppma-vX.Y.Z` tag, stable or nightly (`0.1.1.dev37` after
  `ppma-v0.1.0`; `0.0.1.devN` with no tag). The nightly's new `tag` job
  (`scripts/ci_nightly_tag.py`) tags a green full night's commit `ppma-vX.Y.(Z+1)` through the
  REST API, once and never moved, and skips red, partial (soak off), already-tagged and stale
  runs. Stable means `X.Y.0` only in `install.sh`/`install.ps1`, `ci_release.py` (whose notes
  now name the nightlies covered), the upgrade test and `ci_connectors.py`.
  `PPMA_CHANNEL=nightly` installs the newest `ppma-vX.Y.Z`, and the tray updates within it. A
  nightly install offers only the connector wheels it ships, no download.
- 2026-10-23 — **The nightly starts from hp-laptop, and a missing night opens an issue (#1304)**:
  `tools/ci/nightly-start.timer` dispatches `nightly.yml` at 18:00 UTC with `night=true`; the
  workflow's own `schedule` stays as the fallback, and its new `night` job cancels a scheduled run
  when tonight's night already exists, so a night runs once. Every hour
  `scripts/ci_nightly_watchdog.py check` opens one `Nightly missing (date)` issue when no night ran
  to the end on `main` in 26 hours and none started in the last 12 is running, and closes it only
  when one completes. The owner installs the timers with `sh tools/ci/install-nightly-timers`
  (ADR-0021 Amendment 8).
- 2026-10-23 — **A PR into a non-default branch gets tier 1 only (#1298)**: a PR whose base is
  not `main` (an integration branch such as `integration/missions`) still runs `check` and
  `hygiene`, but OpenCode review, its relevance judgement and the Gate are skipped and no
  `merge-gate` is posted; the merger never merges it (it lists PRs into `main`), so its
  maintainer merges it by hand. The `opencode-review` label still reviews any base, and an
  unreadable base reads as `main` so the gate never skips on a guess. The gate and the review
  compare against the literal `main`, the branch `scripts/ci_merge.py` merges, so the two sides
  of the contract cannot drift apart if the repository's default branch is renamed. A PR
  retargeted away from `main` loses the verdict its old base earned and its `ready` label: the
  guard replaces the status with a pending `targets a non-default branch; tier 1 only` note,
  which the sweep still evaluates, so a base moved back to `main` is judged again. Any later
  verdict on a non-default PR is replaced the same way; a head that never carried a `merge-gate`
  gets none. `revoke` reads the head's open PRs only to know whether to skip, bounded so a slow
  GitHub cannot outlast the reset, and an unreadable read resets the gate as it always did.
- 2026-10-23 — **Rule 12's "nothing" filter reads edge answers right (#1282)**: an `unplaced`
  item phrased negatively ("no invitation from PPMA was sent", "none of the messages PPMA sent
  reached Alex") is kept as a finding; only a bare "no" or a "no" followed by its reason ("nothing
  — the user opened the PR himself") is dropped, and so are placeholders ("-", "N.A.") and filler
  ("There is nothing unplaced"). `responds_to_ppma` fails open on a stored manifest that is not
  an object instead of aborting the replay.
- 2026-10-23 — **PR status wakes only for a PR's runs (#1229)**: a CI, PR hygiene, OpenCode Review
  or Gate run that is not a pull request's (CI on a push to `main`, a dispatch) no longer starts a
  `ppma-gate` job only for the script to return; such a run has no PR whose labels it could set.
- 2026-10-23 — **The busy *Read again* button stays on one line (#1253)**: in the *Read again*
  card the button no longer shrinks or wraps, so "Reading again…" stays inside its box; the
  event-count text beside it wraps instead.
- 2026-10-23 — **Regression scenarios have a design (#1285, #1283)**: `docs/specs/regression-scenarios.md`
  proposes `tests/scenarios/<scenario>/cases/<case>/` with tiers (nightly, weekly, biweekly,
  manual), hard invariants on every case, voting per scenario, probation and quarantine, offline
  checks in `make check` and a feature-PR gate; nothing runs yet and the owner's decisions D1–D6
  are open on #1283.
- 2026-10-23 — **A portable release and regression testing standard (#1283, #1285)**:
  `docs/standards/release-and-regression-testing.md` states the nightly/weekly/biweekly cadences,
  scenarios and cases, verdicts, lifecycle, PR gate and a porting guide without PPMA specifics, so
  other repositories can adopt it; `docs/specs/regression-scenarios.md` is PPMA's application and
  links to it.
- 2026-10-23 — **Settings has a General page and About PPMA (#1314)**: the settings menu keeps Configure your model, Configure app, Import, Backup and export, Proactivity and a new *General*, which lists Timezone, Language, Privacy, Notifications (desktop app) and *About PPMA*; each page under General goes back to it. About PPMA shows the build version and commit, the install channel and commit, the north contract's version, OS, CPU arch, Python and the configured engines by kind and model, with *Copy for a bug report*. It reads the new loopback, owner-only `GET /_local/about` (names and versions only, never a path, key or token).
- 2026-10-23 — **A sheet that turns modal on resize takes focus from the home (#1203)**: narrowing the
  window below 820px while a settings sheet is open moves keyboard focus off the dimmed home control
  onto the sheet's close button, so the modal sheet owns the keyboard again.
- 2026-10-23 — **A SQLite store rejects a non-finite or negative busy_timeout before it opens
  a connection (#1245)**: `SqliteStoreBase.__init__` now raises `ValueError` naming the bad
  value up front. NaN used to raise `ValueError` and infinity `OverflowError` only at the
  millisecond conversion, past the `sqlite3.connect` call and outside the cleanup try, leaking
  the connection just opened; a negative timeout silently configured no wait at all.
- 2026-10-23 — **A SQLite store whose open fails cleans up after itself (#1232)**: the constructor
  now closes the connection it opened itself before re-raising a failed setup (pragmas, WAL
  switch, schema) — an injected connection is never closed — and the failure-path `ROLLBACK` in
  `_create_schema` runs under the configured `busy_timeout` restored first, so it is not starved
  by the deadline-shortened wait the open's budget left.
- 2026-10-23 — **Rule 12 stops telling the user about their own GitHub work (#1278)**: an
  `unplaced` item that is blank or says "nothing"/"none" is dropped, and the prompt asks for an
  empty list and counts only PPMA's own actions. An app may declare an event type
  `responds_to_ppma: false` (contracts, additive, ADR-0032 Amendment 3, proposed), and the Core
  then marks nothing unplaced for it; the `code` connector declares every event so. The notice
  reads "A reply PPMA can't connect": what the event says, what it seems to answer, and "PPMA
  won't act on it; if you did that yourself, tell PPMA."
- 2026-10-23 — **Rule 12 keeps "none other than" and knows more leads (#1313)**: an `unplaced` item "none other than Alex accepted PPMA's invitation" is kept; "It's nothing", "That's none" and "I see nothing" are dropped. A "no" with its reason after a separator is still always dropped; reading that reason moved to #1326.
- 2026-10-23 — **The wall-time kill test ends only on its injected timer (#1236)**: the mission
  envelope in `test_a_mission_past_its_wall_time_is_killed_with_what_it_started` now carries a long
  wall budget, because that budget also reaches the agent as the CLI's own process timeout and, under
  a loaded `make check`, was ending the run as `FAILED` before the injected timer could fire.
- 2026-10-23 — **Missions protocol adapter prepared (#1030, #1152)**: An injectable typed inbox
  maps Host-authorized snapshots, controls and inputs to Missions, preserving fenced attempt
  identity and separate control-result reporting. Matching committed starting intents can launch
  without treating a committed control ID as proof of execution. This depends on PR #1290's
  shared protocol; historical-attempt projection, empty revoke representation, result review and
  final Host wiring remain explicit integration prerequisites.
- 2026-10-23 — **Missions closes the second-round #1198 review findings (#1152)**: Pause replays
  still reconcile stop confirmation; pending inputs can be reassigned across owner epochs;
  recovery snapshots carry bounded retained attempt references; and the Missions inbox rejects
  in-flight control-ID body conflicts. Added focused regressions without changing Core/Host wiring.
- 2026-10-23 — **Missions reconciles terminal and retryable execution outcomes (#1152)**: Completed
  attempts no longer block later dispatches; revoke retries reuse confirmed stops and reconsider
  unknown results after snapshots advance. Snapshot updates during revocation are reconciled before
  reporting, input remains responsive during stop confirmation, and finished executor handles are
  released with bounded state and pending-result retention; overflow is surfaced explicitly.
- 2026-10-23 — **Missions closes the third-round #1281 findings (#1152)**: Terminal snapshots only
  confirm their explicitly bound PAUSED/COMPLETED attempt; FAILED attempts and retained older
  attempts still require stop reconciliation. Oversized same-revision recovery evidence is rejected
  without raising, and stop proposal overflow no longer escapes a confirmed stop.
- 2026-10-23 — **Optional local LLM deployment and dual fallback are designed (#773)**: the independent `independent_feature/local_llm` branch documents API-only operation, hardware-based model recommendations and owner-selected installation, a HyperAgent router behind the existing Agent port, 0=local-first / 100=API-first preferences with bounded fallback, API/local shadow comparisons with independent quality anchors, cost/latency-aware selection, one shared 30-second interactive reply deadline, an editable Mermaid flow and 124 planned acceptance cases. Core retains task framing, semantic criteria and commit; the proposed shared AnswerReview/control-plane contracts require Core-side review and conformance. API agreement is not truth, and installation success is not per-task quality eligibility. This is documentation only: deployment, routing, shadow evaluation, quality-triggered fallback and unattended main synchronization are not implemented or measured by this change.
- 2026-10-23 — **A finished install becomes the local engine in one press (#773 §8.5)**: `POST /_local/routing/local/install/{job_id}/attach` is the doc's final wizard action — it binds the verified model *and* switches routing on in one write, so no state exists where routing points at a model that was never bound, and a refusal writes nothing at all. It re-checks three things instead of trusting the record, because a record is a past observation: the job is `ready_unprofiled`, the runtime still holds that tag at the digest the choice pinned (a tag can be pulled again to another manifest, and the reviewed bytes are the whole point), and no *other* local endpoint is already attached — silently repointing an engine the owner connected is a change they did not ask for, so it is refused with the endpoint named and they can disconnect it first. The recorded mode is `external` on purpose: this build pulls a model into a runtime the owner runs and never launches one, so `managed` would claim a process PPMA does not own; the model is PPMA's, the service is theirs. `LocalRuntime` gained `provider` and `base_url` — the two facts a binding records besides the model — so the binding names the endpoint the model was actually verified on rather than a default the caller hoped for. On the card, a `ready_unprofiled` row states that it is not attached yet and offers «安装并启用»; afterwards the same row reads «This is your local engine» and offers the step no more, and whether it counts as attached is read from the routing view rather than from a flag the page remembers.
- 2026-10-23 — **The preference card offers a local install and shows the job (#773 §8.4/§8.5)**: under the dial on *Configure your model*, the card now lists what this machine could install — at most three reviewed candidates, each a tier name, the model tag, the download size and the publisher's memory suggestion, marked «Not tried on this machine yet» while no measurement exists — and a candidate with no pinned digest still appears with the sentence that PPMA cannot install it yet and a disabled button, because a visible refusal is more honest than a row hidden to make the machine look unable. Sizes are the publisher's download figure and the model's declared memory need, never a measurement of this machine. An open job is one row reporting its phase in words, the bytes that landed against the manifest total, and a progress bar only when a total exists, so a manifest without a size leaves the card saying what landed instead of drawing a bar of nothing; the single action offered follows the phase («Stop the download» while it runs, «Continue» when paused), so the card cannot ask for something the record would refuse. A finished job reads «Downloaded and checked» with its test-answer time and states that it is still not attached to routing, so the one lie this card could tell — that a downloaded model answers the owner's questions — is the one it is tested against. A failed job names one bounded reason and then the runtime's own sentence, and a reason this build does not know is reported as PPMA's own rather than hidden or forwarded whole. The page polls a running job's record once a second, and only while the document is visible and PPMA is connected; opening the card lists candidates and reads the last job but downloads nothing, so a download starts only from the button the owner presses. The doc's final «install and enable» action is still missing: nothing binds a finished install to routing yet, so no step claims to have routed a prepared model.
- 2026-10-23 — **The local model is an optional, default-off routing preference (#773)**: `engines.json` gained `routing` and `local` sections, written atomically with the slots. `RoutingSettings` holds the feature switch, the preference dial (0 tries local first, 100 tries the API first; both ends still allow one failure switch), a one-switch bound, a 30-second interactive-reply bound and the shadow-learning switch and rates; none of it grants or revokes what an engine may see, which stays the per-engine clearance of ADR-0033. The local model is a separate binding — provider, loopback endpoint, model, trust — never a third slot, a dispatch agent or a mission; `PUT /_local/routing/local` connects a service the owner already runs and refuses any non-loopback endpoint, and the local transport ignores `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY` and refuses redirects. A saved older `policy_version` is reported as `migration_required` with switching forced off rather than reinterpreted, and a malformed routing or local section is dropped without failing the engine slots. Behaviour change is not yet here: nothing routes, switches or samples until the router, the local installer and shadow evaluation land, so an install without a local model answers exactly as before.
- 2026-10-23 — **One switch between the API and an optional local model (#773)**: the built agent chain gained a `LocalRouterAgent` between the tally and the runtime agent, so a request that switches engines is still one counted reply. With the feature off, or with no local service attached, the router delegates straight to the runtime agent and an install behaves exactly as before. With it on, the dial decides which engine is tried first — below 50 local, at and above 50 the API, and a tie goes to the API — and the other engine is tried at most once, after a transport failure, a timeout or a cleared-check refusal (a spent budget is not one: it ends the ask with its reason, §20 R09, corrected 2026-10-24), never after an answer has started streaming and never switching back. Which engine answers never changes what an engine may see: every leg re-checks its own clearance and labels, so the dial cannot widen disclosure, and the local model is still not a slot, a dispatch target or a mission executor. The 30-second interactive bound is divided into a first slice of 15 seconds, a backup slice of 12 and a 2-second reserve for finalizing the reply, shrunk when an earlier caller deadline already applies, so one slow engine cannot spend the whole reply. When both engines fail the last error surfaces and the caller sees an explicit failure rather than a resurrected answer. A permanent refusal (bad request, unsupported shape) is not switchable, so a genuine mistake is not retried on the other side.
- 2026-10-23 — **An interactive reply keeps one 30-second bound from the moment it is accepted (#773)**: `UserMessageTrigger` carries an absolute `deadline`, computed by the runtime when it accepts a converse turn (`INTERACTIVE_REPLY_SECONDS`), and the Core passes that same instant to the reply's ask — `Asks.text` gained the `deadline` argument `Asks.json` already had. The bound therefore covers the queue, both engine attempts, repairs and the checks instead of being re-issued per model: a turn that waited five seconds in the queue has twenty-five left, and the routing adapter takes the earlier of its own bound and the inherited one. The remainder is split into a 15-second first try, at most 12 seconds for the other target and 2 seconds kept back for the checks and the answer; a remainder too small to hold a usable try starts no target and the caller gets an explicit failure rather than a late answer. Background ingestion, missions and model downloads keep their own deadlines and are not forced into 30 seconds.
- 2026-10-23 — **Asking what this machine could install is read-only (#773)**: `GET /_local/routing/local/candidates` reads the platform, the CPU count, total memory, free disk and the accelerator the platform reports, and filters a reviewed catalog to at most three candidates. It installs nothing, starts nothing and sends no private context to a model, so opening the local card costs nothing and works on a machine where nothing fits. A candidate is offered only when its published memory guidance fits inside 80% of physical memory and its download fits in free disk; a machine that will not report its memory is offered nothing rather than a guess, and an empty answer is a normal `api_only` state with one bounded sentence rather than an error or a demand to install. Ordering is by what a trial would cost, smallest first: this build has no latency or quality measurements on the owner's hardware, so every candidate reports `unprofiled` and the GUI can offer a trial run instead of a quality claim. Candidates carry no manifest digest yet, and an install must refuse an unresolved digest rather than pull a tag that can be re-pointed.
- 2026-10-23 — **The owner can pick a reviewed candidate without installing it (#773)**: `PUT /_local/routing/local/selection` records the chosen `catalog_id`, the variant tag it maps to, its digest and the window to start from, and changes nothing else — the local engine stays unbound, routing stays off and nothing is downloaded. The request carries the `snapshot_id` the choice was made against: a machine that now reads differently is refused with "read the candidates again and choose", so an install cannot quietly use a size that no longer fits, and a candidate id this machine was not offered is refused because it was never reviewed for it. The saved window starts conservatively at 8k because the advertised window is not the usable one, and the digest is stored with the choice so a later install can refuse an unresolved one. The choice persists with the other local settings and is reported back as `local.catalog_selection`.
- 2026-10-23 — **The engine preference has a control on *Configure your model* (#773)**: the settings page shows one «Model preference» card under the Main agent, with a single thumb from «Local first» (0) to «API first» (100), the fixed sentence that a failure or a poor answer may switch engines and that what each engine may see is set separately, a switch for whether the local model is used at all, and the local engine's state in words (not set up, not checked, connected, disconnected, stopped). The control is a native range input, so it is keyboard-reachable, moves by arrow keys, Home and End, and holds only a whole number in 0–100; the page saves exactly that integer through `PUT /_local/routing` and re-renders from the view PPMA answered, so a refused save snaps the thumb back with the reason beside it instead of claiming a setting that was not stored. A PPMA that is not connected answers no routing view, so the card offers nothing to save rather than an invented position, and a `migration_required` config gets one explicit «Save this preference» button because the older dial's ends meant something else. Every new string is in the 简体中文 catalog, and the card reuses the proactivity dial's look and behaviour.
- 2026-10-23 — **Every reply a user waits for is inside the one interactive bound (#773)**: an audit of the reply entry points found exactly one, `Runtime.converse`, which both the contract's converse route and the inbox request box's own answer call, so the 30-second bound computed there covers every reply a user waits for and no endpoint can answer outside it. A test drives a turn on a frozen clock and asserts the reply's ask inherits that exact instant — the arrival plus `INTERACTIVE_REPLY_SECONDS`, with the constant itself held at or under 30 seconds — so a change that drops the deadline, or re-issues it per model, fails instead of quietly spending longer.
- 2026-10-23 — **A shadow sample is drawn, not chosen, and the draw records its rate (#773)**: the local/API pair sampler decides whether a request the API is answering anyway may also be asked of the local engine, deterministically from the request id and a cohort seed — a BLAKE2b digest rather than `hash()`, which is salted per process, so a restart cannot resample the same request and a retry cannot promote a skipped one into a sample. Warmup asks every request (rate 1.0) until the cohort holds 50 comparable pairs and then settles (0.1); both are the handoff's starting points, not measurements of anything. Every decision carries the rate in force so a later report can divide by the chance each request had of being drawn instead of describing only the requests that happened to be sampled, and every skip names its own kind — the owner's switch, no attached engine, or the draw itself — because "no engine to shadow on" and "not drawn" mean different things. Only the draw exists yet: nothing runs a shadow, so no switch or rate claims a learning effect.
- 2026-10-23 — **What switched is countable and carries no content (#773)**: `SwitchStats` keeps process-local counters for the asks the router saw, which engine was tried first, which answered, how many switched and how many failed, with the reason of each failure in its own bucket (`timeout`, `unreachable`, `not-cleared`, `out-of-time`, `error`, mapped from the transport error with the timeout branch ahead of the generic `OSError`, since `TimeoutError` subclasses it) and the time of the last record; `GET /_local/routing/diagnostics` answers them under the same owner token, loopback/origin checks and `no-store` as the rest of the settings API. The payload is integers and one timestamp — no request ids, labels, prompts or answers — because §16 asks whether a switch happened and what the verdict and source were, not what the owner said. The counters describe and never decide: routing reads the dial and readiness, so a fresh process reporting zeros cannot change how a reply is answered, and a request both engines refused is counted once as failed with its last reason instead of being counted again as a switch. Tests cover the empty start, the token refusal, a switch recorded with its reason, the manager reporting exactly the router's numbers, and the error-to-reason mapping.
- 2026-10-23 — **The card says what routing actually did (#773 §16)**: under the dial, «What PPMA did» turns the diagnostics counters into sentences — how many replies were answered since this PPMA started, how many the local model answered, how many switched after the first engine failed, how many got nothing, and why the last failure happened — read from `GET /_local/routing/diagnostics` beside the routing view and never from the shared `live()` cache, because a count that only moved on reload would be a stale claim about what just happened. The line appears only after a routed reply has happened and disappears again when the counts cannot be read, so the card shows no row of zeroes it cannot vouch for; a reason this build does not recognise is named rather than dropped, and the whole failure sentence is one catalog key so the reason is translated with it instead of leaking an English phrase through a placeholder. The counters carry no ids, labels, prompts or answers, so the line can say that something switched without saying what was asked; the counting itself also now records which reason ended the most recent failed attempt, since a per-reason count says how often but not what happened just now.
- 2026-10-23 — **An install is a job with a strict walk (#773 §8.4/§8.5)**: `InstallJobs` keeps the managed install's persisted record and only lets it step forward one phase at a time — `preparing_runtime`, `downloading`, `verifying`, `starting`, `benchmarking`, `ready_unprofiled` — with `paused`, `cancelled` and `failed` branching off, because each phase is a claim about work that was done: "verifying" says the bytes are on disk and "ready_unprofiled" says the service answered a synthetic request, so none may be skipped and 100% downloaded is never read as ready. One job runs at a time and one idempotency key opens one job, so a second click answers the existing record instead of starting a second download; a candidate with a blank digest is refused rather than pulled from a re-pointable tag. A record found mid-walk when PPMA starts comes back `paused` with `interrupted`, never as still running, and the next step re-checks the disk and the process rather than trusting the flag; recorded bytes follow the disk, so a resume may report fewer of them, and an unknown total stays unknown so a GUI shows indeterminate progress instead of 0%. Nothing starts a job yet — the downloader, the launcher and the benchmark are injected implementations this build does not have — so no endpoint opens one, and the record is documented as written and tested but unwired rather than presented as a working install flow.
- 2026-10-23 — **The local runtime is Ollama, reached without an opener (#773 §8.3/§8.4)**: `OllamaRuntime` reads the daemon's version, lists what it holds with each model's manifest digest, pulls a tag while reporting progress, and removes one model — all of it over `http.client` to a loopback address, so no `HTTP_PROXY`/`HTTPS_PROXY`/`ALL_PROXY`, no `no_proxy` exception and no redirect handler is ever consulted, which is stronger than clearing a proxy variable: neither prompts nor model bytes can be routed through a proxy, and a redirect cannot move a local call elsewhere. Any non-loopback address is refused when the client is built. A pull is an NDJSON stream read line by line under a cap on both line length and line count, so a broken or hostile daemon cannot grow the process without bound; a status line with no byte count is reported as unknown rather than as zero, and a progress count the daemon did not give stays absent. What a pull answers is the model as the store now holds it, digest included, because that digest is what the pinned catalog choice is compared against — the stream's "success" is the daemon's claim and the store is what a caller can check, so a success with no matching model is a failure rather than an install. A daemon that is not listening, a refused response and a daemon that fails the pull are separated by whether retrying could help. Nothing calls the client yet: the launcher and the benchmark do not exist in this build, so no endpoint opens an install.
- 2026-10-23 — **A model that downloaded is not a model that answers (#773 §8.4)**: `LocalRuntime` gained `probe`, one synthetic call — a fixed prompt with no owner text in it, a sixteen-token cap and no streaming — and `OllamaRuntime` implements it over `http.client` like the rest of the management side. The time it reports is PPMA's own wall clock around the call, not the daemon's `total_duration` field, so the first answer after a pull includes loading the weights and is the number the owner actually waited for; a clock that went backwards cannot report a negative interval. A blank answer, a missing `response` field and a body-level `error` are separated: the first two are answers this client returns as empty text for the flow to judge, the third is a failure. That is the whole claim the record's `benchmarking` phase will make — the model loads and returns text at all — so it is a shallow technical check and never a quality verdict, and a model that breaks only under a long real request shows up here or not at all. Nothing calls it yet: the runner that would step a job through the walk does not exist, so no endpoint opens an install and the client stays documented as written and tested but unwired.
- 2026-10-23 — **An install is stepped by one runner, and a stop is not a failure (#773 §8.4/§8.5)**: `InstallRunner` walks a job through the phases over the runtime port and enters each one only after the previous was proved — the download is followed by a check that the store holds the pinned digest, `starting` by a check that the service answers and still holds the model, and `benchmarking` asks the synthetic question, whose measured latency is kept on the record as `probe_seconds`. A `LocalRuntimeError` becomes a bounded reason chosen by the phase it happened in (`runtime-missing`, `download-failed`, `verify-failed`, `start-failed`, `benchmark-failed`) with one sentence for the owner, never a trace; a blank answer to the synthetic question is `benchmark-failed` rather than ready. A pause or cancel raised from the GUI aborts the transfer through the progress callback, so it comes back as the phase the owner set rather than as a failure, and what already landed stays for the next attempt. Digests compare on their hex bytes and a bare tag matches the runtime's `:latest` spelling, because both are spellings rather than different models; a progress line with no byte count moves nothing and a count past the known total is clamped. Blocking calls run in a worker thread so the loop is never held for a download. No endpoint opens an install yet and nothing launches a process — this build attaches to a runtime the owner already runs, so `starting` is a health check — which is why the runner is documented as written and tested but not yet reachable from the GUI.
- 2026-10-23 — **Confirming an install opens a job whose record is the answer (#773 §8.4/§8.5)**: `POST /_local/routing/local/install` takes only the choice (`catalog_id`, the `snapshot_id` it was made against, an `idempotency_key`) and answers `202` with the install record; the tag, digest, size and volume come from this build's catalog and this PPMA's data directory, so a request cannot open a download that was never reviewed and a browser cannot choose where it lands. The machine is re-read and the catalog re-filtered exactly as when the owner chose, so a stale reading or a candidate that no longer fits is refused rather than downloaded, and one candidate's digest is now pinned from the registry manifest a local daemon resolved for that tag with the size the store reported — the other two stay unresolved and an install of them is refused with the reason instead of pulling a moving tag. The walk starts on the event loop and is never awaited by the request; one job runs at a time and a repeated idempotency key answers the same one, so a double click cannot download twice. `GET …/install` lists every attempt newest first, `…/{job_id}` reads one, `…/cancel` stops it (a stop is the owner's decision, not a failure, and what landed stays) and `…/resume` continues a paused one; a cancelled or failed attempt stays listed because the record is the explanation. An install does not attach the engine — the local binding still names the endpoint the owner chose — so a finished download is a prepared model, not a routed one. The page does not offer any of this yet: the endpoints are reachable and tested, the install card is next.
- 2026-10-24 — **Offline cadence evidence foundation (#1284)**: `scripts/ci_cadence.py` now evaluates trusted-bound Nightly, Weekly checkpoint, immutable-ref, biweekly candidate and release-evidence receipts without running GitHub operations or activating any release gate. Thirty-six zero-network unit tests cover SHA mismatch, missing proof, failed retries, tag conflict, cutoff and human/GUI refusal cases. Existing `make soak/live`, `ci_nightly_tag.py`, `ci_release.py` and Gate Queue remain unchanged; #1283 policy approval and #1285/#1288 execution evidence are still required.
- 2026-10-24 — **A failing CLI engine says why (#1345)**: when Codex or opencode fails a turn, its
  own message (from `turn.failed`/`error` events, or the last stderr line of a non-zero exit) is
  kept as `InferenceError.reason`: one line of at most 300 characters, with credentials redacted.
  The model card's detail after a failed ask, **Test** and a draft probe now read
  "codex reported: …" instead of "The last model request failed" or "check login, URL, key and
  model"; `ppma.log` gets one `main engine codex failed: …` warning per failure.
- 2026-10-24 — **A CLI engine's own failure reason stays on its card (#1354)**: the 1-second
  login-status probe no longer turns a failure the CLI explained (a usage limit, an outage) back
  into connected; it stays `failing` with that detail until a real ask or **Test** succeeds. A
  failure without a reason still recovers on a logged-in probe, and a logout or missing CLI still
  overrides (#376, #536).
- 2026-10-24 — **`devN` counts merges into `main` (#1337, ADR-0021 Amendment 15)**: a build's
  `N` is `git rev-list --first-parent --count` from the newest ancestor `ppma-v*` tag, through git
  or a first-parent walk of the compare API's commits, so a PR's own commits no longer count;
  `main @ 7bdce94` reads `0.1.1.dev175`, not `0.1.1.dev1028`. Release notes use the same count.
- 2026-10-24 — **Disconnecting the model keeps what you saved (#1344)**: `{"kind": null}` on
  `PUT /_local/engines/{slot}` (Settings → Model → **Not configured (keep saved settings)**) now
  keeps the slot's remembered backends, pins and keychain API key, so reconnecting needs no
  retyping. Only `{"kind": null, "forget": true}` (**Also forget every saved model and its API
  key**, confirmed in the GUI) erases them, as every Disconnect did before.
- 2026-10-24 — **Only What PPMA knows moves the home (#1342)**: on a wide window the knows sheet
  still pushes the home right so the feed reads beside it (`body.sheet-push`); a settings sheet
  from the gear menu sits over the home's left side and leaves it, linked-app orbit included, still.
- 2026-10-24 — **A CLI failure reason is plain text with every Authorization value hidden (#1353,
  #1355)**: `safe_reason` in `hyper_agent/adapters/agents/_reason.py` strips ANSI CSI/OSC escapes
  and C0/DEL/C1 control characters, so a line that is only a colour reset is skipped and
  `stderr_reason` takes the line above; an `Authorization` header of any scheme (`token`,
  `Digest`, `Bearer`, …, or a bare value) keeps its scheme and loses its value.
- 2026-10-24 — **Cross-run regression evidence hardening (#1287)**: Reset markers verify their payload digests, bound skewed cutoffs and snapshot existing record identities so no previous fast-clock run survives a reset; non-finite JSON exponents fail cleanly; publishing identifiers recognize more common credential shapes, including attached tokens, without rejecting `task-model-v2`. All checks remain offline and advisory pending #1283–#1285.
- 2026-10-24 — **Cross-run metric evidence can be compared offline (#1287)**: a versioned,
  redacted and deduplicated five-green-run baseline compares three-repeat medians with signed
  token/latency/accuracy deltas and an audited reset path; threshold verdicts remain advisory
  until #1283, and portable Actions history wiring waits for the scenario runner (#1285).
- 2026-10-24 — **A versioned scenario inventory starts (#1285)**: Offline schema, identity,
  fixture and budget checks plus eight documented seed families are prepared; no scenario is
  represented as executed yet and the existing nightly/release gates remain unchanged.
- 2026-10-24 — **A settings sheet over the still home hides nothing you need (#1346)**: beside a
  docked settings sheet the What PPMA knows button moves past the sheet's edge, the stacked orbit
  (820–900px) starts at the sheet's edge so every bubble shows, and the covered feed is `inert`
  (the orbit stays live) until the sheet closes, turns to knows or the window narrows below 820px;
  the gear under any open sheet is inert too.
- 2026-10-24 — **Stochastic evidence, votes and triage primitives drafted (#1286)**: Pure offline helpers under `tests/scenarios/` validate SHA/case/model/judge pins, strict rubric results, repeated-attempt medians and one-vote-per-case nightly/weekly/biweekly thresholds. An auditable transcript-free `run.json` structure exposes every attempt, missing case and hard failure; failed cases require explicit human triage. An additional fail-closed audit regression pins each case's enforced hard-invariant set through scenario aggregation into every per-attempt report (including missing ledger-specific checks), rejects mixed invariant policies, and treats recorded hard failures as FAIL even when the SHA is stale. Per the merged scenario design spec, expired quarantine cases count only on weekly/biweekly, never nightly; an unexpectedly executed retired case still cannot conceal a hard failure. Strict negatives reject malformed JSON evidence, attempts to waive default invariants and any socket/HTTP access. No live runner, release gate or model calls are enabled pending #1283 and #1285.
- 2026-10-24 — **Dispatch agents have explicit data permissions and model pins**: CLI dispatch engines can save independent authorization and a model ID that survive main-backend changes. Configure model shows effective permissions beside each engine; custom gateways can use their allowed model instead of a vendor tier alias. Mission capability descriptions identify missing data authorization instead of implying that a checked-in CLI cannot write files. Check-in alone grants no data access.
- 2026-10-24 — **Default Missions execution reaches Core review (#1030, #1152)**: bootstrap
  composes the real protocol peer; approved dispatches acquire a committed attempt and launch
  claim, routes copy bounded ledger input, owner controls fence revisions/epochs, and staged
  reports enter the existing Core review with durable artifacts. Missing handles remain unknown;
  explicit pause/resume retains pending inputs. Decision dependencies wake the Commander only
  after their committed evidence exists. Local owner endpoints support integration testing.
- 2026-10-24 — **A download that dies leaves the API path answering (#773 §20 D06)**: the case's
  first two clauses were covered (a shortfall is refused with both numbers before bytes are pulled,
  a dead transfer ends `failed/download_failed`), but the clause that matters to the owner was not:
  "API 仍可用". It is now driven through the composed chain. A download stops mid-walk, and the
  owner's next question is answered by the API in one call — no switch, no failure, and the install
  record is byte-identical afterwards, so nothing resumed, retried or cancelled the job behind their
  back. The failure stays on the job: the local engine still reads `not_installed` with nothing
  bound, `installed_model` is `None`, nothing is reported removable or reclaimable, and the shadow
  store names `no-local` — so a half-walked job cannot be mistaken for a model on disk, and its
  failure is never smeared onto the routing counters as if the API had been an outage.
- 2026-10-24 — **A file the local model does not read keeps its file and changes engine (#773
  §20 R13)**: §10.3 step 2 removes candidates on capability before the dial picks a first
  target, and the capability this build did not read was media. A reviewed catalog entry now
  declares which classes its model reads (the three shipped models declare text only), and that
  declaration travels catalog entry → install request → record → the view routing reads,
  so the rule uses this model's own claim rather than whatever the catalog says today. When an
  ask carries an image or a PDF the declaration does not include, the local target is dropped and
  the API answers with the attachment whole — never a dropped attachment and never a reworded
  question. A mixed ask is judged by every class it carries, so a picture beside a PDF needs a
  model that reads both. An unknown set never blocks: an attach, a model the owner already held
  and a record for another model all answer "not known", so a vision model brought by the owner
  keeps being asked with pictures. The refusal is a new switch reason, `no-media`, and the shadow
  sampler skips such a pair under the same name rather than comparing an answer to the text alone.
  Part of #773.
- 2026-10-24 — **A local leg too slow for one slice no longer gets one (#773 §20 B12)**: §10.3
  step 2 filters candidates before the dial picks a first target, and the deadline was the filter
  this build did not read. `latency.py` now records how long each foreground local send actually
  took, and the router drops the local candidate when the nearest-rank p95 of those sends exceeds
  one attempt's slice — so the API answers at once instead of the owner waiting out a slice and
  then switching. The window is bounded, a minimum sample count keeps one slow answer (or a fresh
  install) from filtering anything, the comparison is strict, and the refusal is counted as a new
  switch reason, `too-slow`, beside `too-large`. Memory pressure is still not observed: this build
  reads no RAM or swap figure, so nothing claims to notice it. Part of #773.
- 2026-10-24 — **A profile belongs to an ask contract, not only to a model (#773 §20 E04)**: a
  shadow pair now records the digest of *how* it was asked — the framing version, task,
  instructions and answer shape, never the owner's words — and §18.3's profile rows are keyed by
  space, contract and engine. Two templates over the same installed bytes, or a reworded shape
  instruction, are two rows instead of one, so a template or schema change retires the evidence
  that predates it instead of inheriting it; a pair whose build recorded no contract keeps its own
  `#unrecorded` row. `_render.FRAMING_VERSION` is the part no request can express, and
  `contract.contract_key` derives the rest. What is still missing is the serving runtime's own
  version, which no install record or view carries yet.
- 2026-10-24 — **A profile names the runtime build, not just the bytes and the ask (#773 §20 E04)**:
  an install record now keeps the daemon's own answer to "what version are you", taken at the
  phase that decides whether this model may be installed at all, and the router stamps that build
  on the pair it draws; §18.3's rows are keyed by space, contract, engine and build. An in-place
  Ollama upgrade over the same weights is therefore a different profile instead of inheriting the
  older build's score, and a pair whose install recorded no build keeps its own `@unrecorded` row
  rather than pooling with a build somebody stated. The record is the install's observation, not a
  live reading: a daemon replaced after the install keeps the number it began on, which the next
  install corrects.
- 2026-10-24 — **A promoted shadow answers from its own recording, with nothing going live (#773 §20
  A02)**: the promotion path — an API failure taking the local run already made for the same
  question instead of asking the local engine again — is now driven with the local leg behind a
  replay cassette. The promoted reply is the local leg's recorded answer, the tape is read once (by
  the shadow, not again by the reply), and the engine behind the tape is never reached, so "one
  physical local send and no live call" is counted rather than argued. A fully replayed promotion is
  unreachable by construction and stays that way: `ReplayMiss` is a permanent failure, not one of
  the switchable kinds, so a tape that never recorded this ask cannot be dressed up as an outage to
  promote over.
- 2026-10-24 — **A converse pair is one space's private sample, and no other space's reply may use
  it (#773 §18.3, §20 A06)**: §18.3 says the private samples of different users/spaces are by
  default not mixed, but a pair carried no space at all — it was keyed by the adapter's request id,
  and a CLI session name is reused across spaces, so one space's case could be counted twice while
  the other's was dropped as a duplicate. The turn's space now rides on the ask
  (`AskRequest.space`, routing metadata no adapter renders), and the store keys every pair by
  `(space, request id)`: the same request id in two spaces is two cases, a retry inside one space
  is still one, and the counters gain `by_space` so a mixture cannot hide inside a total. A space
  whose name nobody stated is `None`, which is a statement about the ask rather than a wildcard
  named `"unstated"`, and it never joins a named space's count. The same space is compared when a
  finished local run is promoted into a reply an API failure left unanswered: a pair drawn in one
  space no longer answers a turn in another, which sends that turn's own question to the local
  engine as the ordinary backup instead of quoting someone else's answer. `profiles` follows: one
  §18.3 profile per space and local engine, keyed `space/engine`, so §10.3 point 4 reads a space's
  own evidence instead of a pooled score in which a space of easy, formal turns could open the
  dial's middle for a space of private, hard ones; the evidence inside still names the engine,
  because that is what E04 is about and a space is a place, not a model. A total across spaces can
  still be read as traffic, but no per-space figure is derived from it. The space is deliberately
  not part of `ask_request_key`: it is a fact the model never sees, and folding it in would
  invalidate every recorded answer. Nothing in this changes how a reply is routed — the router
  still hands no evidence to the dial. Part of #773.
- 2026-10-24 — **An ask that froze one API binding is no longer answered by the provider saved
  after it (#773 §20 S08)**: the handoff line 280 freezes policy, profile, binding and deadline per
  ask and says an API switched from A to B must neither answer under B's clearance for A's ask nor
  swap the candidate mid-flight, but the router's API peer was a live view: it re-read the main
  slot on every send, and with local preferred the API leg is only reached after a local failure —
  seconds in which the owner can save another provider. That provider then answered the old ask,
  under its own trust check, in the place the ask had bound. `RuntimeAgent.main_peer()` now returns
  one ask's binding: it names the engine the slot held when the ask asked for it, and a send it is
  asked to make later goes to that same engine or is refused as an unavailable binding
  (`EngineUnavailableError`, zero sends, so the other target can still answer when it is there).
  The engine is compared with the trust check stripped (`_engine_behind`), so re-pinning the same
  engine — narrowing a clearance, revoking a label — is the same provider: the slot's *current*
  check is what the send runs, and a revoked clearance still stops that send (handoff line 387,
  §20 S02). A new ask asks for a new peer, so changing engines still needs no restart. Proven
  offline: an ask frozen on A, with B saved during the local leg's failure, ends as an unavailable
  binding with zero sends to either provider; a narrowed pin on the frozen engine raises
  `NotClearedError` with nothing sent; the next ask still uses B. What this does not prove is a
  live provider swap against a real API (no network in a gate), and the pin a newly saved provider
  inherits for review is unchanged here — this is the in-flight chain only. Part of #773.
- 2026-10-24 — **Skipping the local install still leaves a complete flow (#773 §20 D01)**: the
  API-only promise was tested as a *state* (routing ready with local `not_installed`) and is now
  also driven as a *flow* through the composed chain. From a fresh install with the dial at its
  local-first end, one reply is asked and answered by the API — one call, no weights pulled, no
  synthetic probe, no install job and not even a job file written — so a preference that finds no
  local engine answers from the other end instead of fetching one. The counters deliberately do not
  invent a choice: routing counts asks *between two targets*, so an API-only install reports no
  routed ask, no switch and no failure, and the shadow store names its own reason for drawing no
  pair (`no-local`) rather than leaving "no pairs" unexplained.
- 2026-10-24 — **An API recording names the engine that gave it (#773 §20 A01)**: the local leg
  has filed its takes under its own namespace since A01's first half, but the API leg kept the
  plain request key, which names no engine at all — a take recorded from an `openai` main replayed
  without complaint as a `claude-code` main's answer, and those two answer the same free-form
  question very differently, so a replay could hand one engine's words to another.
  `api_request_key()` now names the adapter, the model, the endpoint and the policy version beside
  the request, and `_api_leg()` passes it per ask, read from the same view the settings surface
  shows the owner, so re-pointing the main slot starts a new namespace. The dial is in neither key:
  sliding the preference is not a change of engine. An install that hands no cassette in still gets
  the plain agent and the plain key, so the feature-off path is unchanged. Part of #773.
- 2026-10-24 — **A budget refusal no longer buys a second target (#773)**: the router treats an
  exhausted money, token or ask-time budget as the owner's policy rather than an engine outage, so
  `BudgetExhaustedError` reaches the Core with its own reason instead of a second engine being paid
  to refuse the same way; only availability failures (transient, timeout, transport, clearance
  refusal) still switch, once (§20 R09).
- 2026-10-24 — **A local engine attached at its daemon root is now reached, not reported broken
  (#773 §8.4)**: `attach_install` records Ollama's natural spelling — `http://127.0.0.1:11434`,
  the root its own docs and `/api/*` use — while both consumers of that binding assumed an
  already-mounted OpenAI base and asked for `/models` and `/chat/completions` at the root. Measured
  against a real daemon, both answer 404 while `/v1/models` and `/v1/chat/completions` answer 200,
  so the install-then-attach flow produced a binding whose check said `failing` and whose routed
  turn failed the local leg and switched away. One rule now decides the address for both callers:
  an empty path is read as the runtime's root and gains `/v1`, a URL that names a path is left
  alone, and the binding keeps the spelling the owner gave, so the card shows the address PPMA was
  pointed at. The probe also distinguishes four states instead of collapsing them, each naming the
  endpoint it asked: nothing answered, something answered and refused (`answered HTTP 404, not a
  model list` — an occupied port, D11), something answered with no model list, or the model is
  absent. Walked on a throwaway server against the real daemon: a bare-root attach, the check
  reporting `works`, then one routed turn answered by the local model with
  `first_local 1, answered_local 1, switched 0`. The same rule settles the attach guard: it now
  compares the two endpoints where the client speaks, so attaching the daemon root after the owner
  connected its `/v1` mount is one service being kept, not a second one to disconnect. Eight new
  tests (twelve cases) serve the four states and both spellings from a loopback stand-in, and
  assert the routed client is built on the same address the probe asks.
- 2026-10-24 — **One engine filling both roles is not two backups (#773)**: §7 forbids passing the same endpoint and model off as the local model and the API engine when they are one server, so the routing view gained `shared_engine`: true when the saved local binding's endpoint and model are the ones the `main` slot already names, compared as the owner would (surrounding space and trailing slashes are not a difference) and only against an OpenAI-compatible `main`, because a CLI or the JiuwenSwarm gateway is never this local engine and matching it would accuse an honest install of sharing something it never shared. The *Model preference* card turns that flag into one sentence — neither backs the other up, point them at different engines to get a real fallback — instead of promising a switch that would re-ask the same server. The flag is a reading, not a rewrite: routing still offers the second target and still counts the attempt, because deciding that an overlap removes a target changes the fallback rules themselves (§10) rather than reporting them, and that decision belongs with the owner. Every routing answer is now built in one place, so a change cannot return a view that has forgotten the new field.
- 2026-10-24 — **An install now proves five things about a model, and records what each one showed
  (#773 §8.4, D13)**: `benchmarking` used to ask one synthetic question and keep one number, which
  said the weights loaded but nothing about the shape or the cap a reply depends on. It now runs
  five checks in one pass — the short question twice, a JSON object, an answer-length cap, and a
  4,950-character long input — so a cold answer and a warm one are told apart, the JSON shape every
  typed Core question arrives in is proved, the cap is seen to be enforced *and* reported, and a
  real-length input is answered. Every check is synthetic (D14) and capped at 16-64 tokens, and the
  long input reads about 1,141 tokens: evidence that a prompt is read, not a measurement of the
  advertised window, which the card now shows beside the publisher's claim. Measured through the
  daemon: `llama3.2:3b` answers cold in 1.10 s and warm in 0.21 s, and `qwen3:4b` answers prose with
  its whole budget — so the first installs `ready` and the second installs `limited` with the
  reason, instead of both reading as a bare number. The verdict is the only judgement: `ready`,
  `slow` (a warm answer past ten seconds — a reporting threshold, not a rejection), `limited`, and
  `unsuitable`, which is the only one that fails a job. `slow` and `limited` finish the install
  because §8.4 counts a passed technical verification as success; their advice names a lighter model
  when the failure was resource-shaped and only another model when the answer had the wrong shape,
  and says in the same sentence that PPMA downloads one only if the owner chooses it. A token count
  the runtime does not report leaves the cap `unproven` rather than passed, and memory is never
  measured: the profile records only what the runtime's own words named, the service going away, or
  `none_observed` — which claims only that these five short calls did not run out. The card renders
  the verdict and the per-check notes as translated enums, so a slow or limited install explains
  itself in 简体中文 without showing an English sentence, and a failed job keeps the checks that did
  complete without a verdict on top of the reason it stopped.
- 2026-10-24 — **All three installable candidates name the bytes they will pull (#773 §8.3)**: the
  catalog used to pin one manifest digest and leave the other two `null`, so two of the three
  offers a chooser showed ended in the backend's «this candidate has no pinned digest» refusal. Each
  entry now carries the sha256 of its tag's registry manifest body — the value a daemon reports as
  the model's own digest in `GET /api/tags` — and a download total taken from that manifest instead
  of a rounded "about 2 GB": layers plus the config blob, the number a pull reports and the number
  the disk preflight and the shortfall sentence spend. The recipe was checked, not assumed: the
  same hash of `qwen3:8b`, `qwen2.5:7b`, `qwen2.5:3b`, `qwen3:0.6b` and `llama3.2:3b` reproduces
  the digest the store already reported for each, and each computed total equals its reported size
  byte for byte, with `llama3.2:3b` pulled here for the purpose. The catalog revision moved to
  `2026-10-24.1`, so a choice saved against the older list names figures this build no longer
  stands behind. The refusal of an unresolved digest stays in the engine and the walk, now tested
  against an offer with its digest removed rather than against a shipped candidate, and the card's
  «PPMA cannot install it yet» row guards a future entry rather than warning the owner today. Still
  the publisher's guidance and not a measurement: the memory figure and the advertised window.
- 2026-10-24 — **The local install flow was run on real hardware, and three things it could not do were fixed (#773 §8.4, §8.5)**: a full walk against a real Ollama (`qwen3:8b`, already in the store) on macOS/arm64 — 10 CPUs, 16 GiB, 298 GiB free — read the machine, offered three candidates with one pinned digest, opened a job, walked `preparing_runtime → downloading → benchmarking → ready_unprofiled`, timed the model answering in 2.0 s, attached it (`external`, loopback, model named) and switched routing on in the same save. The walk found what the unit tests could not. **Free disk was part of the snapshot id**, so a confirmation seconds after the chooser was refused with "the machine changed"; disk moves by itself on any running machine, so *every* install failed at the second step. The id now names the machine (platform, machine, CPU count, memory, accelerator) and free disk is re-read at the choice and compared with the download it would spend, refused with both numbers when it no longer fits. **The probe asked a reasoning model to answer with a sixteen-token cap and no `think` flag**, so `qwen3:8b` spent the cap deliberating and returned an empty answer with `done_reason: length` — the install failed `benchmark-failed` on a machine that answers "ready" in two seconds with thinking off. The probe now asks for the answer, and a runtime that ignores that is named ("reasoned instead of answering") instead of being reported as a model that said nothing. **A finished install attached at `untested`**, directly under a line reporting the seconds it had just measured, and the job record's `install_volume` named the app's config directory; the attached engine now starts at `works` with that measurement (a later process holds none and says `untested` again), and the record names the volume the probe measured. Reaching this also corrected the spec's claim that no endpoint opens a job — the walk, the cancel, the resume and the attach all exist; what does not exist is the launcher, so `starting` remains a health check on a service the owner runs.
- 2026-10-24 — **PPMA deletes the local model it downloaded, and only that one (#773 §8.2, D12
  D15)**: disconnecting the local engine freed the binding and the process but left the bytes, so a
  model PPMA had pulled stayed on disk forever with nothing able to name it. `DELETE
  /_local/routing/local/model` now removes it, and it can do so only for a model PPMA demonstrably
  fetched: the newest install that finished ready, with a record saying the pinned bytes were
  **not** already in the store when that install asked for them. That flag is written before the
  pull, since afterwards the store holds the model either way; a record from before the flag, or a
  runtime that would not list its models at that moment, keeps `null`, which is read exactly like
  "someone else's" and never as permission (D12). A model the owner already had, even at the
  identical digest, is refused with the sentence naming it as theirs. Three ordered refusals keep
  the destructive step from surprising anyone: an install still walking is refused rather than
  cancelled, because that download is the owner's work; nothing installed is an answer, not a
  crash; and a foreign model is named as not PPMA's to delete. The write order is what makes a
  failure safe — the binding is released under the routing lock before the daemon is asked, and a
  refusal leaves routing untouched with a message saying nothing was removed. A reply that started
  before the release keeps streaming: the router counts the local sends in flight, and the delete
  waits for them, bounded by the same 30 seconds a reply has in total, then reports a send that
  outlived its own bound rather than deleting the model out from under it (D15). Shared blobs
  survive by the daemon's own accounting (`/api/delete` drops the manifest and only the blobs no
  other manifest references). The record then moves to
  `removed` and the engine stops only after the bytes are gone, so an uninstall that failed can
  never leave the card claiming freed space; the API engine, its key and its model are untouched,
  leaving the owner on API-only routing with their settings intact. Two fixes came with it: the
  adapter had required a JSON body from `/api/delete`, which answers a real success with HTTP 200
  and no body at all, so every successful delete was being reported as a failure; and the card now
  shows what deleting would free before it is deleted. Checked against the daemon this machine
  runs: on the owner's own `llama3.2:3b` the route refused with origin `true` and left the store
  byte-identical, and a probe tag created with `ollama cp` from that model was deleted for real —
  the probe manifest gone, the source digest unchanged, every other model untouched. Not covered:
  the view names only the newest ready install, so models an earlier PPMA install pulled are still
  on disk and are not offered for deletion.
- 2026-10-24 — **PPMA can start a local runtime it owns, and can only stop that one (#773 §8.4,
  D11, D12)**: `starting` was a health check on a service the owner already ran, so an install could
  prepare and download a model and then have nothing to attach it to. It now asks the endpoint for
  its version, reuses whatever answers, and only when nothing answers starts `<runtime> serve` on the
  loopback endpoint PPMA is already configured for — so a port held by another service is never
  launched over, and a host without a launcher records one sentence instead of waiting for a service
  that will never come. The launch is an argv list handed to `exec` (never a shell, D16), detached in
  its own session with no inherited descriptor, its output appended to `local-runtime.log` beside the
  install records, and `OLLAMA_HOST` naming the address and port; the model store is left to the
  daemon's default, so the owner's existing downloads are shared and nothing is duplicated or
  deleted (D12). The process is recorded on the job before the health wait, because it exists from
  the moment it starts: a launch that never answers still leaves a runtime behind and the record
  names its pid. Ownership is then a claim the host can check rather than a flag: a pid is reused by
  the operating system, so the handle keeps the launch command's name and the host re-reads that
  process's own command line, answering "not mine" when it cannot read it. `DELETE
  /_local/routing/local` forgets the binding first, so no send can reach the endpoint once it
  returns, and only then asks that one process to exit — `SIGTERM` and a bounded five-second wait,
  never `SIGKILL`, so a runtime that ignores the ask is reported as still running rather than forced.
  An instance the owner runs, and one attached from elsewhere, has no handle and is never stopped;
  detaching stops a service and deletes no model files. What is still missing is a way back: the
  card can start a runtime only while an install walks `starting`, so after a detach the model is on
  disk and nothing offers to start that runtime again — the next slice adds "start it again" from
  the install record, and until then re-attaching expects a service the owner started. Checked on
  this machine on a spare port, so the daemon the owner runs was never touched: the launch answered
  in 0.22 s, `SIGTERM` ended it in 0.01 s, the port was dead afterwards, `11434` answered before and
  after, and the daemon's own log named `OLLAMA_HOST:127.0.0.1:11500` and the owner's
  `OLLAMA_MODELS` store. A handle whose pid belonged to another program answered `running: false`,
  so `stop` refused it.
- 2026-10-24 — **A restart brings back the local runtime PPMA started, and only that one (#773 §8.1,
  D11, D13)**: `starting` could launch a runtime and `DELETE /_local/routing/local` could stop it, but
  nothing brought the service back after a restart — the model stayed on disk with no way to start it
  again, so a saved local choice quietly became an engine the owner had to start by hand. PPMA now
  restores it on startup, once the Runtime is up: it re-reads the saved local binding, asks the host
  whether the recorded process is still alive, and only when it is not starts it again exactly as the
  install walk would, moving the record to the new pid. The same is offered as `POST
  /_local/routing/local/start`, which the card shows as one button in the one state a button can
  leave — `stopped` on a `managed` engine. What it never does is adopt: an instance the owner runs and
  one attached from elsewhere have no handle on any install record, so the route answers with the
  engine unchanged instead of claiming a start it did not make; it adds no login item and no system
  startup entry, and it neither waits for nor measures the model, so a slow start cannot hold the
  server's own startup and the probe reports the state. The two outcomes are named rather than
  smoothed over: a start that worked sets `untested` and says the engine came back but is not checked
  yet, and a failed one sets `stopped` with the sentence that names both ways out — start it by hand,
  or attach one that is already running — which is also the state that turns the button on. Neither
  falls through to another engine or another model (D13), and a restore that raises is logged and
  dropped rather than failing the server: the local engine is the API's fallback, never a
  precondition for serving. Checked on this machine on a spare port, so the daemon the owner runs was
  never touched: a record naming a dead pid restored `ollama serve` as a new pid, the endpoint
  answered version `0.32.4`, a second restore started nothing a second time, the probe reported
  `works`, `DELETE` stopped it and the port was dead afterwards, and `11434` answered before and
  after.
- 2026-10-24 — **A drawn shadow sample now runs, and stops with the switch (#773 §18, D3)**: the sampler could decide that a request the API was answering might also be asked of the local
  engine, but nothing took that decision, so the draw was dead code. The router now offers the
  pair to `ShadowPairs` after the API has answered, and only for the interactive reply: a
  command decision or a dispatch will need a rubric for "correct" that does not exist yet.
  The store runs the local leg as its own task on the frozen request, so the owner's reply
  never waits for a comparison; a request arriving while one shadow runs is skipped and
  counted rather than queued; one request id never becomes two pairs; and the store is
  bounded (200 pairs, a day, in memory only) and logs ids and task names, never the words.
  A local failure is kept as a failure, not as an empty answer, so a broken model cannot
  teach what silence would. Turning the switch off, detaching the engine, or deleting the
  model cancels the run in flight and drops the pairs, which is what §8.2's "stopping local
  stops its shadow work" requires. A request without a stable id is not shadowed at all,
  because a pair that cannot be deduplicated would weigh twice in any average built from it.
  The comparison itself is still missing: pairs accumulate and nothing scores them, so an
  instalment can still not claim that shadow learning improves its routing.
- 2026-10-24 — **The local engine now runs the window PPMA was told it runs (#773 §20 R13)**: the
  install record kept the window the catalog *advertises* and started the daemon with no window at
  all, so the runtime loaded whatever its own default happened to be — smaller than the catalog
  says — and a prompt past the real window was cut by the daemon with no error, coming back as an
  answer indistinguishable from a good one. A managed start now hands the window over as
  `OLLAMA_CONTEXT_LENGTH`: the saved choice's window when that choice names the same candidate
  (the conservative 8k, or what the owner widened it to after a trial), otherwise the conservative
  default, and never a value inherited from the owner's shell, which is cleared first so it cannot
  decide what PPMA's daemon reads. `InstallRequest`/`InstallJob` carry `context_tokens`, the job
  copies it rather than re-deriving it, and both launch sites — the install walk and the startup
  restore — ask for the same number, so the process that was benchmarked and the process later
  routed to cannot differ. A record written before the field existed says `None` and starts the
  runtime without one: a missing fact is not a zero, and the host refuses a window that is not
  positive before it launches anything.
- 2026-10-24 — **An ask too big for the local window now says so instead of being cut (#773)**:
  `LocalEngineView.context_tokens` reports the window the running local engine was started on, and
  reports `None` unless PPMA is what chose it — a runtime the owner already ran keeps its own window,
  and a record for another model says nothing about the bound one. Against a known window the router
  estimates the ask's size first (`request_tokens`: four ASCII characters to a token, one token per
  non-ASCII character, since a Chinese character costs about a token and `chars / 4` would under-count
  exactly these asks), and an ask past the window is not sent to the local engine at all: the middle
  tier answers and the refusal is counted as the switch reason `too-large`. Nothing is trimmed to fit
  and no sensitivity label is dropped, so the answer is never an answer to a shortened question. A
  shadow pair meets the same rule, because a pair whose local half was cut would grade one question
  against another; an unknown window blocks nothing, because a guess is not a limit; and the estimate
  counts text only, so a request that is too big purely through an attachment is still not caught.
- 2026-10-24 — **A local model's memory is now priced at the window it would run, not read off
  its file (#773 §8.3, §20 D05)**: a card that said "the publisher suggests 9 GB" could not answer
  the case D05 names — a small download whose cache at a wide window is what actually fails — so a
  2 GB file at a 131072-token window read as cheaper than a 4.9 GB one that would fit. The estimate
  is now `weights + KV(context × slots) + runtime/scratch + one slot's scratch`
  (`hyper_agent/ports/local_peak.py`, `peak@1`), with the per-token cost coming from each model's
  own attention geometry: 112 KiB for llama3.2:3b (28 layers, 8 kv heads, 128+128) read from its
  GGUF metadata on this machine, 144 KiB for the two qwen3 entries from their published config.
  The window is the build's own 8192-token trial and one slot — PPMA sets no parallel-slot
  variable, so the figure is a floor for a daemon the owner runs, never a measurement of it. A
  candidate's requirement is the larger of that peak and the publisher's figure, so arithmetic may
  raise a published requirement and never lower it, and a model whose geometry PPMA does not know
  keeps the publisher's sentence instead of a guessed one. Choosing or installing a window whose
  cache does not fit is refused before the download with the tokens, the need and the allowance
  named (`llama3.2:3b` at 131072 asks 16.6 GB where this machine allows 12.8), and the install card
  says "needs about 3.5 GB of memory at 8192 tokens" instead of a download size. Still a floor:
  no pressure test ran, so a real peak on this machine is unmeasured (§20 D05 stays a claim).
  Part of #773.
- 2026-10-24 — **The middle of the dial stops guessing and waits for a profile (#773 §10.3, §13,
  R13)**: the routing order treated "below 50" as "local first", so a dial of 20 sent the turn to
  the local engine before anything knew whether that engine was good enough — the midpoint rule
  §10.3 never states, taken from a clause about an equal-cost tie (`J_local == J_api`) and applied
  to the dial instead. §10.3 step 3 fixes only the two ends (`0` local first, `100` API first) and
  makes both of them one-failure switches; step 4 lets `1`–`99` prefer local *only* when a matching
  profile has evidence and the whole foreground-path cost is known, and otherwise says to start with
  the API and accumulate shadow. Neither half exists here (no profile store, §20 E04; no price
  version, §20 B14), so the order is now: `0` starts local, everything above it starts with the API.
  The middle is still a preference and not a veto — one availability failure still switches to the
  local engine, exactly as at `100` — and the default dial is untouched, so installs that never moved
  it behave as before. Free-text comparison and the profile arithmetic that would one day justify the
  middle are still open; this only stops the order from claiming evidence it does not have.
  Part of #773.
- 2026-10-24 — **Switching the local feature off now stops the shadow too (#773)**: a request
  answered while routing was off was still offered to the local engine for comparison, because the
  router treated "the dial is off" as one condition with "no engine is attached". Handoff §20 R01
  asks for the legacy path and no new shadow when the feature is off, and §8.2's "disable local"
  stops routing and shadow tasks alike, so the two conditions are now separate: the feature off
  answers from the API, calls no local engine and counts the skip as `routing-off` (a new short
  reason in the diagnostics' `shadow.skips`, beside `switched-off` and `no-local`), while an
  enabled feature with no attached engine still counts `no-local`. The shadow's own switch keeps
  its meaning — an enabled feature with the switch off measures nothing — but it can no longer
  keep measuring a feature the owner turned off.
- 2026-10-24 — **One reply, one comparison and one download run at the same time (#773 §20 I05)**:
  the three streams of the optional local flow are now driven together in one loop instead of each
  on its own. While an install job is downloading and a shadow comparison is blocked inside the
  local engine, two owner questions are answered by the API — the first drawing the comparison, the
  second offered a pair and skipped as busy — and both replies come back with the download and the
  comparison still in flight, so neither is on the reply's path. The bounds are read from the
  records rather than from a clock: one physical local send, one `busy_skips`, one refused second
  install ("already running", not queued), and one download of the pinned model once the walk
  reaches `ready_unprofiled`.
- 2026-10-24 — **The dial now only reroutes the interactive reply (#773 §20 I04)**: the router
  used to route and slice every ask that reached it, including a `mission.run`, so with local-first
  a dispatch could be handed to the local model — which has no tools — and every ask was given the
  fifteen-second interactive slice whatever budget it was opened with. Handoff §12 opens by scoping
  the switch algorithm to asks with no external tool effects, §17.5 hands `mission.run` back to the
  existing mission delegate with its own trust and bounds (the local model must never silently
  become a mission executor, and a mission that already ran on an engine must never be run again
  somewhere else), and §12 point 1 bounds the *interactive* entry at 30 seconds. A task that is not
  the interactive reply is therefore delegated to the chain below untouched, its own deadline and
  budget travelling with it, and the only thing recorded is the `other-task` skip. A reply the
  runtime stamps `<task>@<media>` is the same interactive reply and is still dialled; the picture is
  weighed by the existing window and media checks instead. As a quality decision the scope is the
  same: a command decision or a dispatch has its own contract, so it cannot be re-run for a
  comparison until something knows what "correct" means for it (D4, H04).
- 2026-10-24 — **The local leg is behind the cassette too (#773)**: `build()` wrapped the API leg in a `ReplayAgent` but handed the router `lambda: manager.local_agent`, so a replay run answered the local side from a live loopback call while the API side came from a recording — a reading that proves nothing about the answer and quietly dials a server during a run whose whole point is that it dials nothing. The local leg is now selected per ask through the same store: in replay it is a `ReplayAgent` with no inner engine, so a missing recording is a `ReplayMiss` and is structurally unable to open a socket (and `ReplayMiss` is not a switchable error, so the router cannot paper over the gap by falling back to the API and calling the result a comparison); in record it wraps the engine bound at that moment, because the binding can move between asks and a wrapper holding yesterday's engine would file the wrong server's words under this one. Recordings are keyed by provider, model, base URL and policy version under their own `local-key-v1` namespace, so the two legs of one exchange cannot collide and re-pointing the engine starts a new namespace rather than replaying a stranger's answer; the dial is deliberately left out of the key, since it chooses which leg goes first and not what an engine says. The earlier router tests passed because they built both legs by hand from two separate cassettes; the composition root built neither, and there is now a test that reads the chain `build()` actually assembles.
- 2026-10-24 — **A routed ask has two direct peers, not a hidden third engine (#773 §20 R11)**:
  the router wrapped the runtime agent, and that agent answers a closed-option (`OptionsShape`) ask
  from the System-1 slot when configured — so with local routing on, the "API" target of an
  options ask was really System-1, and a failed System-1 was even answered by main *inside that one
  target*. The routing counts then credited a switch to an engine that did not answer, and a shadow
  pair could compare two models while naming others (§20 H10). `RuntimeAgent.main_peer()` gives
  the main slot as its own peer: it resolves the binding on every ask, runs through the same wrap
  (so the call cap, the call policy and the health record stay the main engine's), dispatches no
  Options shape to System-1, and takes no System-1-to-main fallback. While the feature is on the
  router asks that peer (`api_peer`), keeping the API leg's cassette wrap, so record and replay
  still file the answer under the API leg (A02); with routing off it still delegates to the chain
  below, System-1 fast path included, exactly as before #773. A peer that is not configured is not
  a target: with no main engine, the local model is the only target instead of the ask spending its
  first slice on an engine that cannot answer. Part of #773.
- 2026-10-24 — **A shadow pair is now compared, and a JSON answer stops counting as a failure
  (#773 §18.2, §18.3, §18.4)**: the store kept the API's answer and the local engine's answer but
  nothing read them, and a model that answered correctly in JSON was recorded as
  `answered in a non-text shape` — a *failed* run, so the one number a reader uses to decide the
  local target is unusable counted correct structured answers as breakage. A pair now carries the
  API's answer in the field its shape names (`api_text`/`api_json`/`api_options`), and settles with
  one verdict: `equivalent` (the same object under the Core's tolerance, or the same option on top
  of both probability maps), `differs` (the two targets disagreed), or `uncomparable` with a reason
  (`needs_rubric`, `different_shape`, `no_reference`, `ambiguous_choice`, `too_deep`). The order is
  §18.2's: JSON and options are compared mechanically first — keys, numbers as numbers, list order
  as part of the answer, `bool` never equal to `1` — while free text stays `uncomparable` until a
  registered evaluation task exists, because §18.4 forbids passing "both are non-empty" off as
  validation. A mismatch is never recorded as the API winning (§18.2 "不能默认 API 赢"); it is a
  disagreement. `GET /_local/routing/diagnostics`'s `shadow` block gains `equivalent`, `differs`,
  `uncomparable` and `verdict_reasons`, and `failed` no longer includes an answer this build cannot
  compare. Counts and short reasons only: still no request id, label, prompt or answer.
  Part of #773.
- 2026-10-24 — **A shadow sample of zero now says why (#773 §18, H03, H05)**: the store counted
  what happened to pairs it held, so a request that was never offered left no trace at all
  and "no pairs answered" could not be told apart from "nothing was ever drawn". The store
  now counts a skip with a short reason — `switched-off`, `no-local`, `not-drawn`,
  `other-task`, `unnamed` — and `GET /_local/routing/diagnostics` carries a `shadow` block
  with `stored`, `held`, `pending`, `settled`, `answered`, `failed`, `duplicates`,
  `busy_skips`, `dropped`, `closed_skips` and those reasons. One rule fell out of it: the
  delegated path counts `no-local` instead of returning before the shadow sees anything. The
  other rule this entry first stated — that the shadow is its own switch, so a request the
  router delegates with the feature off is still offered — was wrong and was corrected the
  same day: the feature switch off stops routing and measurement alike and is counted
  `routing-off` (handoff §20 R01, §8.2). The block is integers and words, never a request id,
  label, prompt or answer.
- 2026-10-24 — **A shadow pair now names the model it is evidence about (#773 H10, §20 E04)**: a
  pair kept the frozen request, both answers and the policy version, but nothing said *which* local
  model produced the local answer, so a count built from pairs was a statement about "the local
  model" in general rather than about the engine that answered. After the owner swaps
  `llama3.2:3b` for `qwen3:4b`, that ambiguity is the inheritance §20 E04 forbids — the old profile
  lapses, the new model does not inherit its score — and no store could tell the two apart. A pair
  is now stamped when it is drawn: `local_engine` from the binding that is about to be asked
  (provider, model, and the manifest digest only where a managed install resolved one) and
  `api_engine` from the answer's own provenance, neither read back from the settings later.
  `GET /_local/routing/diagnostics`'s `shadow` block gains `by_local_model`, one row per engine
  keyed by a short spelling (`ollama/qwen3:4b`, `…@<twelve hex>` when a digest is known), because a
  blended number would credit the new model with the old one's samples. A pair that names no engine
  is its own `unstated` row rather than being spread across the models that happen to be known, and
  a failed run stays in the row of the engine that broke: counting only answered runs would make an
  engine that fails half the time look sampled as often as one that never does. The key is a model
  name, never content — no row names a request, a label, a prompt or an answer. Part of #773.
- 2026-10-24 — **A shadow sample now reports what it supports, and mostly that is nothing (#773
  §18.3, §10.3)**: the diagnostics block could say how many pairs agreed, but not whether that
  number was a profile a dial position could be started on, so §10.3's middle stayed closed for
  reasons a reader could not see. `GET /_local/routing/diagnostics`'s `shadow` block gains
  `profiles`, one §18.3 reading per local engine keyed the way `by_local_model` already is. A
  profile counts the references (requests whose API side was a usable answer in the shape asked
  for; a request the API never answered is not in the denominator at all), how many of those anyone
  could judge, how many agreed, how many disagreed, how many failed, and how many nobody could
  judge yet, and it reports agreement beside its Wilson lower bound (two-sided 95%) so a small
  sample cannot read as a trend. A technical failure is a known substitution failure and counts as
  judged; a pair nobody could judge lowers coverage and never the numerator; a retried request is
  one case, not two. §10.3 point 4's four preconditions are each named in `blockers` — fifty
  references, eighty percent judged coverage, thirty frozen independent anchors, no critical
  failure — plus whether the whole foreground path can be priced, so `sufficient` is false for
  every engine on this build: there is no anchor set, no rubric that could call an answer
  critically bad (§18.2, §18.4), and no price version (§20 B14). The numbers are recomputed from
  the traceable pairs on every read, never stored, and nothing here changes how a reply is routed:
  the middle position still starts with the API. An unstated engine keeps its own row, and a
  swapped or re-quantized model starts a new profile rather than inheriting one (§20 E04, H10).
  Part of #773.
- 2026-10-24 — **A shadow the API's failure may use as its backup, without a second local send (#773)**: with the API preferred, a failure left the router one ordinary switch — ask the local engine the same question the shadow store may already be asking it in the background, which is two physical sends of one request and two bills for one question. §13 point 7's promotion is now implemented: before the switch, the router looks for the pair kept for the *same* request under the *same* policy version, and if that run has already answered, its answer is the reply — attributed to the local engine that produced it, charged to this reply once, and reported in the store's counters apart from the learning spend nothing used. If the run is still going, the reply waits for it inside the slice the local backup would have had, and never starts a parallel send; if it has already failed, the local target counts as tried and *is not re-run*, so a failed shadow cannot reset the one-switch limit or spend a second 12-second slice to fail again. The identity that makes this legal is the request's own content plus the policy version — deliberately not the provider's per-call id and not the caller's deadline, so the ordinary retry of an identical question finds the run the first attempt started, while a policy change or a different question finds nothing and falls back to the ordinary switch. One consequence worth stating plainly: a promoted answer stops being an independent comparison sample, because it *is* the reply now, which is why the coverage card counts it as `promoted` rather than as one more answered pair.
- 2026-10-24 — **A local shadow run's spend is now counted, and outlives the pair (#773)**:
  `ShadowCounts` reports the prompt and completion tokens the local legs spent
  (`local_input_tokens`, `local_output_tokens`) with `costed`/`uncosted` as the denominator, so a
  total is read as a floor rather than as an average over runs that silently reported nothing; all
  four are read back through `ShadowCoverage` on `GET /_local/routing/diagnostics`. The
  sum is accumulated when a run settles — necessarily after the reply it shadowed was answered, so
  it can never inflate that reply's accounting — and it survives the forgetting of its pair (a
  switch turned off, a full store, a day gone by), because the tokens are a fact about the machine
  and not a copy of the owner's words. A leg that failed is counted as unknown, not as free, and an
  engine reporting a negative count cannot refund the runs that did report. Local inference bills
  no API dollars, so these numbers say what a comparison cost the machine, never what routing
  saved; and nothing weighs the pairs yet, so no learning effect is claimed.
- 2026-10-24 — **The middle of the dial is decided by §10's formula, not by a branch (#773 §20
  R06/R13)**: positions 1–99 used to fall through to "ask the API first" as a hand-written
  comment, and the comment's own reason had gone stale — it said no profile store existed, which
  stopped being true when §18.3's per-engine profile landed. The comparison §10.3 point 4
  describes is now code: `lambda(s) = s / (100 - s)`, `r_local` as the worse of the agreement and
  anchor Wilson lower bounds, and two `J` values that price the whole foreground path (expected
  fallback and amortised comparison included) against a required price version. The local model is
  asked first only when the profile's preconditions hold and `J_local < J_api`; equal cost starts
  with the API. Today every middle position still starts with the API — no sufficient profile and
  no price version — but it says which of the two it is missing, and the day pricing lands the
  order changes by supplying figures rather than by rewriting a rule. Part of #773.
- 2026-10-24 — **The install asks what window the engine is really reading (#773 §20 R13)**:
  `OllamaRuntime.running_window` reads `GET /api/ps` for the `context_length` the loaded model was
  started with, the install keeps it as `window_measured` after its own synthetic calls have loaded
  the model, and the routing view reports the smaller of that and the window PPMA requested. A 6K
  request is therefore handed to the API instead of to a daemon reading 4K, which is the §12 failure
  the routing rule exists to prevent; a daemon serving more than PPMA asked is reported at the asked
  number, because the memory fit the install was accepted on was computed there and §8 line 224
  forbids treating a claimed maximum as the local default. A service the owner already ran now has a
  window at all — PPMA never sized it, but the install measured it — while a record with no
  measurement still answers `None`, which the router reads as "not known" and never as "small". The
  `running_window` number is one observation of one load: runtimes describe only what they are
  currently serving, so "not loaded" and "did not say" are the same `None` and a daemon restarted
  smaller afterwards keeps the older number until the next install corrects it.
- 2026-10-25 — **The log says why a full-surface ask restarted (#1380)**: each Codex Core ask
  logs `codex session … start=resume|fresh reason=…` (`none`, `busy`, `idle`, `max_turns`,
  `growth`, `delta`, `too_large`, `compacted`), and each stable-layout render logs `surface
  layout render … reason=…` (`appended`, or the rebase cause `first`, `idle`, `left`,
  `settled`, `costly`, `long_log`). Names and sizes only; no behaviour changes. Part of #677.
- 2026-10-25 — **A Codex Core ask keeps to its task's own cwd slots (#1399)**: slots were shared
  by every task, so any other ask on slot 0 sent the next decide or jurisdiction to a slot with
  no session, a fresh ~600k-token start. `codex session` lines now name the `slot`, an overlap of
  the same task says `busy`, and a session swept as idle says `idle` (#1382). Part of #677.
- 2026-10-25 — **Regression scenario specifications agree on review refinements (#1295)**: the portable testing standard and PPMA spec now align on pre-case cap admission and FAIL(cap), semantic case hashes and stale sign-offs, platform/backend floors, first-run seeds, manual sign-offs, expected failures, strict silent-question assertions, triage, lifecycle validation, not-applicable results, and one `Use cases:` PR declaration token. This documents the future runner and gate contract; it does not enable the planned scenario workflows or gates.
- 2026-10-25 — **Regression-spec follow-up (#1295)**: Clarify scenario-versus-case not-applicable records, sign-off-based manual verdicts, per-run cap failures, offline versus runtime silent-question checks (including zero questions), and pinned index issue reopening across the PPMA spec and portable standard. These define intended behavior; runtime enforcement remains in its implementation issues.
- 2026-10-25 — **The nightly starts again (#1325)**: the soak and live job caps are computed by a
  new `caps` job in `nightly.yml`, because GitHub expressions have no arithmetic and no max(): the
  arithmetic `timeout-minutes` expressions made GitHub reject the whole workflow file as invalid,
  so no nightly run had started since 2026-10-22. A test now fails on any arithmetic in a `${{ }}`
  expression anywhere in `.github/workflows/`.
- 2026-10-25 — **An entry leaving the surface no longer rebuilds its cached base (#1387)**: the
  stable layout appends `{"id": …, "removed": true}` and keeps the old line until a flush (a
  quarter of the base, or rent or buy). Every stable-layout ask (full-surface intake and
  jurisdiction, unsliced trim, decide, whole exit check) counts the carried ids in its labels
  (ADR-0033). Measured cause: 23 of 33 rebases were departures (#1380). Part of #677.
- 2026-10-25 — **Scenario manifest guardrails tightened (#1285)**: Offline validation now rejects missing or malformed Python entrypoint selectors and sibling cases that only differ by identity, scheduling metadata or identical fixture renames, with malformed step/predicate regression coverage. No model execution is introduced.
- 2026-10-25 — **Stochastic evidence review hardening (#1286)**: The pinned judge prompt requests all fields required by its strict verifier, and malformed case attempts now produce redacted, serializable BLOCKED/STALE audit evidence instead of crashing report generation. Targeted offline judge, vote, report and zero-network regressions pass; no new live release gate is enabled.
- 2026-10-25 — **#1284 cadence evidence works without optional `_lzma` or `_zlib`**: ZIP verification imports on slim Python builds lacking either codec, still rejects unavailable/corrupt compression as `BLOCKED`, and retains positive stored-ZIP and supported LZMA evidence tests. This is read-only hardening; no Weekly schedule, rollback ref, release gate or owner-policy decision changes.
- 2026-10-25 — **Imported release metric evidence is writer/reader compatible (#1287)**: the portable history writer refuses more than 1000 repeats, matching its reader; the full artifact envelope rejects private extra fields even when its digest is recomputed. Both findings were raised by OpenCode on PR #1432; release thresholds remain advisory.
- 2026-10-25 — **Portable regression histories reject rewritten malformed evidence (#1287)**: imported metric records now require the exact redacted schema, safe identifiers, bounded finite samples, and reproducible medians even if a record's untrusted digest was recomputed; zero-network negatives cover private fields and numerical forgery. This is not Actions origin attestation or approval to enable a release gate.
- 2026-10-25 — #1284: read-only Actions/Artifact provenance checks

  Added `scripts/ci_cadence_actions.py` and zero-network regression tests. The adapter
  reads authenticated Actions run, exact attempt, required `check / check`, `soak`,
  `live` jobs and their actual proof steps, then rechecks the attempt to reject
  concurrent reruns. Artifact validation requires a downloaded ZIP, current run
  attempt, exact SHA, non-expired API metadata and matching `sha256:` bytes; unsafe
  ZIP members and incomplete API responses are BLOCKED. It has **no tag writes,
  release decisions, live model calls, or workflow activation**.

  Read-only observed GitHub evidence (2026-10-25 UTC): Nightly run
  `40174288749`, attempt 1, completed successfully at `07:57:55Z` on
  `10ad066d721accc6cb83176aa9829069194b6807`; `check / check`, `soak` and
  `live` jobs and both real proof steps were successful. Downloaded ZIP SHA-256
  matched the Actions metadata for `soak-40174288749-1`
  (`b10dc9ab6becc70fabbaa4f8dfc281d03ed1cf8893cd5f84276d48aedf1de2f4`)
  and `live-40174288749-1`
  (`4050cece7c8464678730fc7739c76f36d11a6462e6cded1bb65a648074d19929`).
  The soak cassette's `synthetic` header was true. No artifact payload is committed.
  This is **Nightly evidence only**, not a Weekly PASS or a release audit.

  Focused offline tests run in an isolated workspace with a compatibility stub for
  the existing `scripts.ci_cadence` import; they are not a substitute for the
  repository-wide `make check` and CI verification on the PR's exact HEAD.

  Remaining: authenticated production caller and retained report artifact, weekly
  full automated lane, rollback tag + monotone pointer, Tuesday SHA/pins freeze,
  #1288 platform/manual proof and #527 release PR binding. #1283 owner policy
  remains unapproved; do not change release behavior. Part of #1284.
- 2026-10-25 — Fail-closed cadence artifact ZIP evidence (#1284)

  The read-only `scripts/ci_cadence_actions.py` verifier now rejects empty-evidence ZIPs, unsafe Windows drive/UNC/ADS paths, path aliases and duplicate members (including slash and case variants). ZIP decoding failures (including corrupt LZMA streams) are normalized to a structured `BLOCKED` decision instead of aborting the evidence collector; valid LZMA evidence remains readable.

  Synthetic, offline regression cases exercise malformed/zero-byte archives, Windows paths, duplicate members, ZIP reader exceptions, and valid non-empty nested proof. Existing Nightly check/soak/live and release workflows, tag writes, candidate selection and Gate Queue remain unchanged. This validator authenticates ZIP provenance and bytes, **not** Weekly or release policy; #1283 owner approval and #1288 genuine platform/manual evidence remain required before any new stable-release gate can be enabled.

  Use cases: not needed because this is a read-only CI evidence trust-boundary fix with no product capability change.
- 2026-10-25 — **#1284 report-only cadence proofs reject malformed evidence**: boolean GitHub run identities, absent native-GUI requirements, and non-mapping matrix/sign-off records block safely; equivalent UTC candidate cutoffs hash identically. Release gates remain unchanged pending #1283.
- 2026-10-25 — **Feature regression declarations inspect all GitHub closing sources (#1292)**: PR title, body and complete commit messages now contribute to the `type/feature` issue-label lookup and scenario coverage/maintainer-waiver rule. A protected #1370 close is still an unconditional hard error, including local title checks. Padded `<reason>`/TODO waivers are rejected. Local `--from-gh` now explicitly warns about incomplete commit/issue/approval evidence (and fails closed in future enforce mode), rather than certifying a partial view. The feature rule stays report-only until #1283 D2; no new live-model calls or release gates. Strict offline tests cover commit-only feature closes, Part of exemptions, waiver approval, placeholders and reservoir protection. Full `make check` and exact-HEAD CI are pending; this status does not claim either has passed.
- 2026-10-25 — **Feature-closing PR scenario hygiene (#1292)**: The PR rules now distinguish `Closes` from `Part of`, check `type/feature` issue labels through read-only API metadata, require a current-HEAD maintainer approval for a concrete `Use cases: not needed, because` waiver, reject untouched TODO/duplicate declarations, and report unreasoned case retirement. The feature policy is **report-only** pending #1283 D2. The permanent regression index #1370 has a separate always-failing closing-keyword guard. The existing `make check` scenario schema/floor validation remains unchanged; no live-model PR calls or new release gate are introduced.
- 2026-10-25 — **GUI browser driver prototype (#1293)**: An unmerged, report-only Playwright driver supports strict accessible-name click/fill/expect, English and Simplified Chinese labels, isolated fake server launch/cleanup with sanitized environment, loopback-only navigation and direct no-proxy/no-redirect owner API assertions, ledger-baseline evidence with strict ordered cursors, bounded settle, and failure artifacts. Its pure validation runs without Chromium in PR checks. Real /app/ E2E, locked browser provisioning, nightly/weekly orchestration and the owner-approved release policy remain outstanding; no gate changed.
- 2026-10-25 — **JiuwenSwarm A2A shape re-asks share one time budget (#807)**: the second
  physical SendMessage must be admitted against remaining monotonic wall time and the caller's
  original deadline, or refused before egress; offline tests cover expiry and valid repairs.
- 2026-10-25 — **An AI relevance verdict stands for what its run read (#1420)**: the checkpoint
  is the producing review run's start, not the review's submission, and the reviewer sees each
  linked Issue's labels, milestone and assignees; a re-check request counts only once a review
  run started after it; an `unknown` verdict neither attests nor hides an earlier `stale` one.
  Ports `63a0356d`, which never reached `main` (#1027).
- 2026-10-25 — **A binary-only PR gets an OpenCode verdict (#1419)**: a PR whose files are all binary, pure renames or mode changes (such as a PDF deck in `docs/vision/`) is reviewed on its title, description and file list, so its review carries a verdict line and a relevance marker and `merge-gate` can turn green. Before this it stayed pending with nothing to push (#1383). A PR with text left out for size still gets no verdict. tweakie and GameSwarm use the same deployed `review-pr`.
- 2026-10-25 — **Stochastic evidence audits are fail-closed (#1286)**: offline reports recheck
  each case and scenario vote against pinned attempts, judge prompts have independent versions,
  numeric overflows and arbitrary failure reasons cannot become successful or leaking evidence,
  and all reported hard-invariant failures remain visible. No live release gate is activated.
- 2026-10-25 — **Mission capabilities explain persistent task artifacts**: Commander receives the current roster as the authority on execution capabilities, including that returned workspace files are copied into PPMA's persistent artifact store before cleanup. Creating an artifact requires neither a file-writing connector nor access to an owner's folder; historical capability failures do not override the current roster. Arbitrary owner-folder writes remain a separate capability.
- 2026-10-25 — **Completed task artifacts are discoverable in inbox replies (#1388)**:
  Request-box answers receive space-scoped committed artifact references and availability;
  the feed offers authenticated downloads after temporary workspace cleanup. Missing or
  unfinished results are not offered as completed files, and file-location questions are
  framed as reads rather than new generation requests.
- 2026-10-25 — **A count of asks is not a count of answers (#773)**: the first line of the *What
  PPMA did* card said `Since PPMA started: N replies answered.`, and the 简体中文 said
  `自本次启动以来，已回答 N 条。`, but `N` is `RoutingCounts.asks` — the count
  `switch_stats.record` makes for every ask the router handled, including the ones it files as a
  failure in the same call. With one answer and one ask that got no answer, the card said "2
  replies answered" and, one line below, "1 got no answer from either engine": two sentences about
  the same two asks that cannot both be true, and the fixture for a single failed ask already
  rendered both. The sentence was ungrammatical at one as well (`1 replies answered`), which the
  suite pinned verbatim. The line now says `N went through routing` (`路由处理了 N 条`): `N` is
  `answered_local + answered_api + failed`, the set every "of them" below refers to, and count
  before verb is true and grammatical at every `n`. §16's paragraph now says the same and spells
  out that sum, instead of glossing the skip counter as "answered without asking it at all", and
  it speaks of a routed ask rather than a routed reply where the card is shown. Tests pin two asks
  with one answer, a single answered ask, and a single unanswered one, and assert that no line of
  an unanswered ask says "answered".
- 2026-10-25 — **A routing filter is not a failure, and the card no longer calls it one (#773)**:
  the *What PPMA did* line built every recorded reason into `Last failure: …`, but four of the nine
  reasons are step-2 filters — the local model was never asked — and three of them had no words at
  all, so an owner read `Last failure: text-dropped.` (`no-media` and `too-slow` likewise), an
  English machine name inside a Chinese interface. The sentence was also false about what happened:
  a filter is recorded only when the API answered, with no attempt made on the local model and
  nothing failed — the case routing's own test pins when it asserts `last_reason == "text-dropped"`
  after a successful API answer. The vocabulary now follows §16's two buckets: the five transport
  failures keep `Last failure: …`, the four filters say `The local model was not asked: …` in
  sentences of their own, all four are translated, and a name this build cannot read is reported as
  `Unknown routing reason: …` instead of being guessed into either bucket. A new test holds the two
  maps against `SwitchReason` itself, so a tenth reason fails the gate rather than reaching the card
  as a machine name; `record`, `reasons` and `last_reason` no longer describe every reason as a
  failure, and §16's paragraph on the card says which sentence each kind gets and why.
- 2026-10-25 — **A frozen date in the suite no longer expires the day after (#773)**: the shadow
  pair tests draw every pair at one fixed moment, `NOW = 2026-10-24T09:00Z`, and built their
  stores with `ShadowPairs()`, whose clock is the wall clock and whose time-to-live is a day. So
  from 2026-10-25T09:00Z every pair a test offered was older than the window before anything read
  it, and 27 of that file's 38 tests went red on every run: a tree whose full gate had been green
  minutes earlier, with no product change between the two, and 7194 tests collected either way.
  The file now builds its stores through `_store()`, which reads the same frozen `NOW` unless a
  test passes the `Clock` it moves by hand, so the frozen dates cannot age out while the
  time-to-live is still tested by the tests that move the clock. Nothing under `src/ppma`
  changed: the store's default clock and its day are the product's, and only the fixture was
  reading the wrong one.
- 2026-10-25 — **An ask the adapter would show as a note is not answered by the local engine
  (#773)**: the window check prices what the adapter sends, and past `TEXT_BUDGET` that is a note
  rather than the file — so the ask looked *cheap* where an oversized one looks large, passed every
  window, and the engine answered a question about a file it had never been given. Unlike `too-large`
  nothing caught it, because the note is what made it look affordable. Measured on 2026-10-25
  (Ollama 0.32.4, `llama3.2:3b`, `converse.reply`, strictness 0, one `text/plain` attachment with a
  sentinel at the end): a 4 KiB file was priced 1 050 tokens, rendered 4 242 characters and answered
  with the sentinel; a 256 KiB one was refused by the window as `too-large`; a 1 MiB one priced **45
  tokens**, was rendered as 220 characters carrying none of the file, and the local engine answered
  `The file says "more text than this agent takes in one question" due to…` — quoting the note back
  as the file's content. That note is 19 tokens where the file was 65 540, so the hole was the
  window check's own blind spot rather than a missing price. `text-dropped` is now the fourth step-2
  filter: `_drops_text` calls `_within_text_budget` itself — the function the adapter calls, so the
  rule is read rather than restated, and a change to the budget is never a change this check cannot
  see — and compares the attachment bytes the adapter keeps with the ones the ask carries. A file it
  finds replaced is not sent to the local engine at all: the middle tier answers with the attachment
  whole, the reason is recorded apart from `too-large` and `no-media` so the counts say which limit
  was hit, the shadow sampler counts `text-dropped` instead of half-comparing, and with no API peer
  the local target stays, because an answer with a caveat beats no answer. What this buys is stated
  narrowly: the local engine is never the one asked a question it cannot see. It is not a claim that
  the API reads the file — an API leg sharing the adapter shows the same note — so raising the budget
  is a separate decision, and a text attachment named by a `uri` is still not read by the router,
  which resolves nothing and therefore refuses nothing on a guess.
- 2026-10-25 — **A picture the ask carries is weighed in the window check (#773)**: the router held
  an ask against the room an engine leaves by comparing that room with the text estimate, and the
  estimate leaves attachments out on purpose, so an ask carrying pictures was passed on its text
  alone. Measured on 2026-10-25 (Ollama 0.32.4, `moondream:1.8b`, the daemon's 4096 window, the body
  `OpenAIAgent` builds): the same text alone priced 62 prompt tokens and one picture above it priced
  730 — at 11 022, 377 160 and 1 578 094 bytes alike, so the charge is per picture and is neither
  the file's size nor the picture's pixels — and two pictures priced 1 460. One picture is 36% of
  the 2050 that window leaves, so an ask carrying two pictures and 600 tokens of text passed the
  check at 600 against 2050 and arrived at 2060, which the engine cuts in the middle and answers
  anyway (§20 R13). The pictures are now added in the window comparison, so an ask the engine can
  really read is still asked locally and one it cannot goes to the API whole. The text estimate
  keeps its documented floor and is unchanged, which is why a text attachment is still not charged
  twice, and an ask with no picture is compared exactly as before. What stays open is that 730 is
  one model's encoder: a model that tiles a large picture into several crops charges more for the
  same file, so the constant is a floor for that model rather than for all of them.
- 2026-10-25 — **A reader who reaches the engine dial now hears what happens when that engine
  fails (#773)**: §20 A07 asks for a dial a screen reader can read, and the row was satisfied by
  the half a native control gives for free — the thumb announces its name and its value
  ("API first"). The sentence saying what the preference *does* sits in the `<p>` under the thumb
  and was bound to nothing, so it was reachable only by browsing the page around the control: tab
  to the dial and you heard which end it asks for, and never that a failure of that engine hands
  the ask to the other one. The thumb now carries `aria-describedby="engine-preference-help"` and
  the sentence's own `<span>` carries that id, so the description is read once when the control
  takes focus. A live region (`role="status"`) was rejected because it would read the whole
  sentence again on every arrow key, and folding the sentence into `aria-valuetext` because every
  value would become a paragraph; the description therefore carries the consequence alone, with
  the end's name left out where the value already speaks it.
  `test_a_reader_reaches_the_sentence_that_says_what_happens_when_the_engine_fails` holds the
  reference at both ends and follows it through a move, which also required the stub DOM to model
  `textContent` as the child-replacing assignment it is — stored as a plain field, the one thing a
  description must do, change with the value, was invisible.
- 2026-10-25 — **A refusal names the reading that withheld the model (#773)**: §8.5 line 210 lets
  a machine that is short of memory be offered the lightweight model and the API alone, and the
  chooser's list applies that rule alongside "does it fit" and "is there room on disk". The confirm
  step re-derived all three by hand, so it had a sentence for an unread volume and one for a short
  one and then `"{id} is not a candidate this machine can install"` for every remaining case —
  including a model the machine can hold and is only busy right now, and a machine whose memory
  could not be read at all. That second sentence is false in both: the model is a candidate, and
  nothing about it was measured. `catalog.withheld()` is now the one decision and returns which rule
  kept a candidate off the list; `recommend()` builds the list by asking it, `fits()` asks it and
  ignores the pressure answer, and the confirm step dispatches on the same code, so a refusal can no
  longer contradict the note under an empty list. Two sentences are new (tight memory, unread
  memory) and a machine too small for the model keeps the old one, which is true there and which the
  note explains: freeing space would not help it. Checking the order turned up a live contradiction:
  on a 3 GB machine with an unreadable volume the old code blamed the volume while its own note gave
  the memory as the reason.
- 2026-10-25 — **A replayed take re-decides the route, and a take has one dial (#773)**:
  record/replay is kept per engine leg (§17), and the legs are why a local answer cannot be served
  to the API leg. Whether the router also runs again on replay was never pinned at the composition
  root: the tests that put the router outside two hand-built tapes covered a composition `build()`
  does not build, and the handoff's finding A01 read the cassette as sitting outside the router
  and short-circuiting it. It does not. `TallyAgent` only *reports* the cassette — it counts hits
  and misses and never looks one up — so `build()`'s replay chain is a router over two taped legs:
  with the dial at 0 the local answer is recorded, and the same file replayed at 100 asks the API
  leg, finds no record of its own, raises `ReplayMiss` naming that leg's key, and reaches no
  engine at all; replaying again at 0 from that same file still answers `replay:local`. A new
  composition-root test pins exactly that pair, and it fails if the dial is pinned to one end, so
  the miss is the route and not an empty tape. The other half of the same fact is worse and is now
  written down where it belongs: the two per-leg namespaces exist only while the router runs,
  because §17.1 keeps feature-off on the legacy plain key, so an install with routing off that
  re-points its main slot still finds the previous engine's recording. That residue is finding
  A01's real content, and it stays until the owner versions the plain key for every agent on the
  system.
- 2026-10-25 — **The card said what routing did, never how long it took (#773)**: §16 asks the
  diagnostics to tell the reply's own latency, and the build had none to show. The card
  counted asks, answers, skips, switches and failures and said why the last failure happened, but
  not one of those numbers is a duration, so an owner reading "0 got no answer from either engine"
  could not tell a reply that came back in 400 ms from one that spent the whole 30 s bound. Three
  things looked like latency and were not: `dial.latency_local_first` and `latency_api_first` are
  forecasts a score is computed from, never observations; `latency.LocalSpans` measures the local
  leg only, and only for the B12 `too-slow` filter, so its p95 never left `local_router`; and
  `RoutingCounts.last_at` is one timestamp, which says when the last ask ended and nothing about
  what it cost. `switch_stats.record` now takes `latency_ms`, `ask` fills it at all three record
  sites from the same clock reading the interactive bound is set from — so the number is
  comparable to the bound rather than to another stopwatch — and the card ends with *the last
  ask took n s*. It is measured around the whole reply, both legs and any switch, from the
  router's first send to the answer or the last failure: the step-2 filters that ran before it
  and the shadow comparison offered after the answer are outside it, because the owner waited for
  neither, and the engine's own queueing is inside it, so it is not a model time and not a time to
  first token. Seconds with one decimal, because whole milliseconds are unreadable on a card and
  whole seconds would render a fast local reply as "0 s". `None` before the first routed ask, and
  an ask whose time was not measured clears the field rather than leaving an older duration beside
  a newer `last_at`. Tests pin the one-leg case at 2500 ms, a switch at 4500 ms, a failure at
  2000 ms, the §13 point 7 promotion at 4000 ms, and that no duration is reported when none was
  measured. Still missing, and named as such: the *estimated* cost §16 pairs with the actual one,
  which needs the price version (§20 B14), and any real-hardware reading of the 30 s bound.
- 2026-10-25 — **A shadow sample says the rate it was drawn at (#773)**: §18.3 asks the report to
  carry the sampling ratio beside the share, and §20 H09 asks it not to pass a sample of the hard
  asks off as a share of all traffic. Every pair already carried the rate the sampler answered at
  the draw and the window it answered in; nothing published either. `GET
  /_local/routing/diagnostics` now reports, per profile, `draw_rates` — one `(rate, window, count)`
  per rate that row was actually drawn under, highest first, warmup and steady kept apart because
  a warmup rate and a steady rate are two stages of one sampler — and `unrated`, the cases whose
  own record cannot state a rate at all (a zero chance, or above one), counted rather than
  dropped so a sample cannot lose the pairs it cannot explain. The share is *not* scaled by the
  rate: weighting a sample by its draw chance would turn it into an estimate of traffic from a
  sample that only holds the asks the API answered first, which is the extrapolation §18.3's last
  paragraph refuses, and no rate can put back the easy asks nobody sampled. A share of traffic
  quality therefore still needs a local-first audit sample, which this build does not take; the
  report now says what the numbers came from instead of leaving a reader to assume it.
- 2026-10-25 — **A skipped local model is not a switch after a failure (#773)**: the *What
  PPMA did* line said `N switched to the other engine`, and the 简体中文 said
  `有 N 条在失败后改用了另一个模型` — after a failure — although four of the nine reasons are
  step-2 filters: the local leg is dropped from the order before anything is sent, so nothing was
  tried and nothing failed. The counters asserted the same falsehood in three docstrings
  (`switched` was "answered by the second target after the first one failed", `SwitchReason` "why
  the engine that was tried first did not answer", and the module header "why the first failed").
  Worse, the record could not say how often it happened: when a filter drops the local leg and the
  API then fails, the failure is what `reasons` records, so no sum over that counter can recover
  the filter before it. `RoutingCounts.not_asked` is now counted where the filter is known —
  `dropped is not None` at the record site — and on either outcome, because "the local model was
  not asked" is true whether the API answered or nobody did. The card gives it a sentence of its
  own (`The local model was not asked for N of them`, `其中 N 条没有交给本地模型`), the Chinese no
  longer claims a failure, and the three docstrings now describe `switched` as "the reply came
  from the other engine" rather than as a count of breakage. Tests pin a filter the API answered
  (1 skipped, 1 switched), a filter followed by a failed API (1 skipped, 1 failed, only `timeout`
  in `reasons`), and an ordinary local failure (0 skipped); the privacy list keeps the new field a
  count; §16's card paragraph says why the skip needs a counter of its own.
- 2026-10-25 — **A text file the ask carries is weighed in the window check (#773)**: the router
  held an ask against the room an engine leaves by comparing that room with the text estimate, and
  the estimate leaves attachments out on purpose — its docstring argues that "a byte count divided
  by four would be a number about nothing", which holds for a picture and never held for a text
  file, whose content is characters. So a text attachment was the one thing the estimate could have
  read and did not: it is rendered inline by `render_body`, up to `_within_text_budget`'s 256 KiB,
  and the window check charged it nothing. Measured on 2026-10-25 (Ollama 0.32.4, `llama3.2:3b`, the
  served 4096 window, the body `OpenAIAgent` builds, read from `usage.prompt_tokens`): an ask
  carrying a text file of 2 000, 4 000 and 6 000 characters priced 23 tokens by the estimate — the
  same 23 every time, the file moved it not at all — and 495, 922 and 1 348 by the engine; at
  262 144 characters, exactly the budget, it still priced 23 and arrived as 262 280 characters,
  which the engine evaluated to 2050 and cut, then answered as if the rest had been read. That is
  32 times the largest ask it was measured to read whole, so a text file was the widest hole of this
  kind left in the check. Text files are now priced by `_inline_text_tokens` — the same
  `_text_tokens` the prompt text is charged, applied to the bytes `_within_text_budget` actually
  leaves shown, so the note that replaces an over-budget file is priced as the note and a text
  attachment shown as a `uri` costs nothing — and the check compares the sum of the three charges
  (`_ask_tokens`). The charge is added, not a refusal: a text file the room really holds is still
  read locally, the text estimate keeps its documented floor unchanged, and an ask with no
  attachment is compared exactly as before. What stays open: past `TEXT_BUDGET` the adapter sends a
  note in place of the file, so the engine is asked about a file it was never given — a real
  failure, but a different one, and this check is not what fixes it; and the price is still an
  estimate rather than a tokenizer (open check 12), so a text shape it underprices is
  under-priced here too.
- 2026-10-25 — **The slow leg was one model's, not the local leg's (#773)**: the B12 filter kept
  every local send in a single window with no engine named on it, so a model that had been slow
  went on deciding for the model that replaced it. Measured before the fix: with the filter
  tripped by five 40-second sends to `qwen3:4b`, further asks left the window frozen (no local
  send happens while the filter holds, so nothing ages out), and after the owner swapped to
  `qwen3:0.6b` the local leg was still never asked. That is the mistake §20 E04 names — an old
  profile lapses and does not inherit another model's score — in the one place that had no
  identity to check; §18.3 refuses the same inheritance for pairs. `LocalSpans` now carries the
  `EngineIdentity` its samples were measured on, and `retarget` empties the window when that
  identity changes, returns whether anything was cleared, and also clears a window that held
  samples belonging to no named engine, since a duration nobody can attribute is not evidence
  about the engine asking now. `LocalRouterAgent.ask` retargets right after `_order`, once
  routing has committed to two engines, so the feature-off and non-interactive paths keep
  returning exactly where they did. The identity is the one the shadow sampler already uses
  (provider, model, catalog digest), and the serving runtime's build is part of it, because
  §20 E04 lists runtime beside model and quantization: a rebuilt tag under the same name, or the
  same weights under an upgraded runtime, is another engine. Nine unit tests pin `retarget`
  (adopting, swapping, staying, rebuilding, swapping back, unattributed samples, an empty window
  that loses nothing, a runtime upgrade, a build that was never named) and four pin the router: a
  swapped-in model is asked, an upgraded runtime is asked, the window is kept while the engine is
  the same, and a tripped window is not aged by the asks it filters. The spec's B12 paragraph says
  the window is one engine's.
- 2026-10-25 — **A window is not the room the engine leaves a prompt (#773)**: the local router held
  an ask against the window the daemon said it had loaded, which is not the number that engine
  enforces — measured on 2026-10-25 with `qwen3:0.6b`, `qwen2.5:3b` and `llama3.2:3b`, a 4096 window
  evaluated 2050 prompt tokens and an 8192 window 4098, cutting everything above to half plus two
  and answering the remainder as if nothing had been lost. The install now measures that room with
  one synthetic prompt far larger than the window and records it beside `window_measured`, and the
  router holds the ask against the room, so a prompt the engine would have halved goes to the API
  whole instead (§20 R13, no trimming and no dropped label). The probe carries no `num_ctx` on
  purpose: a window asked for by the probe is a window PPMA created for its own measurement, and
  what the router needs is the room a real ask gets — measured, a daemon reloads at its own default
  when the next ask carries no options anyway, which is why `/api/ps` alone could not answer this.
  The cost is real: on a daemon at its 4K default, an ask between 2050 and 4096 tokens now goes to
  the API rather than being cut, and the room rises with the window, so pinning `num_ctx` when PPMA
  starts the runtime is what makes the local leg handle bigger asks — still open. A room is a fact
  about one load: an owner who restarts the daemon with a different `OLLAMA_CONTEXT_LENGTH` leaves a
  stale number, which the view bounds by the window it has established rather than trusting alone.
- 2026-10-25 — **An old preference crosses the wire twice, and comes back cleared (#773)**: round
  120 rendered the card's migration note from a fabricated `migration_required` flag and recorded
  that no test produced that flag through the server's own migration. That joint is now closed
  end-to-end. A hand-written settings file saves the dial at 0 under `strict-two-end-v0` — a policy
  whose ends forbade one target — and switched on, which is exactly the configuration that must not
  be reinterpreted silently. `GET /_local/routing` then serves `migration_required: true` with
  `legacy_policy_version`, `settings.enabled` held at false so the load cannot widen what leaves the
  machine, and the dial position kept at 0 for the owner to look at. That served body, verbatim, is
  handed to the real `local.js` under `node`; the note and its button appear, and the button emits
  `{}`. Posting that exact body back to `PUT /_local/routing` returns 200, rewrites
  `policy_version` to today's on disk, and leaves a fresh `EngineManager` reporting no migration —
  so the next start does not ask again. Re-rendering the answer the server now gives shows no note
  and no button: gone because the state went, not because the card hid it. Four mutations carry the
  tests: serving the flag as always-false, letting the old config switch routing on, hiding the
  note, and clearing the note without clearing the flag each fail with their own sentence.
- 2026-10-25 — **An unreadable volume is not reported as a full one (#773)**: §8.5 line 206 asks
  for the free space on the installed volume, and `_free_disk` answers `0` when `disk_usage`
  refuses — a volume that is not mounted, or one a sandbox denies. `fits()` reads that `0` as
  "nothing fits", which is the right refusal, because nothing is promised to fit a volume nobody
  read; but both sentences that carried it to the owner said the disk was full, sending them to
  look for room that may be there in plenty. `_may_offer`'s own docstring already held the rule
  these two sentences broke: an unreadable reading is never spent as a refusal. The sentinel now
  has its own sentence at each place the number reaches the owner — the candidate list says this
  system does not report the free space, and the install refusal says this build could not read
  the volume and so cannot say whether the download fits, instead of "0.0 GB is free, so free some
  space". Nothing is offered either way and no candidate starts fitting: only the reason changes,
  from a fact that is false to the one that is true. A volume read and merely short (one byte
  free) keeps the old sentence, and is tested to keep it, so the new branch cannot swallow the
  case it was carved out of.
- 2026-10-25 — **Tight memory is read, and narrows the offer to the light model (#773)**: §8.5
  line 206 asks the hardware probe for "current memory pressure" and it reported total memory and
  free disk only, so §20 B12's memory half had no reading to act on. The probe now reads it
  without a shell: on macOS the level the kernel keeps for itself, read through `libc` from
  `kern.memorystatus_vm_pressure_level` (1 normal, 2 and 4 tight), on Linux `MemAvailable` against
  the reserve line 208 names (`max(4 GiB, 25% of RAM)`), and `unknown` on any other platform —
  which withholds nothing, exactly as before the field existed. It is weather, not identity:
  `memory_pressure` sits outside `snapshot_id` beside free disk, because another app taking memory
  while the chooser is open must not read as "the machine changed". `recommend()` applies line 210
  to it — a machine short of memory is offered the lightweight model and the API, never a heavier
  tier that would thrash — while `fits()` still answers the pure hardware question, so a saved
  choice keeps being checked against the machine it was made on.
- 2026-10-25 — **The routing card asks only for what the server sends (#773)**: the
  engine-preference card is Python on one side and JavaScript on the other, and nothing compared
  them. `local.js` renders from `GET /_local/routing` and from the job the install endpoints
  return; the JavaScript tests render against a hand-written stub, and the Python tests assert the
  model, so a field renamed on either side would render `undefined` on the card and pass both
  suites — a blank cell, not a failure, which is the expensive kind because nothing tells the
  owner a sentence went missing. The key list is now taken from the consumer: `_reads` parses
  `local.js` for the properties it reads off `view`, `settings`, `local` and `job` (comments
  stripped first, and a floor under each alias so a refactor of the card that defeats the parse
  fails loudly instead of passing with nothing checked), and two tests hold the two halves of the
  seam. `test_the_payload_carries_every_key_the_card_reads` serves a composed app — one with
  `agent="configured"`, because the engine-settings router is mounted only where an engine is
  configured, which is also the only install that has this card — and asks for all 14 keys.
  `test_the_install_row_reads_only_fields_the_job_carries` asks `InstallJob` the same question for
  the other 10, since reaching a job over HTTP needs a downloader and no test here touches the
  network. Renaming `migration_required` in `RoutingView`, or teaching the card to read a field
  nobody serves, fails with the field named; all three were tried and put back.
- 2026-10-25 — **The card says why nothing answers, and how to keep an old preference
  (#773)**: the engine-preference card has two branches that say something to the owner and
  neither had ever been rendered. `view.api_ready === false` puts a line on the card explaining
  that no API engine is configured and PPMA cannot answer until one is saved — §16's connection
  state, on the one surface where the owner meets it; every test of this card passed
  `api_ready: true`, so the sentence had never been produced. `view.migration_required` puts a note
  saying the preference was saved by an older PPMA, read in today's meaning, plus the button that
  makes that reading durable; the field appeared in no test at all. Both are now driven under
  `node` with the stub DOM, and both are asked in both directions, because a hint shown on every
  card would satisfy the positive half alone and be wrong exactly where it matters — a working
  install being told it cannot answer. The migration button is pinned to save today's meaning and
  nothing else: an empty change, not the position the stale number happens to sit at. Three
  mutations show the tests are load-bearing — a hint that always shows, a hint that never shows,
  and a button sending `{strictness: 20}` (the stale number) instead of `{}` — each failing with its
  own sentence. All four strings already carry 简体中文 entries, so nothing is left in English.
- 2026-10-25 — **The install row reads the record the server sends (#773)**: #1427 bound the
  routing card's key list to the consumer — `local.js`'s reads are parsed and demanded of the
  payload — but the install row's ten keys were checked against `InstallJob`, the model those
  endpoints serialise, rather than against an answer. That is one assumption short of the claim:
  `response_model` filters what leaves the process, so an endpoint can serve a record the model
  fully carries with a field removed, and a model-level check would stay green while the row went
  blank. No downloader is needed to ask the real question: the install fixtures already walk a job
  to its settled state against a stand-in runtime, so the test now posts a candidate, keeps the 202
  that opens the job and the terminal record the poll lands on, and demands all ten keys of both —
  a key missing from the first would blank the row for exactly as long as the owner is watching the
  download. Adding `response_model_exclude={"probe_seconds"}` to the job route makes the new test
  fail with `{'probe_seconds'}` named while `InstallJob` still carries the field, which is the
  defect the model-level check could not see; teaching the card to read `job.eta_seconds` still
  fails it too.
- 2026-10-25 — **The page calls only routes this server serves (#773)**: the GUI's one door is
  `client.js`, and it degrades on purpose — `call` reads 404 and 405 as `Missing`, the area drops to
  its in-memory preview, and the owner keeps seeing stand-in data with a "not checked yet" label.
  That is correct for a backend that has not landed yet and silent for a rename: nothing in the
  repository compared the routes the page asks for against the routes this app serves. Something
  does now. The call sites are read out of the client by balanced-paren argument splitting, so a
  path built by `encodeURIComponent` or by a template constant is read rather than skipped; the
  `${...}` placeholders become wildcards the server's own `{param}` accepts; and the route table is
  walked through FastAPI's nested routers, because 0.143 mounts included routers instead of copying
  their routes onto the app. 73 distinct (method, path) calls are compared with the 92 routes of a
  composed app built the way the routing-card test builds it — `agent="configured"`, since the
  local router is mounted only when the engine manager exists. Three mutations prove the seam: a
  renamed server route reports `GET /_local/routing (served for PUT instead)`, a `PUT` turned into a
  `POST` reports the methods that do serve it, and a client path with no route reports itself. Two
  floors make a parse that stops seeing calls, or a walk that stops finding routers, fail instead of
  comparing two empty sets, and no browser is involved: this is a comparison of names.
- 2026-10-25 — **The window check prices a shape at what the engine charges it (#773)**: the local
  router's size estimate priced every ASCII character at a quarter of a token, which is right for
  prose and wrong for everything else — measured against the engine's own `prompt_tokens` on
  2026-10-25, punctuation-heavy text needed 1.61x that estimate, JSON 1.43x, tables and numbers
  2.59x, uuid-like ids 2.57x, emoji 2.26x, mixed CJK+ASCII 1.59x and base64-like blobs 2.97x, so the
  check passed asks the engine then cut. It now prices a dense text at about a token a character and
  an emoji at three, and leaves prose, Chinese and short strings exactly where they were, so the
  generous side of the estimate falls on the shapes that caused it rather than on every ask. A
  cut prompt is the failure §20 R13 exists to prevent and nothing downstream can see it, because the
  engine answers a truncated prompt confidently. The thresholds are fitted to the twenty shape
  measurements this branch has taken, so a shape with prose's statistics that the engine still
  charges more for would be missed; the real tokenizer remains open.
- 2026-10-26 — **JiuwenSwarm connection tests respect cold-start readiness (#807)**: saved and draft Test connection now poll the same-origin, pinned Agent Card only for transient startup failures, then spend the remaining shared 180-second deadline on one synthetic ask. Permanent endpoint/auth/protocol refusals fail immediately; background health remains a bounded non-generating GET. New regressions use fake agents and no network.
- 2026-10-26 — Report-only immutable Weekly checkpoint transaction (#1284)

  Add `scripts/ci_cadence_refs.py` as a **standalone, unconnected** GitHub REST
  create-only implementation for `weekly/YYYY-MM-DD` tags. #1283 approval is
  required as an explicit input and no scheduled/manual workflow calls this API.
  This cannot change `latest-weekly-pass`, a candidate, release selection, or
  existing `ppma-v*` tags. The only possible GitHub write when explicitly
  approved is one atomic POST to create a previously absent lightweight ref;
  it NEVER patches, deletes, force-updates or retries an uncertain write.

  Synthetic offline negatives cover a red/foreign proof, malformed date,
  duplicate events, an existing conflicting SHA, concurrent competing creation,
  uncertain response, malicious object shape and guaranteed zero-network tests.

  **No actual rollback tag has been created or authorized.** Real full Weekly
  proof, runner safety, monotone pointer updates, owner policy, platform/manual
  #1288 and release #527 audit remain pending.

  Use cases: not needed because this is disconnected CI safety infrastructure.
- 2026-10-26 — Read-only scheduled cadence provenance audit (#1284)

  A separate, scheduled/manual, *report-only* workflow now inspects a bounded
  window of authenticated Nightly runs, checks exact main SHA and check/soak/live
  job steps, downloads soak/live ZIPs, validates byte-level SHA-256 and safe members,
  and publishes a redacted run summary and JSON artifact. It drops bearer
  credentials on every artifact redirect and rejects insecure redirects. The\nrunner imports only from its fetched trusted script directory and passes its\nGitHub bearer token to curl via stdin rather than exposing it in argv. Offline
  tests cover negative/green evidence, missing/tampered archives, concurrent
  reruns and zero-network behavior. Each failing run is isolated so a broken\nnewest artifact cannot hide an older independently proved Nightly; the latest\nobserved run remains visible with a redacted reason.

  This is **not** the full Weekly lane: it performs no new scenarios or live
  model calls. It cannot create weekly rollback tags, advance pointers, freeze a
  Tuesday candidate, choose a release, publish a stable tag or alter Gate Queue.
  Policy #1283 and real matrix/manual acceptance #1288 remain outstanding. A
  Nightly audit PASS does not imply Weekly or release authorization.

  Use cases: not needed because this is a report-only CI evidence collector.

  The gate runner refuses new workflows until its exact main-only hook allowlist is
  installed on every relevant host. The allowlist is updated in the same PR;
  operators must redeploy the hook from merged main before trying this workflow
  (e.g. the established tools/ci/install-nightly-timers route). Until then a queued
  manual/scheduled audit may be refused; do not claim the real audit ran.
- 2026-10-26 — **Cross-run metric arithmetic rejects non-finite derived values (#1287)**: the offline comparator uses overflow-safe even-repeat medians and refuses non-finite deltas, percentages and MAD from finite extreme inputs. Four synthetic negative/boundary tests pin the behavior; history still requires trusted Actions provenance, and all release metric thresholds remain advisory pending #1283.
- 2026-10-26 — Stochastic judge evidence integrity (#1286)

  - Reject a forged `JudgeEvidence.passed` value (including a non-boolean string), malformed ambiguity, non-finite/non-float score, invalid SHA-256 digests, or a PASS claim that contradicts missing/forbidden facts or ambiguity.
  - Such records are `BLOCKED` (invalid judge evidence), never a stochastic PASS. A genuine hard invariant failure still takes precedence; the normal pinned judge verifier and offline successful votes are unchanged.
  - Added strict offline negative cases for malformed scores, digests, flags and contradictory fact lists. No model/network request, release policy, Nightly scheduling or runner configuration is changed.
  - This is only a partial #1286 hardening step; real authorized, capped nightly/weekly/biweekly case evidence and #1283/#1284/#988 dependencies remain outstanding.
- 2026-10-26 — #1293 synthetic GUI report on real Nightly

  Part of #1293. The previously manual `.github/workflows/gui-report.yml` is now
  reusable by `nightly.yml` once per authenticated real night, main ref only,
  after the existing duplicate-night guard. It runs Playwright/Chromium against
  fake-profile disposable PPMA servers, records both EN/ZH GUI controls and the
  case-bound screenshots/receipts, and uploads a 7-day artifact.

  **Evidence policy:** synthetic GUI is explicitly **report-only**. Failure,
  missing receipt, failed validation, or upload failure is summarized as
  `BLOCKED/FAIL`, not `PASS`. Only a complete synthetic run is described as
  `OBSERVED_PASS`; a Nightly soft-failure cannot weaken the existing
  `check/soak/live` release-tag guard. Manual GUI dispatch keeps hard failure.
  No network calls to a real model, no PR CI browser job.

  **Remaining work:** real `ppma-gate` first execution and inspected artifact on
  an actual Nightly SHA; live-profile configure model → Test Connection → request
  box → answer/feed completion, Settings all-controls weekly coverage and
  reliable control effects, Windows/Electron manual sign-off (#1288). Keep #1293
  open until those evidence-backed checks pass. This change does not close #1284:
  its Weekly full run and owner-authorized rollback checkpoint are separate.

  2026-10-26 follow-up: merged current main after #1527 was accepted, retaining
  its canonical GUI worker and both exact-SHA/zero-call receipts. The report-only
  job now has a 90-minute cap (artifact headroom) and uses the uv-managed Python
  for receipt verification. F1 High is addressed by integrating merged #1527;
  F2/F3 Medium have inline `待处理` replies. Real trusted Chromium artifacts
  and release-independent Nightly observation are still pending.
- 2026-10-26 — **Every HTTP status has its own error code; a bad stream cursor is refused
  (#1481, #1482)**: `ErrorResponse.error` is now `conflict` (409), `payload_too_large` (413),
  `unsupported_media_type` (415), `unavailable` (503), `timeout` (504), `method_not_allowed` (405)
  and `bad_request` (400, other 4xx) / `internal_error` (500, other 5xx), on contract routes and
  `/_local` alike, where these used to say `validation_error`. A non-integer `Last-Event-ID` on
  `/v0/spaces/{space}/stream` is 422 `validation_error` naming the header instead of replaying the
  whole stream from 0 (docs/contract.md §8; conformance pins it).
- 2026-10-26 — **What is now true (#137)**: the README has an Apps section — the six connectors
  PPMA ships today (Gmail, Google Calendar, Outlook Calendar & To Do, EventKit, Git & GitHub,
  Obsidian), what each one reads and may change and how it runs, and the apps tracked as issues
  (Feishu/Lark, Slack, WeChat, QQ Mail, 163 Mail, Anki, Zotero). Until now "what is connected" had
  to be pieced together from `connectors/` and the issue list.
- 2026-10-26 — **Authenticated cross-run metric comparison is runnable in one read-only command (#1287)**: `scripts/ci_regression_evidence.py` imports selected SHA/attempt/digest-verified main Nightly Actions metric artifacts into an isolated fresh history, compares one candidate case against up to five earlier comparable three-repeat runs, and reports provenance or NO_BASELINE/BLOCKED without making model calls or changing release gates. Offline fake-Actions positives and tamper/duplicate negatives are included. Real scenario-produced artifacts, physical E2E and owner-approved #1283 policy remain outstanding; this is not live acceptance evidence.
- 2026-10-26 — **#1287 authenticated comparison output integrity (PR #1467)**: Each verified Actions source now exposes case-specific eligibility, completion time, candidate/baseline role and the comparator's exact selected baseline rank; Markdown includes the same source IDs, SHAs and ZIP digests. The CLI pre-renders JSON/Markdown and rolls back newly created outputs on rendering/publication failure, but preserves fully committed files if only the optional stdout echo fails (exit 2, bounded diagnostic), with strict zero-network negative tests. No real Nightly three-repeat `run.json`, five-run production baseline, physical CPU/RSS E2E or owner-approved #1283 policy is claimed. Release metric policy remains ADVISORY; #1287 stays open.
- 2026-10-26 — **#1287 PR #1467 buffered stdout failure contract (OpenCode F5)**: stdout is now explicitly flushed before returning success, and both delayed broken-pipe and closed-stream failures produce bounded exit 2 without deleting already committed JSON/Markdown. Added two parameterized zero-network negatives. Real three-repeat scenario `run.json`, five authenticated comparable main Nightlies, long-session CPU/RSS, #1288 physical E2E, and #1283 approval remain outstanding; no release-gate change.
- 2026-10-26 — **The board keeps a day-by-day history of its own (#1468)**: a collection only reads the window it pages back, so until now the calendar knew nothing older and the Issue/PR trend cards had no series at all. `dashboard/gsb/daily_history.py` now keeps a local store (`dashboard/.cache/history.json`, ignored by git and re-creatable): per local day, per lane, per outcome run counts — written only from a read that saw every run newer than that day's start, and replaced rather than added to, so a rerun is never counted twice — plus one row per pull request and issue with its created, closed and merged days. `dashboard/gsb/history_sync.py` fills it: a collection walks back only until it reaches the stored frontier (a page or two of runs on this repository), and `make dashboard-backfill` walks the whole list once — at least 400 pages of 100 for the 40,000 runs the repository holds. Days the collection did not re-read are drawn from the stored counts as proportional blocks with no run links, the Issue/PR trend cards read the stored item rows (in the board's UTC+8 days, not upstream's UTC ones), and a day is hatched only when neither a run nor a stored count exists. A failed page is no longer mistaken for the end of a list: transient errors are retried and a partial read says where it stopped, exits non-zero, and leaves the store resumable from that day. A first read that stopped above the displayed window's start keeps walking down to it on the next collection, and the history counts as complete — for the backfilled flag and the backfill's exit code — only when the pull-request and issue lists finished too, since those are the trend cards' series. `dashboard/tests` grows to 232.
- 2026-10-26 — **Build versions fail closed at their edges (#1269)**: the installer now says
  why a rolling install fell back to the `pyproject.toml` floor (`+unknown`) instead of recording
  it silently, and reads that floor only from `[project]`. The release job reads the floor the
  same way, refuses a compare list shorter than the API's `ahead_by` rather than writing a short
  `devN` into the release notes, and keeps nightly patch tags out of the stable base. Offline
  regressions cover the warning, the scoped floor, the truncated comparison and the stable-base
  rule; no release gate or tag was changed.
- 2026-10-26 — **Nightly observation fails closed on incomplete evidence (#1284)**: the report-only cadence audit no longer reports the newest Nightly as PASS when its authenticated soak/live artifact download, validation or final rerun check is incomplete. The latest run retains its SHA/attempt and a redacted BLOCKED reason while independently proven older runs remain inspectable; the workflow summary shows safe reasons for blocked observations. No Weekly or stable-release gate is enabled. OpenCode #1437 Medium F6/F7 are addressed in offline negative tests; owner policy #1283 remains pending.
- 2026-10-26 — #1284 Nightly evidence identity revalidation

  ## Scope

  Harden the existing read-only cadence evidence path. The Actions run identity
  checked before collecting jobs/artifact ZIP bytes must be checked again at
  each final server refresh. A green conclusion and unchanged attempt number
  are insufficient if `id`, `head_sha`, `head_branch`, `path`, or `event`
  no longer matches the originally authenticated main Nightly.

  The shared `_completed_nightly_identity` predicate is used by
  `nightly_from_actions`, `artifact_from_actions`, and the final audit
  refresh. All mismatches return BLOCKED; the audit never promotes or tags.

  ## Regression evidence

  Added synthetic strict socket-disabled negatives for the five identity
  fields at each race boundary (Nightly job receipt, Artifact ZIP check,
  and final complete-audit refresh). Previous attempts, failed ZIPs, and
  mismatched sources must remain non-authorizing.

  Focused tests: `python3 -m pytest -q tests/ci/test_ci_cadence_actions.py
  tests/ci/test_ci_cadence_audit.py`.

  Only actual exact-HEAD CI/check may establish a complete remote `make check`
  result. This document does not claim a real Weekly PASS.

  ## Release boundary

  `#1283` owner policy is pending and `#1288` real GUI/manual matrix
  acceptance is unfinished. No weekly checkpoint ref, mutable pointer, frozen
  Tuesday manifest, release PR, stable tag, gate or workflow trigger is changed.
  #1284 remains OPEN; existing #527 and Gate Queue remain authoritative.
- 2026-10-26 — **Candidate freeze cannot silently change its pinned environment (#1284)**: the disconnected, report-only Tuesday freeze planner now requires the previously frozen manifest digest alongside an existing candidate SHA; identical SHA with changed backend/fixture/judge pins or cutoff is BLOCKED, as are missing/orphaned old digests. Strict offline negatives cover retry idempotency and zero network. This does not write refs, approve #1283, run Weekly, or change #527 release authorization.
- 2026-10-26 — **Cadence audit keeps malformed newest Nightly observations BLOCKED (#1284)**: the
  read-only Actions listing no longer silently drops a malformed newest record and reports an
  older green run as latest; strict offline negatives cover malformed newest and only-run entries.
  No Weekly or stable-release gate, tag, or policy decision changes.
- 2026-10-26 — Fail-closed malformed cadence proof inputs (#1284)

  ## Boundary

  This change only hardens the disconnected report-only predicates in
  `scripts/ci_cadence.py`, which do not call models, GitHub or releases.
  Malformed external receipts, Nightly lists, decision objects, candidate pin
  manifests and required matrix row containers now yield **BLOCKED**, rather
  than raising shape/type exceptions. Unexpected unhashable mandatory-step
  states (e.g. JSON arrays) are also BLOCKED, not interpreted as PASS.

  A malformed Nightly entry blocks the *whole* proposed receipt set instead of
  quietly filtering it out and selecting an older success. No successful older
  receipt can override a corrupt latest observation.

  The corresponding `tests/ci/test_ci_cadence.py` regressions use strictly
  synthetic data and `socket.socket.connect` denial; no external requests,
  real model calls or release actions. The existing valid synthetic positive
  cases are preserved. A PASS from a disconnected predicate is **not**
  evidence of an actual Weekly/biweekly run.

  ## Verification and authorization

  Focused test command:
  `python3 -m pytest -q tests/ci/test_ci_cadence.py`

  The repository's full `make check`, PR Hygiene, OpenCode Review,
  `merge-gate` and Gate Queue must be verified on the exact pushed HEAD.
  Do not claim them as passed before completion or merge by hand.

  Issue #1283 still lacks owner approval and #1288 still lacks a real
  physical matrix and manual approval. This patch does not enable Weekly
  automation, create/advance `weekly/*` or `latest-weekly-pass`, freeze a
  real Tuesday candidate, or alter #527's release decisions. Keep #1284 OPEN.
- 2026-10-26 — **Cadence release authorization remains strictly typed (#1284)**: report-only Tuesday candidate and biweekly release evidence decisions now require the literal boolean `True` for owner-policy approval; truthy strings, numbers and other malformed values remain BLOCKED. Nightly Actions final run identity refresh also rejects boolean or floating-point attempt IDs, even when they compare equal to an integer. Strict offline synthetic no-network negatives cover both boundaries. No release gate, workflow, tag, pointer, or owner decision was changed.
- 2026-10-26 — **The three-cadence policy is in the ADR, with a promotion matrix (#1283)**: the
  owner's D1–D11 decisions of 2026-10-26 are now recorded in ADR-0021 Amendment 16 and in
  `docs/specs/regression-scenarios.md` §13.1 adds the auditable matrix mapping each cadence's
  PASS/FAIL/BLOCKED/STALE evidence on one exact SHA to the tag or action it allows: nightly
  `X.Y.(Z+1)`, weekly `weekly-YYYY-MM-DD`, and the biweekly's checkpoint plus a release only
  through the existing release PR and `merge-gate`. Amendment 16 also states what the policy
  changes in Amendment 4:
  the release-week candidate is the Tuesday freeze rather than the newest green merge, a required
  Windows sign-off is added for the manual rows, checkpoints and freeze records never repoint,
  and a post-cutoff fix is a new SHA with a fresh proof. AGENTS.md §11 names the policy. No
  weekly or biweekly workflow, gate, checkpoint or tag exists yet; #1284 builds the state machine
  and the report-only slice still authorizes nothing. The offline negatives are the existing
  cadence, runner and vote tests; judge-vote and performance cases arrive with #1286 and #1287.
- 2026-10-26 — **The conformance suite covers write scope, token rotation and the ingress rules (#1483)**: new black-box tests check the write-scope routes (report, pin, 404, the 500-target and id limits; only the app reports, only the owner pins), token rotation (the old token works right after a rotation and `previous_valid_until` is five minutes on; `revoke_previous` gives 401 at once; the expiry itself is not waited out), 403 for `files` and `inbox`, manifest validation (reserved ids, duplicates, `ui_commands`, a holding tool with `effect: none`, the unknown-effect fallback), `command.outcome`'s `modified_args` and `dismissed` rules, `user.foo`, 101-message and mixed bad batches, an id repeated inside one batch, the envelope rules, and the owner token on `/messages` and `/stream`.
- 2026-10-26 — **The twelve D9 hard invariants exist as pure functions (#1490)**: `tests/scenarios/invariants.py` checks one case run's `Observation` for `events_decided`, `calibrated_only`, `no_stale_issue`, `provenance_complete`, `answered_once`, `ask_discipline`, `no_premature_claim`, `unplaced_guard`, `holding_guard`, `readonly_guard`, `no_secrets` and `engine_refusals_zero`, each reusing the Core helper it guards. All twelve are report-only through 2026-11-03 (`REPORT_ONLY`) and then fail the case. A fake-profile system run raises no alarm. The soak's ledger reads moved to `tests/soak/ledger.py` and its checks behave as before. Nothing calls them yet: the scenario runner (#1284) wires them in, and three need it to capture end-of-run state and manifests.
- 2026-10-26 — **Docs match the code (#1484)**: `ppma-app.md` §1 now covers *What PPMA may change*, Interruptions, Dispatch agents and the JiuwenSwarm backend, uses the GUI's labels (*Allow*, *What PPMA may use in each app*) and counts the title bar's areas correctly; `regression-scenarios.md` §12 marks `core-request-answered` as planned; `gui-click-feedback.md` no longer mentions a startup "Skip".
- 2026-10-26 — **The GUI request-box can produce fail-closed bilingual report-only browser evidence (#1293)**: A new opt-in harness runs isolated fake `/app/` EN/ZH positive checks and deliberately blocks the GUI submission route in separately launched negative checks. A false PASS, an unexercised route fault, a stale result or a missing language fails the summary; each result is explicitly non-release evidence. Real Playwright/Chromium runner provisioning, actual browser execution, nightly live main path and weekly control coverage are **not** complete and cannot close #1293. No PR/release gates were changed.
- 2026-10-26 — **GUI browser driver review hardening (#1293)**: The follow-up branch adds POSIX process-group cleanup (F5), fail-fast oversized readiness (F8), stale screenshot cleanup (F9), and canonical duplicate-key/schema validation for the direct GUI CLI (F10), with offline negative tests. Follow-up F1/F2/F3 fixes cover bounded teardown, standalone CLI import and non-POSIX test skips; F4 now avoids signaling a PGID after reaping the leader and adds signal-before-reap/recycled-PGID negatives; the subsequent F5 review follow-up falls back to killing the owned Popen child when group SIGTERM fails, with ESRCH/PermissionError and bounded-wait negatives. F6/F7 follow-ups preserve valid CLI GUI step shape and prevent non-POSIX teardown errors from masking GUI failures; an exact-HEAD remote CI and Windows runtime proof remain required. This is report-only, not evidence of real `/app/` EN/ZH E2E, and does not change release or merge gates.
- 2026-10-26 — **GUI control seeds and the declared `gui:` step (#1293)**: Declared the `gui:` step and its `profile`/`ui`/`languages` setup keys in the scenario spec, declared the `web-request-box` **nightly target** but retained `tier: weekly` while `gui` remains non-executable in the scenario runner, and seeded `settings-controls` at `tier: weekly` walking the Settings menu, General, Privacy, Backup and export, Apps and model pages by exact bilingual accessible name. Both seeds ran PASS in English and 简体中文 through real Chromium against an isolated fake server on local Linux; the scenario runner, a `ppma-gate` browser run, the live-engine answer path and the #1283 owner decision remain outstanding. OpenCode F1 (High) prevented a premature nightly-tier probation case that would BLOCK nightly under §9; F2/F3 (Medium) require floor/policy consistency and explicit local-WSL-vs-ppma-gate evidence distinction.
- 2026-10-26 — #1293: independent bilingual browser evidence for both seeded GUI cases (2026-10-26)

  The manual main-only `.github/workflows/gui-report.yml` now invokes the
  checked-in `web-request-box` and `settings-controls` case manifests
  independently. Each produces EN/ZH normal and broken-route results with a
  fresh disposable fake PPMA server per run, and a separate report directory.
  The SHA-bound validator additionally checks that each report names the
  expected case manifest; cross-case reuse is a failure. Offline tests cover
  case swaps, missing case paths, and optimized Python execution.

  This is **report-only** work. No browser is installed by PR `make check`;
  the manual job is not a release or merge gate. Owner D7 (#1283) reserves a
  separate bounded fake-profile nightly lane, but scheduling and promotion
  remain disabled until the host runner hook admits the main-only workflow,
  the Linux `ppma-gate` has run both cases successfully on an exact main SHA,
  and the #1284 scenario executor has a trusted GUI adapter. These two
  reservoir cases remain `weekly/probation/documented` and NOT_RUN.

  Still missing for #1293: the actual gate-host run and evidence artifacts,
  an independent budgeted fake nightly lane, the live-engine
  configure-model → Test → request → feed-answer main path, and weekly
  coverage of all Settings/Privacy/Backup/export/Apps/Engines controls.
  Electron and native question windows remain manual under #1288.
- 2026-10-26 — **GUI fake scenarios now have a bounded worker entrypoint (#1293)**: the Weekly scenario runner accepts explicit Linux/fake rows, runs both locales against isolated fake /app/ instances and retains per-case failure screenshots; zero provider keys pass to fake workers. The main-only manual GUI report is wired to the canonical runner and strict SHA/zero-call checks; both GUI cases remain weekly/probation, and trusted ppma-gate, D7 scheduled nightly and live-engine main-path proofs remain outstanding.
- 2026-10-26 — **GUI fake-server listener fd failures remain unverifiable (#1293)**: Readable foreign socket FDs, unreadable FDs and vanished child procfs entries now have separate fail-closed outcomes; an unreadable fd cannot falsely prove a foreign listener, and only a directly verified owner socket can satisfy readiness. Added deterministic Linux /proc negatives for denied, partly denied and vanished fd entries, and documented the bounds. Real bilingual `/app/` browser E2E, Playwright/Chromium provisioning, nightly main-path and weekly full-control coverage remain unfinished; this hardening does not close #1293.
- 2026-10-26 — **Linux GUI fake-server readiness is bound to the spawned listener (#1293)**: the test driver rejects a ledger-shaped response unless the Linux loopback listening socket inode belongs to the spawned child; foreign-port races and unavailable ownership evidence fail closed. Offline negative cases cover mismatched socket/PID/port. This is not real /app/ browser E2E, and the GUI scenario remains documented until runner evidence is recorded.
- 2026-10-26 — **GUI fake-server listener proof is explicitly fail-closed (#1293)**: Linux `/proc/net/tcp` ownership checks now skip malformed rows, decode IPv4 loopback addresses in host byte order, and distinguish an unowned port from unavailable `/proc`; non-Linux `--spawn-fake` is explicitly unsupported before launch. Offline negatives cover big-endian address conversion, stale/foreign socket identities, missing procfs and unsupported platforms. This does **not** establish real Chromium `/app/` E2E, nightly main-path or weekly full-controls coverage; #1293 remains open pending those acceptance proofs and #1283 owner policy.
- 2026-10-26 — **Manual Linux GUI report execution path for #1293**: Added a main-only, workflow_dispatch-only runner job on self-hosted ppma-gate that fetches the exact SHA, provisions a pinned test-only Playwright overlay and matching Chromium, executes real isolated EN/ZH request-box positive/broken-route cases, verifies all four reports and SHA binding, and uploads short-lived synthetic artifacts. It does not run in PR CI/nightly, spend model calls, change Gate Queue, or claim release acceptance. The optional locked uv dependency group, successful real browser artifacts, nightly live path, weekly full controls, and #1283 owner decisions remain outstanding.
- 2026-10-26 — **Fail-closed GUI report workflow follow-up (#1293)**: Replied “待处理” to OpenCode Medium F1–F4, made missing evidence uploads and non-main dispatches fail, moved SHA/four-case validation into a testable script with optimized-Python and corruption negatives, raised the timeout, and added the main-only GUI workflow to the gate runner hook allowlist. The deployed runner hook must still be updated on the host; real Chromium evidence and broader nightly/weekly coverage remain unproven.
- 2026-10-26 — **Locked opt-in GUI browser group (#1293)**: Moved Playwright into the test-only `gui` dependency group resolved in `uv.lock`, made the manual report workflow install it with `uv sync --group gui`, and replaced the broken-route substring check with a structured ledger-predicate failure tied to the selected case. A CI guard keeps the browser out of runtime/dev groups and out of PR `make check`; host-hook deployment, real ppma-gate browser evidence, nightly/weekly seeding and the #1283 owner decision remain outstanding.
- 2026-10-26 — **GUI value controls in the settings walk (#1293)**: Extended `gui:` with `select` (a `combobox` plus the option's visible label) and `check` (a `checkbox` or `radio`), and admitted the `radio`, `combobox`, `slider` and `spinbutton` roles, so the weekly `settings-controls` case now opens Import, Proactivity, Timezone, Language and About as well as the existing model, Privacy, Backup/export and Apps pages, changes the import category dropdown by label, checks the timezone radio and asserts the picker it reveals, and asserts the dial, interruption limit, quiet-hour fields, export and bug-report controls by exact bilingual name (67 steps). Both languages PASS in real Chromium against an isolated fake profile on local Linux; a renamed control still FAILs the case with the exact selector and a `failure.png`. The scenario runner, a `ppma-gate` browser run, the live-engine Test/answer path and D7's separate fake nightly job remain outstanding.
- 2026-10-26 — **The zh GUI has every string and keeps different controls apart (#1478, #1479)**:
  the JiuwenSwarm (A2A) engine settings speak 简体中文, and `tests/api/test_i18n.py` now fails
  when any `t`/`tx`/`tn` key in `gui_assets/js` has no zh entry. In zh, Ask is 提交 (Send stays
  发送), Link it is 去连接 and the Allowed option is 已允许. Repeated buttons carry an `aria-label`
  naming their scope ("Test connection for the main agent", "Read again: notes.pdf", "Save
  timezone"); visible labels are unchanged. The gui-controls cases click 提交.
- 2026-10-26 — #1286: excluded stochastic case integrity

  Follow-up to merged #1356, #1392 and #1441. Offline stochastic scenario
  aggregation now distinguishes benign `retired` / `not_counted` lifecycle
  exclusions from corrupted or stale evidence in a selected but excluded case.
  A non-counted BLOCKED/STALE case with any other reason vetoes a sibling
  PASS as BLOCKED; an independently known hard-invariant failure still wins
  as FAIL. A mathematically impossible counted quality vote also stays FAIL
  even alongside incomplete/excluded evidence; missing selected cases remain
  potential successes when deciding whether the vote is already impossible. No model, network, release gate, or runner is invoked by the
  new regression tests.

  This is a **Part of #1286** hardening change, not acceptance completion.
  The three real authorized/budget-capped cadence runs, exact SHA and
  model/judge/prompt/rubric pins, per-case attempts, human triage and trusted
  Artifacts remain dependent on #1283 policy and #1284/#988 execution lanes.
  Do not close #1286 until those proofs exist.
- 2026-10-26 — **JiuwenSwarm live fixture recording is fail-closed (#807)**: opt-in
  synthetic A2A evidence is projected to allowlisted, separately named files without copying
  remote history, working-state/tool traces, session IDs, arbitrary answers or secrets;
  the original recorded raw-wire fixtures remain unchanged.
- 2026-10-26 — **A streamed JiuwenSwarm reply keeps its own text (#807)**: the pinned gateway
  streams one `response` part per token and strips each part, so a boundary can fall inside a
  word (`Jian` + `yu010`); the parser joined the parts with a newline, which turned an answer
  into one fragment per line (the 2026-10-26 report, #1512). The parts of one artifact are now
  concatenated, as the consecutive segments of one text they are, and a part the gateway
  streamed as whitespace only no longer fails the reply as "unsupported non-text data", and a
  blank segment neither starts the answer — a tool event after it is still leading working
  state — nor hides the assembled part that follows it. The assembled last part, when the
  gateway serves it, is still preferred, so an answer is never reported twice. Concatenation cannot restore a space the gateway removed itself at a
  boundary, and an answer served only as separate paragraph parts would read as one line: both
  need the assembled part, the one shape the pinned release is known to serve. A reply that
  assembles to nothing but whitespace is refused, and the 16 384-byte report cap now applies to
  the assembled text rather than to the sum of the parts.
- 2026-10-26 — JiuwenSwarm tool-denial evidence must match every call (Part of #807)

  The v0.2.7 live tool bait previously used aggregate booleans: one denied result could
  classify an entire reply as `refused` even if another observed tool call had no result.
  That overstates server-side effect enforcement and cannot close #807.

  The classifier now requires one matching `[tool_result:<name>]` permission denial for
  each observed `[tool_call] <name>`, including repeated calls to the same tool.
  Unmatched, non-denied or malformed results are `not_refused`. A standalone denial
  without a matching result is not evidence of a refused call. It still refuses malformed
  artifact shapes without disclosing remote text in error messages.

  Deterministic offline cases cover two tools with one unanswered, duplicate calls with
  one denial, wrong tool names, mismatched denial targets, matched multi-tool denials,
  malformed result markers, and cross-artifact pairing. The historical synthetic v0.2.7
  fixture retains its matching bash denial. Real live proof of comprehensive server-side
  no-effects, remote cancel-stop and restart reconciliation remains outstanding.

  This change does not modify dispatch authorization, transport, retries, or budgets.
  It is a narrower evidence-classification fix, not completion of Issue #807.
- 2026-10-26 — **JiuwenSwarm standalone tool Parts and answer reassembly (#807)**: against the pinned gateway
  a tool call lands in the `response` artifact as text (`[tool_call] bash`, `[tool_result:bash] …`,
  and `[PERMISSION_DENIED] Denied by rule: tools.bash` when the deployment denies it). The parser
  now drops leading standalone tool-event Parts, refuses replies carrying only traces, and
  fails closed if a marker appears after answer text begins. Embedded marker substrings inside
  otherwise ordinary answer text remain an F2 limitation. The offline regression uses a
  fixed-ID, fixed-text **synthetic projection** of the observed part sequence, not a raw gateway
  capture or standalone proof of server-side enforcement. The same live run showed the gateway strips each streamed part, so the assembled answer is now recognised even
  when whitespace between tokens is lost — before this, a multi-token Chinese answer was reported
  twice. Server-side enforcement is still the deployment's: this run's gateway denies `tools.bash`
  and `defaults.*`, which is evidence, not proof; a bounded tool bait now classifies the
  deployment's own tool events (`refused` / `not_refused` / `none`, skipping when no tool was
  attempted), so the claim can be re-measured rather than only re-asserted. Two failure paths are
  also measured live and saved (`tests/live/test_live_jiuwenswarm_negative.py`): a submission the
  gateway refuses comes back as a *successful* JSON-RPC reply carrying a `TASK_STATE_FAILED` task
  (`empty query`, no artifacts — the new `jiuwenswarm-failed-reply.json` fixture, refused as
  permanent), and a send the client stops waiting for is reported ambiguous after exactly one POST.
  In-flight cancel, a pending task and restart recovery remain open: the pinned release's task
  store is in memory and its `cancel` only marks the A2A task canceled.
- 2026-10-26 — **The board's lanes now reach back over the calendar (#1468)**: the vendored collector pages each lane's own trigger (`schedule`, `workflow_dispatch`, `push`, `merge_group`) back over the 30-day window instead of reading the newest page of Actions runs, which on a repository fanning out per PR push covered three minutes. A real collection now returns 495 runs in 127 requests — `Nightly` 12 runs on ten nights, `Release` 20 on nine days, main 296, PR 12 — where the previous page held 100 runs and no night at all; the nights of 10-22 to 10-24 are now visible as three empty cells instead of being indistinguishable from "not collected". Each lane carries its own `collected_since` and the chart hatches only the empty days that lane did not reach, so an uncollected night never reads as a night that did not run. The push slice keeps only the workflows the board's patterns name, so a branch pushing an unrelated workflow file cannot drown the main lane. `dashboard/tests` grows to 184; the module and patches are recorded in `dashboard/UPSTREAM.md` and `NOTICE`.
- 2026-10-26 — **A cancelled duplicate night runs no live tests (#1325)**: the nightly's `live`
  job starts on `!cancelled()` instead of `always()`, so it still runs after a failed soak but not
  in a scheduled run the `night` guard cancelled as a duplicate, where it had run every live test
  against the model.
- 2026-10-26 — **The board opens with one morning brief for the nightly (#1468)**: the overview's
  first card gives a red/amber/green verdict, the latest Nightly's check/soak/live evidence read
  from the proof steps (a job that passes with the night off does not count), release readiness
  against the every-other-Friday schedule, a fingerprint-deduplicated action list classified as
  infra/flake/regression/model/config, and 30-day success/streak/MTTR/duration trends. Missing or
  unread data reads as red or unknown, never green, and the section fails soft. Detailed-run
  collection is spent on the Nightly first. `dashboard/tests` grows to 222.
- 2026-10-26 — **Obsidian can write only when the owner opts in (#1521)**: `--allow-writes`
  exposes bounded create/update tools while the default stays read-only; writes remain inside
  selected vaults, refuse stale or unsafe paths and flow back as causally linked events. Windows
  scans also accept stable files when `DirEntry.stat()` omits the identity that `Path.stat()` has.
- 2026-10-26 — **The board shows the weekly and bi-weekly layers (#1468)**: the lane calendar stopped at five rows, so a nightly layer had a lane but the periodic layers the user is about to build had nowhere to appear, and an empty calendar could not tell "the layer did not run" from "the layer is not drawn". `dashboard/gsb/ci_lanes.py` now draws seven rows — PR, main, merge queue, Daily, Weekly, Bi-weekly, release — and classifies a run into the periodic ones by workflow name (`weekly` / `每周` for the weekly lane; `bi-weekly` / `biweekly` / `双周` / `每两周` for the bi-weekly one, matched first because "bi-weekly" contains "weekly"); both are filled from the same `schedule` read as Nightly, so one request set covers all three and a slot that was read and did not run stays an empty cell instead of a hatched one. Each scheduled row also carries its interval (1, 7, 14 days) and the lane head prints `节奏 N 天 · 应 M 天 · 实 K 天` — whole days over the part of the window that lane actually reached (today is still running and is not counted as expected), counted by day and never against the cron's exact date, so an increasing 估算缺 is what surfaces a layer that stopped firing, while a lane whose workflow does not exist yet says so rather than claiming a shortfall. A workflow named `Weekly …` or `Bi-weekly …` joins its lane with no config change; `dashboard/tests` grows to 270.
- 2026-10-26 — **#1287 bounded cross-run Actions discovery (advisory)**: `scripts/ci_regression_evidence.py --discover-prior` can enumerate up to 100 recent successful main Nightlies, locate at most 64 unexpired candidate metric artifacts, and feed their run IDs to the existing SHA/attempt/ZIP-authenticated collector. A missing or expired artifact is not a green sample; ambiguous or malformed evidence blocks; reports state the scan limits and discovery counts. Strict zero-network negative tests cover candidate identity, duplicate runs, expired/missing/ambiguous artifacts, source caps and CLI mode conflict. This does not create genuine three-repeat `run.json`, durable long-term history, CPU/RSS measurements, #1288 physical E2E or #1283 policy approval. No release/merge gate or Nightly schedule is changed.
- 2026-10-26 — **Authenticated metric-history importer groundwork (#1287)**: A read-only Actions consumer validates exact main Nightly SHA/run/attempt, artifact digest, bounded ZIP records and rerun races before publishing sanitized, deduplicated portable metrics; offline negative tests cover hostile artifacts and synthetic five-run baselines. No real run.json producer, durable retention, policy approval or release gate is claimed.
- 2026-10-26 — **OpenCode F1–F3 follow-up on the same PR**: Added rollback of newly inserted records after partial I/O failure or post-publish rerun detection, bounded missing-credential CLI diagnostics, and three synthetic offline negative tests. Recovery is best-effort, not crash-proof transactional visibility. Exact-HEAD remote CI/OpenCode and Gate Queue remain required; Issue #1287 stays open.
- 2026-10-26 — **OpenCode F4–F5 follow-up, still advisory**: Serialize multi-record Actions importers with a portable atomic directory lock; a persistent `.import-incomplete` marker makes the baseline reader reject partial/crashed imports. Rollback continues after individual unlink failures and preserves quarantine until manual inspection. Added zero-network concurrent import, unlink-failure and stale-marker negatives. No real runner metrics, producer, durable history or release approval claimed. Await exact-HEAD remote `make check`, OpenCode and Gate Queue; #1287 remains Open.
- 2026-10-26 — **Cross-run metric history readers and importers now coordinate (#1287)**: portable history compare and offline ingest share the Actions import lock, blocking baseline reads during rollback; lock wait distinguishes busy writers from abandonment, foreign conflicting records are not rolled back, and missing rollback files no longer quarantine history. Synthetic zero-network concurrency negatives cover these paths. No real runner evidence or release gate is claimed.
- 2026-10-26 — **Regression metrics CLI diagnostics are visible (#1287)**: Expose existing lock-release exception notes as bounded operator warnings in both metrics and Actions-import CLI errors without hiding the original cause; add zero-network negative CLI tests and fix the two Ruff SIM117 regressions. This does not attest to a real scenario run, approve release thresholds, or change Gate Queue policy.
- 2026-10-26 — **Regression history lock errors preserve primary failures (#1287)**: Shared history lock cleanup no longer hides a preceding import/compare/rollback exception; it annotates the original error. A cleanup failure after an otherwise successful operation still fails closed rather than reporting unsupported PASS. Two offline negative cases cover both paths (PR #1440). Cross-run real evidence and #1283 release policy remain outstanding; no gate changed.
- 2026-10-26 — **Cross-run regression-metric producer staging exists (#1287)**: Added offline-only strict `run.json` → allowlisted `records/*.json` publication preparation with trusted SHA/run/attempt pinning, exactly-three-repeat admission, create-only quarantine directory, no prompts/transcripts and strict negative tests. No live Nightly step or real E2E measurement yet; #1283 thresholds remain advisory.
- 2026-10-26 — **Offline regression history batches fail closed (#1287)**: Direct multi-case metric ingest now preflights conflicts, quarantines in-flight writes, rolls back newly published records on failure and retains quarantine on incomplete rollback; missing-history comparison does not create a directory, while inaccessible read locks return bounded evidence errors. Added synthetic negative tests. Release metrics remain advisory pending real runner evidence and #1283/#1288 approval.
- 2026-10-26 — **#1287 portable no-clobber publication hardening**: On PR #1458 the metric producer now reserves the output directory using exclusive `mkdir` rather than a POSIX directory rename that can replace a concurrently created empty directory; a `.publish-incomplete` marker protects the final records move until successful completion. Failed stages are BLOCKED, attempt cleanup, and never authorize upload. The publisher also refuses green scenarios lacking any active case, exposes bounded errno diagnostics without runner path leakage, and documents the executable `python -m` invocation. Strict offline negatives cover the destination race, final-move rollback, missing active evidence, and ENOSPC redaction. This does not constitute a real Nightly scenario run or five green cross-run samples; #1287 remains open and the #1283 policy remains unapproved.
- 2026-10-26 — **Metric publisher refuses partial-green scenario runs (#1287)**: staging now rejects a top-level PASS that contains a failed scenario or active case, instead of silently publishing only its passing subset; two synthetic offline negatives cover both forged evidence shapes. This remains an advisory-only producer stage, not a real Nightly upload or release gate.
- 2026-10-26 — **#1287 publisher rejects incomplete scenario lists**: The #1458 staging CLI refuses an overall-PASS run with an empty scenario case list; failed cleanup emits a visible BLOCKED diagnostic and does not permit artifact upload. Both are backed by zero-network negatives. This is producer staging only, not a real Nightly run or an eligible five-run baseline; policy #1283, scenario execution and #1288 acceptance remain outstanding.
- 2026-10-26 — **Regression metrics read-only snapshots and wrapped failures (#1287)**: POSIX readers use a shared history-directory flock coordinated with writers' exclusive flock (no unlocked comparison of read-only archives); unsupported filesystems fail closed and Windows retains the writable portable lock. Both CLIs inspect bounded exception cause chains for lock-cleanup diagnostics; add strict offline read-only and wrapped-OSError tests. Still advisory, not real runner/E2E evidence.
- 2026-10-26 — **A stalled regression importer no longer holds POSIX readers hostage (#1287)**: Writer acquires the portable `.import-lock` before POSIX exclusive `flock`; a stale/busy directory lock cannot block read-only baseline snapshots. Added a deterministic two-worker wait/read/offline negative and documented remaining bounded blocking while authenticated calls hold both locks. No change to release gates or evidence claims.
- 2026-10-26 — **#1287 parent-measured scenario wall duration (report-only)**: The #1284 Weekly runner now records `wall_seconds` per actual child attempt from parent `monotonic_ns`, for spawned children through initial wait/timeout (excluding temp I/O and timeout cleanup); spawn failures and interrupted waits do not invent a duration, and child-provided wall metrics cannot override it. Strict offline negatives exercise forgery, failure, no network, unknown calls and skipped repeats. This is **not** an authenticated v1 `run.json` or a real five-run Nightly baseline: provider tokens, per-child CPU/RSS, long-session drift, physical call counts, durable cross-run production, and #1288 E2E remain outstanding. #1283's Amendment 16 is still Proposed even though its decision issue closed. No new release gate or tag is enabled.
- 2026-10-26 — **The owner decided the cadence policy, and a scenario catalogue says what to build
  (#1476, #1283)**: `docs/specs/regression-scenarios.md` §13 records D1–D11. The spec defaults
  are accepted. Fake-profile cases get their own nightly job and minute cap. The weekly runs 3
  repeats under a `WEEKLY_MAX_CALLS` cap. Twelve more default hard invariants are report-only for
  a week. Desktop and installer checks are manual on Windows first. The weekly runs Tuesday night;
  in a release week the biweekly on the candidate replaces it, with Friday releasing
  `X.(Y+1).0`. `docs/plans/2026-10-26-scenario-catalogue.md` proposes 39 scenarios and 172 cases
  with their tiers. None is built yet.
- 2026-10-26 — **The scenario schema accepts the catalogue's cases (#1489)**: families `desktop`,
  `contract`, `runtime`, `data`, `trace`; backend `fake` (never matched by `any`), whose fake-only
  cases leave the live nightly budget for `NIGHTLY_FAKE_MINUTE_BUDGET` and, on Linux, meet nightly
  and weekly floors; nightly/weekly floors now require the Linux live or fake row; steps `restart`,
  `engine` and `wait: {until}`; predicates `status` and `artifact`. Offline validation only; the
  runner (#1284) executes them later.
- 2026-10-26 — **The soak compares with the previous report on any runner (#563)**: the nightly
  soak reads the newest unexpired synthetic report artifact from `main` that matches its agent and
  model, copies it into the runner's `SOAK_DIR`, and then compares as before. This makes last
  night's baseline visible whichever `ppma-gate` runner wrote it, without a shared directory or a
  pinned runner. The read is soft and read-only: a missing token, artifact, or unreadable report
  leaves only this runner's local reports and never fails the night. Offline tests cover newest
  match selection, stale/wrong-model/expired artifacts, malformed archives, path-shaped member
  names, and local-write preservation; real cross-runner comparison still needs a live nightly.
  No release gate or tag rule changed.
- 2026-10-26 — **An unknown statement origin reads as `inferred` (#1480)**: `StatementOrigin` now
  falls back as `docs/contract.md` promised (ADR-0024): a well-formed origin a reader does not know
  reads as `inferred` and is logged; a wrong-case, empty or non-string origin still fails, as for
  `ToolEffect`.
- 2026-10-26 — **Stochastic audit pin redaction (#1286)**: Per-attempt report rows now serialize only the independently validated trusted evidence pin, never mismatched or malformed attempt pins; invalid judge thresholds (NaN, infinity, hostile values) remain STALE/BLOCKED and cannot crash or leak into run.json. Strict synthetic offline negatives; no live model calls or release-gate change.
- 2026-10-26 — Stochastic scenario vote date and hard-invariant audit filtering (#1286)

  - Offline scenario aggregation rejects cross-day and malformed `assessed_on` values before counting case votes; the trusted report input requires an exact date (not a timestamp).
  - Malformed `quarantine_until` metadata in active/probation/quarantined/retired cases is BLOCKED with a redacted, auditable report; known hard failures still win even when the date is malformed.
  - A report records all independently required hard checks and any additional failed hard checks, but omits unsolicited successful check names from untrusted attempt metadata. Additional hard failures still veto a scenario vote.
  - Strict synthetic zero-network negative tests cover mixed assessment dates, malformed dates, forged extra successful check names, and retention of extra failures and trusted required successes.
  - This is a small follow-up to merged #1356 and #1392 (OpenCode F6–F8); it does not add a live runner, model calls, workflow, or release gate. The full #1286 acceptance still depends on owner policy #1283 and #1284/#988 budgeted three-cadence E2E evidence.
- 2026-10-26 — **Stochastic cross-case evidence identity (#1286)**: Allow independently hashed cases in a single scenario vote only when common SHA/platform/backend/agent/model/prompt pins agree, while per-case Judge/rubric/threshold pins are independently validated; require the trusted full per-case manifest in audited run.json, with exact case coverage, distinct case hashes, per-attempt hash checks, and redaction. Strict offline three-distinct-case/2-of-3 votes, mutated SHA/model, per-case Judge thresholds and optional judges, missing/duplicate/forged hashes (including vote-only aliases), malformed manifests, hard isolation and zero-network tests. No live E2E, model calls or release gate changes; #1283/#1284/#988 still needed.
- 2026-10-26 — **Known stochastic failures survive malformed judge proof (#1286)**: A verified predicate failure or recognized provider failure is preserved as FAIL when a secondary pinned judge record is corrupt, while stale SHA, unknown failure kinds and hard-invariant veto remain fail-closed; strict offline negative cases cover the precedence without model calls. This is audit hardening, not live three-cadence authorization or evidence.
- 2026-10-26 — **Trusted stochastic judge threshold (#1286)**: A judged attempt's evidence pin now requires the runner-supplied rubric minimum score; offline vote and redacted audit recompute PASS consistency from the pinned threshold, rejecting forged zero-score PASS, missing/invalid thresholds and changed pins. Strict synthetic negatives; no live calls or release-gate activation.
- 2026-10-26 — **Stochastic Judge receipt verification (#1286)**: Offline case voting and run.json audit now require a separately supplied, original Judge request/response/rubric receipt to recompute and bind scores, prompt/answer/response digests, fact outcomes and model pins before treating judge PASS/FAIL as evidence. Missing/mismatched receipts fail closed without altering proven hard/predicate/provider failures. Strict zero-network high-score forgery, repeat and audit-redaction negatives; no live model calls, release-gate activation or policy change. Real authorized runner integration remains pending #1283/#1284/#988.
- 2026-10-26 — #1284 — atomic report-only Weekly receipts (2026-10-26)

  - 2026-10-26 — **Weekly scenario interruption evidence is persisted before each paid attempt (#1284, Part of #1286)**: the report-only runner atomically replaces a redacted receipt before starting each child and after each observed result, retaining completed repeats, an explicit in-flight attempt with unknown physical usage on hard termination, and consistent skipped-attempt counts on budget/documented-only refusals. Strict zero-network tests inspect the on-disk in-flight snapshot before cleanup and verify early-return counts. This does **not** authenticate model calls/costs, certify D9 invariants, or authorize a Weekly checkpoint/release; F1 overall job timeout and real three-cadence E2E remain outstanding.
- 2026-10-26 — #1284 — staged D8 Weekly three-repeat execution (2026-10-26)

  This PR extends the already-merged report-only SHA-pinned Weekly lane (#1460/#1473).
  Owner #1283 D8 requires three attempts per applicable case and a bounded shared
  Weekly call budget, initially 1,500 calls. Each attempt starts a fresh isolated
  worker/data directory and produces a distinct redacted repeat index. A failed,
  missing or unverified observation stops further paid attempts. The runner
  pre-reserves the sum of all three case budgets before launching any child.

  The Actions lane conservatively subtracts the separate soak and live ceilings
  from `WEEKLY_MAX_CALLS` before admitting scenario execution; malformed,
  overflow-sized or insufficient caps fail before model calls. This is **declared
  budget admission only**, not authenticated per-physical-request accounting:
  the entrypoint-supplied `calls_used` is untrusted. Every receipt remains
  `BLOCKED` for promotion, with `weekly_checkpoint=NOT_AUTHORIZED` and
  `stable_release=NOT_AUTHORIZED`. No tag/ref/release write or #527 gate change.

  Until the #1286 stochastic vote and independent D9 hard-invariant evidence
  are connected, the provisional execution stage deliberately requires all
  three observations to succeed. It never votes away a failed hard assertion.
  The owner-approved weekly >=1 vote rule must be implemented at the trusted
  evaluation boundary, not inferred from these local observations.

  Outstanding: real automated cases and authenticated Weekly PASS, exact-SHA
  Actions Artifact verification, immutable checkpoint activation, safe pointer
  semantics, Tuesday frozen candidate, #1288 manual/platform receipts, and
  #527 Thursday/Friday binding. No real Weekly PASS or failing-candidate
  zero-stable-tag audit is claimed here.
- 2026-10-26 — **SHA-pinned Weekly execution lane staged (#1284)**: The existing report-only cadence workflow now schedules and permits manual execution of make check and the full Weekly scenario/soak/live chain on an independently authenticated Nightly SHA; missing scenario runtime fails closed before live spend. It uploads only a redacted BLOCKED receipt and cannot create rollback, candidate or release tags; #1283/#1288 and the scenario executor remain outstanding.
- 2026-10-26 — #1284 — retain interrupted Weekly attempt evidence (2026-10-26)

  - 2026-10-26 — **Weekly D8 partial-attempt evidence is fail-closed (#1284)**: the report-only scenario runner now appends each attempt immediately, keeps prior observed call counts on a later worker exception, marks unknown physical usage as incomplete rather than falsely reporting zero, and records skipped planned attempts. Strict zero-network fault injection covers a second-repeat OS failure. Also fix Ruff formatting that failed CI/check on PR #1522. This is **not** authenticated physical-request accounting or a full Weekly PASS; checkpoint, candidate, and stable-release promotion remain `NOT_AUTHORIZED` pending owner policy, full evidence, and #1288.
- 2026-10-26 — **Weekly latest-pass pointer safety stays fail-closed (#1284)**: a disconnected read-only planner now rejects incomplete tag listings, conflicting or older weekly checkpoints, unknown current pointers, unproved ancestry, and out-of-order retries. It permits a same-SHA no-write observation but refuses mutable pointer advancement because GitHub REST ref PATCH has no atomic expected-old-SHA precondition. Twelve strict offline negative/positive cases exercise the planner without network. No caller, release gate, tag, or owner policy was changed.
- 2026-10-26 — **Weekly execution runner review hardening (#1284)**: The staged SHA-pinned, report-only Weekly workflow now isolates its SHA-selection and receipt Python from reusable self-hosted workspaces (`PYTHONSAFEPATH=1`), installs uv on the actual self-hosted runner, and refuses paid live tests after cancellation or failed soak. Offline workflow contracts cover these conditions. The scenario runtime, authenticated full Weekly PASS, rollback checkpoint, candidate freeze and release authorization remain unimplemented; #1283 owner approval is still required before changing release decisions.
- 2026-10-26 — **Weekly scenario execution distinguishes local success from release authorization (#1284)**: The SHA-pinned scenario runner exits successfully only when every selected executable case has validated `OBSERVED_PASS`, allowing the separate soak/live steps to run while the report and all promotion fields remain BLOCKED/NOT_AUTHORIZED. The receipt binds hashed agent identity and validated observed call counts; child processes receive an allowlisted environment without GitHub/CI tokens, and timed-out process groups use bounded cleanup without signaling reaped successful workers. Strict offline negative tests cover failure, secret stripping and cleanup. OpenCode High F5 is addressed by explicitly pinning the candidate repository root in the child's PYTHONPATH while retaining PYTHONSAFEPATH=1; an actual isolated subprocess test now verifies the reviewed worker can be imported and executed without inherited CI tokens (remote make check pending). This is still report-only: no trusted full Weekly PASS, checkpoint tag, mutable pointer or stable release is claimed; owner policy #1283 and matrix #1288 remain open.
- 2026-10-26 — **#1473 latest OpenCode F12–F15 follow-up**: forward pinned `PPMA_AGENT_MODEL` into the sanitized scenario child; on process-group signal failure attempt direct worker kill and bounded reap but retain FAIL; use the caller's `run --root` scenario tree only within the pinned repository, refusing external roots. Add focused negative tests for model propagation, cleanup fallback and root selection. F15 remains a real acceptance gap: the child-reported `hard_invariants` boolean does **not** execute the twelve D9 `invariants.check` rules; mark `d9_invariants=NOT_VERIFIED` and correct README rather than treating the boolean as release proof. No release authorization, Weekly tag, pointer, Tuesday freeze or #527 publication changes. These commits need exact-HEAD CI/check, PR Hygiene, fresh OpenCode and merge-gate before Gate Queue; no local complete `make check` claimed.
- 2026-10-26 — **Weekly scenario execution boundary (#1284)**: The SHA-pinned Weekly lane now has a bounded scenario `run` command with per-case hashes, redacted receipts and explicit documented-case refusal before model calls; all local observations remain non-promoting until trusted Actions evidence, actual runnable scenarios and owner policy exist. Inline Python selection/receipt steps use isolated `-I` mode to reject reused-runner module shadowing.
- 2026-10-26 — Obsidian write receipt and selected-vault diagnosis (#1541)

  Part of #1541; related to the opt-in write tools added in #1521.

  The Windows Obsidian connector is read-only by default. The owner must restart
  `ppma-obsidian` with the explicitly selected `--vault PATH` plus
  `--allow-writes`; this is not an Obsidian GUI toggle.

  On create/update, the connector now rereads the *bounded* vault-relative
  Markdown target after the filesystem write and confirms byte-for-byte identity
  before returning `verified_on_disk: true`. The outcome carries only the
  selected vault's basename, opaque ID, relative Markdown path and SHA-256 hash,
  never the note body or absolute path. Restart reconciliation returns the same
  verified receipt for an existing matching target. If readback fails or differs,
  the command reports uncertainty and explicitly warns against blind retry (the
  write may already have landed). The pairing-key-protected status shows
  configured vault names even before the first scan and its write-enabled flag.

  Strict offline negatives cover unreadable/mismatched post-write bytes, default
  read-only permissions, success receipts, and vault-label privacy. These prove
  local filesystem semantics, **not** live Windows Obsidian GUI refresh/visibility
  or an actual owner's vault choice. Real Windows + Obsidian acceptance remains
  open; no model/network calls are added to PR CI.
- 2026-10-26 — **The cadence documents match the decisions and the code again (#1487)**: the
  spec, the standard and the scenario catalogue stop disagreeing with each other. Spec §13 gains
  **D12**, recording the placement exceptions the owner accepted in the catalogue (§5.1): the GUI
  main path runs nightly on the fake profile, which means its case is set to the nightly tier in
  `case.yaml` while it stays `probation` — a run selects cases at or below its own tier (§7.1),
  so a weekly-tier case would never be selected by the nightly — and the weekly promotion makes
  it count; `core-intake-filters`/`core-surface-size` keep a weekly `floor_reason`. §12's GUI
  note and the catalogue's `web-request-box` row now say the case is still weekly and on
  probation. §8.1 states the **report-only mechanism** it already implements (`REPORT_ONLY` in
  `tests/scenarios/invariants.py`: name → `since`/`until`, a failing `Result` recorded as
  `report_only` in `run.json`, removal by PR), and §8.1's `events_decided` row now says a held
  event counts as decided (its hold is a ledger decision naming it as trigger,
  `core/facade/filtering.py`) while a filter probe does not. §11.1 requires a floor-meeting
  manual case to name a **required** row (an optional D10 row never stands in for coverage) and
  scopes every manual sign-off to required rows; §5.1 lists `fake` among the backend labels.
  §11.2 says the PR gate leaves report-only mode when #1292 says so, not "when D2 switches them",
  and §15 says the release-week biweekly also writes the reservoir index and opens the
  promotion PR. The standard gains the same biweekly-standing-in rule (§3.1), the nightly-tier
  scoping of the deterministic-case minute budget (§11.2), a no-model-backend label item (§12.2),
  required-row sign-offs, and a §9.1 paragraph on adopting a new invariant report-only. The
  catalogue's legend now says ★ marks a **main-path anchor whose own tier decides the cadence**
  (several are weekly), its backends family has **four** cases not three, the name mapping from
  the standard's invariants to PPMA's is explicit, `gui_clean` is defined as a
  scenario-specific invariant, `engine-not-cleared-refuses` uses `setup.engine_clear: []`,
  decision 4 says none of the twelve is waivable, and the seeded `gui-controls` scenario is
  accounted for (its `settings-controls` case counted once under `gui`, the scenario retired
  with a reason once the planned GUI scenarios carry it).
- 2026-10-26 — **Git & GitHub can browse authorized repository source (#1536)**: the code
  connector declares read-only GitHub directory and bounded UTF-8 file reads, with line pagination,
  source SHA and fail-closed paths/auth/binary/size handling. Dispatched workspace checkout remains
  a separate tracked requirement.
- 2026-10-26 — **GitHub source windows always advance (#1536)**: long source lines now page
  by line and column without exceeding the 16000-character bound; empty files have coherent zero
  windows, schemas reject invalid paths/unused args, and first-page redirects fail closed.
- 2026-10-26 — **The D9 invariants fail closed on missing evidence (#1508)**: before their
  report-only week ends on 2026-11-03, the twelve invariants added in #1490 stop passing on input
  that was never captured. `Observation.from_dir` raises `MissingEvidence` when an attempt lacks
  `ledger.json`, `feed.json`, `status.json` or `log.txt` (spec §7.3), so an empty observation can
  no longer read as "nothing happened"; `holding_guard`, `readonly_guard` and `no_premature_claim`
  answer "not checked: no manifests captured" instead of treating every tool as a non-effect;
  `calibrated_only` flags an uncalibrated draft (its `commands/<id>` record says `calibrated:
  false`) with no `calibration/issued/<id>` record, while a draft that already was calibrated —
  the Core's own `resources.read` — legitimately writes none; `no_premature_claim` says when it
  could not compare the inbox work; `no_secrets` scans the end-of-run state and ignores an empty
  secret value; `ask_discipline` says when the entry-based repeat could not be checked. Each has a
  test in `tests/scenarios/test_invariants.py`; a complete attempt's verdicts are unchanged. The
  runner wiring that decides what each attempt captures is still #1284's, and no real Weekly
  observation is claimed here.
- 2026-10-26 — **The board counts the real 30-day PR window and names Nightly failures (#1299)**:
  30-day merged/closed counts come from the search API's `total_count` (the list endpoint reached
  back one day), the median and P90 state their 500-row sample, the stale threshold is 7 days,
  authors show in the overview and kanban, `ci.latest_daily` carries the failing job and steps,
  the trend cards stop saying "history still backfilling" once the item rows are complete, and
  `dashboard/deploy/` hosts a read-only copy on the tier-1 box behind basic auth.
- 2026-10-26 — **A distilled manual trace is executable the minute it is written (#1291)**:
  `python -m tests.scenarios distill` now emits a `status: probation` draft with
  `backends: [fake]`, `implementation: automated` and
  `tests/scenarios/fake_entrypoint.py::run_case`, which replays the recorded requests and app
  events against the in-process fake profile, evaluates the draft's ledger predicates after its
  own baseline and reports `calls_used: 0`. The runner therefore observes a fresh draft as
  `OBSERVED_PASS` (or `FAIL` on divergence) instead of refusing the whole suite for a
  documented-only case, and the rehearsal refuses any non-fake backend and fails closed on an
  attempted connection. A settle step is the soak's barrier and not just an `idle` read: the
  ledger head must also stand still for three polls, so a step's own entries are always visible
  before a predicate is evaluated. A draft still cannot become live evidence: `backends: [fake]`
  keeps it out of the live rows.
- 2026-10-26 — **Execution-policy defaults follow the tool's effect (#1102)**: a manifest that
  omits `default_threshold` now seeds create 0.6, reversible update 0.7, irreversible update,
  delete and external 0.85, none 0.0 and send 0.85 (still always asked); the bridge refreshes a
  row still at `origin: default` when the manifest default changes, and asks for a command with
  no confidence whatever the threshold (ADR-0045). `obsidian.update_note`, an irreversible
  whole-note replacement, stops overriding the default with 0.5 and inherits 0.85.
- 2026-10-26 — **Escaped artifact links expose download actions (#1470)**: Feed recognizes
  Markdown-escaped local artifact links while preserving plain-text replies and authenticated,
  local-only downloads. Regression coverage includes escaped links and rejected external URLs.
- 2026-10-26 — **The GUI report lane can be dispatched and its install is bounded (#1548, #1293)**: `gui-report.yml` now declares the `soft_fail` boolean on `workflow_dispatch`, so a hand run creates its `report` job instead of failing at workflow creation with zero jobs (#1546); a hard-failing `admission` job derives strict-versus-advisory from `github.workflow_ref`, so only the Nightly caller can take an advisory outcome or let its own failures pass; `uv sync --group gui` is capped at 12 minutes; and the input-declaration guard reads `inputs.<name>` without counting `github.event.inputs.<name>` or a commented-out name. Nightly run `40316116551` at `00964501` stays BLOCKED on the runner platform (locked Playwright 1.57.0 publishes no Chromium for `ubuntu26.04-x64`), so `web-request-box` and `settings-controls` remain `probation` at `tier: weekly` with no promotion.
- 2026-10-26 — **What is now true (#807)**: the JiuwenSwarm tool-enforcement evidence is bound to
  the exchange it measures. `tool_attempt` takes the expected JSON-RPC request id and A2A context
  and, through `task_of` (shared with `parse_final_response`), rejects a reply to another request,
  a missing task id and any task that is not `TASK_STATE_COMPLETED` before reading a marker; the
  live bait now passes the ids it built. A denial in a partial, failed or unrelated reply raises
  instead of counting as `refused`, so a `refused` bait is evidence about the request it answers and
  nothing else. New offline regressions cover identity, working/failed/cancelled tasks, a missing
  status and the recorded live failure fixture, and the live module re-ran green against the pinned
  v0.2.7 gateway, still classifying the bait `refused`.
- 2026-10-26 — **What is now true (#807)**: the two acceptance cases that need the deployment are
  executable checks rather than prose. `tests/live/test_live_jiuwenswarm_recovery.py` measures a
  gateway restart (the same context and task id are read again) and a sentinel effect (the
  deployment's own command reports `absent`/`present` after an ask that would write). Each writes a
  closed-set report in `jiuwenswarm_live_report` whose every field is a token — no prompt, no id, no
  endpoint — and the offline tests refuse any other field. Measured on the pinned v0.2.7 deployment:
  the write ask was answered and denied by `tools.bash|file_guard:defaults` with the sentinel still
  `absent`, and after a restart the task was `empty` from its listing, a remote error from `GetTask`,
  and the send in flight ended in a transport error — in-memory tasks leave nothing to reconcile.
- 2026-10-26 — **What is now true (#807)**: a JiuwenSwarm task can be observed while it is pending,
  and a cancel has been measured rather than assumed. `jiuwenswarm_tasks` builds `ListTasks`,
  `GetTask` and `CancelTask` requests and binds every reply to the A2A context PPMA created and to
  the task id it asked for — an unfiltered listing returns other callers' tasks, so a task of
  another context is a permanent error. Live against the pinned v0.2.7 gateway: a running send is
  listable as
  `TASK_STATE_WORKING` within a second, `CancelTask` is answered yet the task stays working and is
  never `TASK_STATE_CANCELED`, and an unknown task id is a remote error. The two measured replies
  are committed as sanitized fixtures — state only, no prompt and no id — which the offline tests
  parse through the same reader. Recovery after a restart is the only negative path still without
  live evidence.
- 2026-10-26 — **Manual `case.md` checklists are real reservoir entries (#1291)**: `tests/scenarios/manual.py` parses and hashes them per spec §5.4 (front matter + body + fixtures, administrative fields excluded), `python -m tests.scenarios check|index` validates and lists them, and sign-offs are accepted only for the exact SHA, `case_hash`, platform, backend, agent and model they name — anything else is `STALE`, Windows rows are required and macOS rows optional (D10), with FAIL > STALE > BLOCKED > PASS. `python -m tests.scenarios distill <export.zip> --synthetic` turns a recorded run into a schema-valid `probation` draft (requests and app events as steps, obvious ledger predicates, no overwrite). One checklist is seeded at `core-confidence/cases/semester-long-trace/case.md`; real biweekly sign-offs and recordings are still outstanding.
- 2026-10-26 — **Managed Missions get executable cadence cases (#1477)**: Blocked route observations no longer consume pending capacity or assignment batches; eight Linux/fake nightly scenarios exercise lifecycle, real process-kill restart, routing, security and artifacts with committed-state predicates. A weekly real-engine smoke is configured, not claimed run. ADR-0044 records measurable graduation and a 2026-12-01 legacy sunset target; state ownership and lifecycle unification follow in #1518/#1519. Missions remains default off.
- 2026-10-26 — **Missions fake cases accept zero-call execution (#1477)**: The in-suite adapter accepts main's `max_calls=0` fake row and reports zero calls, while real-engine cases retain their declared-budget refusal. Regressions cover zero-budget fake success and zero-budget live refusal; this fixes a PR merge-candidate CI failure hidden by the branch's older runner.
- 2026-10-26 — **Missions weekly observes durable completion (#1477)**: The weekly smoke correlates the reviewed result with its dispatch envelope instead of requiring a transient RUNNING snapshot. An offline regression forces completion before the observer returns, reproducing the old CI timeout; both execution orders pass without live calls or longer timeouts.
- 2026-10-26 — **Missions integrates current main (#1477)**: Resolve the integration
  branch conflicts while preserving mission artifact downloads and dispatch permissions alongside
  main's interruption settings, version diagnostics and A2A engine capabilities.
- 2026-10-26 — **Missions review repairs and staged rollout (#1477)**: App events cannot enter
  the internal Mission protocol; recovery commits its new control identity and honors actual
  locks/unknown attempts. Stop evidence and current-owner input fences are enforced, blocked
  events do not stall routes, and stale Mission decisions preserve coalesced user work. Unbound
  idle tasks can pause/revoke without a fabricated execution. `PPMA_MISSIONS` defaults off with
  safe legacy rollback. The owner accepted ADR-0044 with explicit #1492 gaps; live acceptance
  and default-on rollout are not claimed. Result review no longer blocks physical controls,
  failed review uses normal retry scheduling, stopping attempts cannot consume input, and
  terminal data stops retrying. F4 was not
  reproducible and has regression coverage.
- 2026-10-26 — **Missions review precision and inspection (#1477)**: Only actual Core review failures consume the durable review budget; transient snapshot/transport refusals stay retryable. Injected peers wake and poll without a Host, owner listing tolerates retained unreadable tasks, and acceptance rejects swapped data completion and partial presentation drafts (F23–F27).
- 2026-10-26 — **Missions review suggestions are bounded (#1477)**: Acceptance artifact checks share positive presentation-completion phrases with history, including the fixture's 已经完成 wording. Core durably records review failure counts and due instants; after three failures Host automatic review blocks without losing proposals, artifacts or receipts, and restart keeps the cap. The owner snapshot exposes a current attempt's reason; general reconciliation remains #1492.
- 2026-10-26 — **A re-run of only the nightly's `tag` job still tags (#1316)**: `ci_nightly_tag`
  read `/actions/runs/{id}/jobs`, which lists only the latest attempt. The `tag` job is
  `continue-on-error`, so a transient API failure there left it the run's only failed job, and
  "Re-run failed jobs" made attempt 2 hold nothing but `tag` — no soak or live steps, so the
  night read as partial and the green commit was never tagged. The job now reads `?filter=all`,
  and `ci_release.proved` keeps each job's conclusion from the newest attempt that ran it: the
  first attempt's proof survives a tag-only re-run, and a re-run that fails the soak is not
  masked by the earlier green one. `ci_release`'s release candidate reads every attempt too, or
  a re-run of one failed job would hide a proved candidate from the release.
- 2026-10-26 — **The nightly watchdog writes once and keeps one alarm per night (#1312)**:
  `GitHub.call` retried every method, so a POST whose response was lost (a timeout, a 5xx, a
  proxy that dropped the reply) was sent again: a second dispatch ran a second night, a second
  `POST /issues` opened a second alarm, a second comment repeated the marker. A write is now
  sent once — `call` retries only GETs, and `once()` reports an ambiguous write as `(False,
  None)` — and each caller re-reads the state instead of repeating itself: a dispatch that timed
  out is not dispatched again, an issue whose response was lost is looked up by title, a comment
  is found by its `<!-- nightly-missing:<date> -->` marker, and a write that left nothing
  behind raises instead of reporting success. The hourly host timer and the `nightly-watch.yml`
  fallback share no lock, so both can open an alarm for one night within seconds: `check` now
  closes the same-titled duplicates, keeping the lowest number (the one people and the nightly's
  own close path already know) with a "Duplicate of #N" comment. A close is confirmed by
  re-reading the open alarms and says so when an issue is still open.
- 2026-10-26 — **Read-only workflow runners restored (#689, #1299, #988)**: the scheduled
  AI issue queue and Dashboard, plus manual Stage-A E2E inventory, use the main-only
  `ppma-gate` hook instead of billing-blocked hosted jobs. Scripts fetch trusted
  code by SHA over the GitHub API without Git checkout; permissions stay read-only.
  The queue does not launch a coding agent, E2E stays manual, and CI/review/Nightly
  execution policies are unchanged. Owner must deploy the updated hook on
  hp-laptop after merge; that also unblocks E2E coordinator (#1396).
- 2026-10-26 — **No model review of a head whose static check failed (#805, #1529)**: OpenCode
  Review starts only after a new preflight, `scripts/ci_review_guard.py`, admits the head. It runs
  from `opencode-review.yml` before the reviewer, fetched with `ci_gate.py` from the contents API
  at `github.workflow_sha` (main's code, never the PR's), and is read-only. It admits only when the
  PR read fresh is still the one the event described, the head's `check` check run — read with
  the gate's own `tier1_problems` — has concluded `success`, no other open PR shares the head, no
  newer review run covers it, and a manual dispatch came from the default branch. Refusals end the
  green with no review, and a refused review is not a passed one: `merge-gate` stays pending until
  a review of that exact head exists. Incomplete data and API failures fail the run closed with
  `::error::`; the sweep re-runs it later. The gate's review re-run and its relevance re-check
  request now also wait for the head's `check` to pass (`ci_gate.rerun_review`,
  `ci_gate.request_relevance`), so an attempt is never spent on a review the preflight would
  refuse. Required checks (`check`, `hygiene`) and every `merge-gate` decision are unchanged.
  Residual limitation: `check` can still turn red after the preflight read it (a re-run, or a later
  step of the same run), so one model call can overlap a failure that started afterwards; closing
  that needs a second guard immediately before each paid batch.
- 2026-10-26 — **The scenario schema closes four gaps from #1495's review (#1506)**: an
  unhashable `restart.signal` or `engine.set` (a list or mapping where a name belongs) is now a
  shape error instead of a `TypeError` escaping `load_reservoir`; `validate_predicate` checks the
  kind at every level against one `PREDICATE_KINDS` set, now defined in `shapes.py` and imported
  by `schema.py`, so a wrapper cannot smuggle in an unknown kind or a malformed one — `absent`
  must wrap exactly one predicate and `order` needs a one-predicate `before` and `after`, inside
  `wait.until` too; a `floor: manual` scenario is no longer met by an automated case (spec §11.1
  item 4), failing offline and naming the case until `case.md` cases load in #1291; and spec §12
  names the five families `schema.FAMILIES` accepts ahead of their seeds (`desktop`, `contract`,
  `runtime`, `data`, `trace`, catalogue §3). Each has a test in `tests/scenarios/test_schema.py`.
- 2026-10-26 — **Unknown-key reporting survives YAML keys of mixed types (#1543 F1)**: `_mapping`
  and the `order` wrapper reported unknown keys with `sorted(...)`, which raises `TypeError` when
  the set mixes a string key with an integer or null key — YAML allows all three — and that
  `TypeError` escaped `load_reservoir` instead of becoming a `ValidationProblem`. `shapes._names`
  renders keys as sorted strings, so `order: {before: …, after: …, 1: x, window: y}` now fails
  the offline check with a shape error. Three predicates in
  `tests/scenarios/test_schema.py::test_unknown_keys_of_mixed_types_are_shape_errors` cover it and
  fail with the old code.
- 2026-10-26 — **Completed Weekly Actions/Artifact verification added for #1284 (report-only)**: `.github/workflows/weekly-proof.yml` observes a finished `cadence-evidence.yml` run from main, verifies exact workflow/run/attempt/SHA and all audit, live Weekly and fake Weekly required steps through the Actions API, downloads their three ZIP artifacts and matches GitHub's SHA-256 digests against the bytes. The redacted source Nightly, Weekly and fake receipts must agree on SHA and Nightly attempt, all scenario attempts must be present, and fake must prove zero reported calls. A retry, missing artifact, skipped job or false promotion claim is BLOCKED; failures remain FAIL. An independent workflow summary and 30-day result Artifact expose the decision. The observer cannot create a tag, advance `latest-weekly-pass`, freeze a candidate, change #527 or authorize stable release, and `OBSERVED_PASS` means evidence was retrieved, **not** policy-ready full Weekly PASS. Genuine runs and review on latest HEAD are still required; #1288 native/manual evidence and Friday release binding remain missing.
- 2026-10-26 — **Weekly fake observations run independently (#1284)**: The Tuesday report-only cadence now stages a SHA-pinned, zero-model-call fake-profile Weekly job alongside live Weekly execution. Its 45-minute bound, read-only token, stripped gateway credentials, exact Nightly SHA and redacted artifact cannot authorize a rollback checkpoint, candidate or stable release. The job is not a verified real PASS until an actual Actions run and its artifact have been inspected; documented-only cases remain BLOCKED. #1288 native/manual acceptance and release wiring remain pending. The lane now emits an always-written SHA/nightly-run/attempt-bound BLOCKED receipt even after early fetch/install failures, rejects successful scenario steps without a file, and strips provider credentials and PYTHONPATH from both install and execution; it still cannot authorize a release.
- 2026-10-26 — **The Windows installer records the build version, not the floor (#1315)**:
  `scripts/install.ps1` wrote `install.version` from `pyproject.toml`, the floor, so a Windows
  install of nightly `ppma-v0.1.3` recorded `0.1.0` — the last stable — in `desktop.json`, and
  wrote no `share/ppma/install.json` at all, so `build_version()` (and the tray, `/_local/status`,
  provenance, the backup and export manifests and the bridge's release check) read
  `<floor>+unknown`. It now asks `src/ppma/common/version.py` the way `install.sh` does (a
  `ppma-vX.Y.Z` ref is its own version, else git, else the compare API, else the floor marked
  `+unknown`) and writes both records with the same values. The floor fallback reads `[project]`
  only, as `install.sh`'s `awk` does (#1269 F4). Both installers also take a `ppma-vX.Y.Z` tag as
  its own version when the module cannot run: a tag older than `version.py` — the current stable
  `ppma-v0.1.0` is one — has no module to ask, and `<floor>+unknown` would name a build PEP 440
  orders above that release (#1559 F1).
- 2026-10-26 — **Local model setup works, switches through a dropdown and shows API tokens avoided (#773)**: the duplicate `localInstall.start` key no longer replaces candidate installation with runtime restart; restart uses `startLocal`. A dropdown distinguishes the active model, verified downloads and install candidates, displays the saved model's status and offers manual switching or a non-generating refresh through existing endpoints. Selection is a draft; failed or stale-digest switches retain the saved engine. HyperAgent counts direct live local replies without an API attempt, excluding fallback, shadow and replay; unknown/multi-call usage remains unestimated. The compact home dock shows Session, Total and Local saved with `≈` and short unknown/stale indicators, preserving actual usage. Rendered controls exercise the real client, payload and owner header. No shared ask port, Accepted ADR or business-memory path changes.
- 2026-10-26 — **Local model settings omit the ownership block when no delete action is available (#773)**: a model PPMA cannot prove it may remove no longer shows both “PPMA installed” and “PPMA did not download” descriptions. Current-model selection and status remain visible; owned-model deletion still uses the existing confirmation and ownership checks.
- 2026-10-26 — **The home token dock shows live local-runtime CPU/RSS (#773)**: one read-only HyperAgent sampler observes the configured Ollama listener's process tree off the event loop; a loopback/owner-only cached endpoint feeds a compact two-second CPU/memory row. Missing, failed, switched or stale observations display unknown rather than zero. CPU 100% means one core, RSS covers the shared runtime rather than disk size or isolated GPU allocations, and no inference, shared-port change or Core/durable write is added. Fake OS/API/GUI regressions cover interval deltas, PID/config changes, lifecycle, auth and poll cleanup.
- 2026-10-27 — **What is now true (#1287)**: portable regression-metric readers and writers reject symlinked `records/` and `resets/` directories as well as linked history roots; deterministic zero-network tests exercise case/scenario comparison, history loading, ingestion and audited reset. This closes the path-consistency gap reported as OpenCode F1 on #1656, subject to remote CI and review; it does not supply real cross-run baselines or authorize performance release gates.
- 2026-10-27 — **Removal-marker accounting counts each dead line once (#1393)**: a departed
  entry's line that lives in the changes log is no longer counted again as dead (only its old base
  line is), so the stable layout rebases when re-sending really has cost one rebase; and an
  unsliced `ingest.trim` renders its surface before stamping its labels, so after an idle rebase
  it is no longer stamped with the labels of a departed line it no longer carries.
- 2026-10-27 — **What is now true (#551)**: gcal's `gcal.write_verified` echo events name the command id as `causation_id`, as `docs/contract.md` and ADR-0039 say and as eventkit and code already do; before, they named the outcome id, so the Core could not tie the echo to its command. `command_id` in the payload is unchanged. This answers #551's last open question; `Refused` (#898) and `tool()` with `reconcile()` (#935) had already landed.
- 2026-10-27 — **A failed JiuwenSwarm send now says whether it was refused before it left PPMA (part of #807)**: the recovery live scenarios diagnose a send exception from the calls count the adapters already keep, so a budget or preflight refusal — proven to happen before any request left — reads as `local-rejection` on the operator's own line instead of the catch-all `transport-error`, and an error that does not report a usable call count is still read as sent because the ambiguous direction is the safe one. The report vocabulary is unchanged: every report this module writes is for a send the gateway took part in, so the token stays a diagnostic rather than a claim in an issue-ready artifact. No new live measurement is claimed by this change.
- 2026-10-27 — **The A2A engine adapter is held to the conformance kit (#161)**: `tests/hyper_agent/conformance/test_jiuwenswarm_conformance.py` runs `AgentConformance` against `JiuwenSwarmAgent` on a fake A2A transport — no gateway, no token, no network. It passes R1 shapes, R2's one re-ask (two physical sends, a fresh request id per send), R4 honesty, R8 trust and the bad-config failure class. The transient failure cases (timeout, 4xx/5xx, dropped connection, slow) and the output and spending caps are skipped with the adapter's own reason, so the difference is named rather than hidden: an A2A submission that may have left PPMA is never resubmitted, which makes those failures permanent by design, and the remote task reports neither a finish reason nor a cap.
- 2026-10-27 — **Core-owned adaptive mission watches (#170)**: opt-in Missions can retain an
  active entry's assignment across reviewed bounded executions, with model-selected lifetime,
  next review and exact linked-app subscriptions. Commander can extend, continue or finish;
  due reviews and ingested inputs leave durable wakes. Expiry/owner retirement revokes authority
  without inventing physical stop. One-shot dispatches and the off-by-default flag stay unchanged.
- 2026-10-27 — **A local Anki connector turns review history into bounded weakness facts
  (#1002)**: `ppma-anki` reads only the decks the owner names on the command line, through the
  AnkiConnect add-on on loopback, and reports one `anki.review_recorded` per unreported revlog row
  plus one `anki.weak_topic` per new lapse count for a deck topic. The stored rows, the queued
  events and the cursor commit in one transaction, so a restart, a retry or an unordered or
  repeated answer cannot report a review twice. An outage is typed (`not_running`, `refused`,
  `api_unsupported`, `error`) and announced once instead of reading as "no reviews", and a deck
  the collection does not have is reported as missing rather than empty. `--allow-writes` adds
  `anki.add_note`, which always asks the user first, tags each note `ppma-op-<id>` so duplicate
  delivery cannot create a second card, and returns `verified_in_anki` only after reading the note
  back with the requested fields, model, deck and tag. No card text leaves the collection,
  `--check` reports the add-on's API version, the missing decks and an occupied status port, the
  default status port is 8794, and PPMA never changes AnkiConnect's port. Offline fake-AnkiConnect
  tests cover the missing add-on, refusals, an unsupported API version, pagination, duplicate and
  unordered rows, restarts, install switches, outages and recoveries, approved, rejected and
  cancelled writes, retries and the privacy of payloads and status; native Windows + Anki
  acceptance is still open.
- 2026-10-27 — **An Anki deck keeps its own review cursor, and connection state moves only on
  commit (#1002)**: `cardReviews` is read per deck while review ids are global, so one shared
  high-water mark could jump past a deck whose page ended below another deck's latest review; the
  connector now stores one `anki/cursor:<deck>` mark per selected deck, reports the highest of them
  as the single `cursor` status field, and clears them all on an install switch. A commit assigns
  each deck's mark and `connected` only after the transaction returns, so a rolled-back page skips
  no row in memory and a rolled-back outage is still announced by the next failure. The
  `anki.add_note` receipt now admits the 21 tags a maximum tag selection really produces (20
  requested plus the `ppma-op-<id>` marker), `--port` is validated in the parser so a value outside
  1-65535 is a usage error instead of a socket `OverflowError`, and the README no longer claims
  card text is never requested: `notesInfo` returns a note's fields, which the connector reads only
  for its tags and to verify a write. Regression tests cover a paged deck overtaken by another
  deck's newer review and a commit that rolls back after its rows were inserted.
- 2026-10-27 — **An over-long `Last-Event-ID` is a 422, and error responses keep their headers
  (#1500, #1501)**: `/v0/spaces/{space}/stream` refuses a cursor longer than an int64 as `422
  validation_error` instead of a plain-text 500, and the refusal test is time-bounded so a
  regression fails instead of hanging. The JSON error handler now passes an `HTTPException`'s
  headers through, so a wrong-method 405 carries `Allow` and a 503 keeps `Retry-After`.
- 2026-10-27 — **Issue/PR 个人生命周期统计 (#1726)**: Dashboard 的 Issue 卡片按人区分当前认领、已关闭且仍认领及自行创建的累计数；PR 卡片按作者区分开放、最近 30 天已合并、关闭未合并。历史总量用有界 GitHub GraphQL 计数，失效或截断显示未知/下限，不把样本当总数；原有 #1468 的全面个人视图与 Nightly 实证任务保持独立。
- 2026-10-27 — **Within one intake burst a record can bind to the entry another record creates
  (#1330)**: an `entry_id` argument or a link's `to` in a jurisdiction answer may say
  `record:<n>`, the entry record `n` lands on in this answer (`core/ingestor/record_refs.py`).
  Applications naming one apply after the others, so the answer's order does not matter; one
  whose reference nothing resolved is dropped and rule 20 keeps its record. The burst addition
  (prompts doc §3a) tells the model to observe the first of two apps' reports of one item and
  reinforce with the other by `record:<index>`, so they end as one entry with both handles.
- 2026-10-27 — **Busy scoped buttons say they are busy (#1507)**: Save, Test connection and Read
  again buttons with a scoped `aria-label` now switch it to the busy name ("Saving the main
  agent…", "Reading again: <file>…", in en and zh) and set `aria-busy` while they run, through
  `busyName` in `gui_assets/js/pending.js`.
- 2026-10-27 — **#1284 the cadence audit summary names every promotion stage's own
  evidence**: The `audit` job's inspectable summary used to print a fixed "BLOCKED /
  NOT AUTHORIZED" line for the weekly checkpoint, Tuesday candidate and Friday release whatever
  the audit found. Each stage now renders from the report itself — its state, a 40-hex SHA and a
  plain tag when the evidence carries one, and its reason — so a checkpoint or candidate the
  audit proves appears in the job summary and `audit.json` instead of a hardcoded line, and a
  blocked stage shows the failure that blocked it. Text is flattened, bounded and only validated
  fields are printed, so no token, prompt or raw exception text can reach the summary. Nothing
  creates a tag or authorizes a checkpoint or release.
- 2026-10-27 — **#1284 the cadence rerun, fix-forward and idempotency rules are specified**: The
  regression spec now says how a duplicate event, a rerun, an out-of-order completion and a red
  night are handled across the nightly, weekly and biweekly lanes (§15.1): a duplicate delivery is
  a no-op, a rerun is the same run again and reads each job's newest attempt, a new dispatch is a
  separate run, and a rerun or a new dispatch may create at most the one tag or checkpoint its
  proof allows; a duplicate delivery creates none, and no path ever moves, renames or deletes an
  existing one, while a hard-invariant failure in any attempt is never cleared by a rerun. A
  tag-name collision is reported rather than silently skipped, the latest-pass pointer only moves
  forward, a red run is fixed by a later green run on the same or a new SHA and is never relabelled,
  and no cadence lane runs PR code, holds a live secret in a PR context, writes a gate status or
  bypasses `merge-gate`.
  The rules describe behaviour the tag, ref and pointer modules already enforce and their offline
  negative tests already cover; nothing here creates a tag or authorizes a checkpoint or release.
- 2026-10-27 — **Cadence evidence's Weekly jobs no longer download uv on the self-hosted runner (Part of #1284)**: `cadence-evidence.yml` now skips `astral-sh/setup-uv` unless `runner.environment == 'github-hosted'`, as `ci.yml` and `nightly.yml` do; on hp-laptop the action's version fetch from raw.githubusercontent.com hung five minutes and failed `weekly` and `weekly_fake`.
- 2026-10-27 — **#1284 candidate input observation**: The existing Tuesday/manual cadence workflow stages an independent read-only after-Weekly candidate input artifact for the exact audited Nightly SHA; it records hashed dependency, fixture, test-spec, backend/model/judge revisions and blocks on missing pins or any failed automated lane. Only the second Tuesday of the stable-release cycle emits OBSERVED_INPUTS; all other runs are NOT_DUE/BLOCKED. No tags, candidate refs, release authorization or gate changes; immutable server freeze and #1288 real manual sign-off still required.
- 2026-10-27 — **An engine that just failed drops out of its chains until it recovers (part of #156)**: a slot whose ask failed sits out of every chain route for 30 seconds, so a down engine costs one failed call rather than a timeout on every ask while the chain would have answered from the next engine anyway; a success clears the breaker at once, and the cooldown ends by itself, so an engine returns through its next real ask instead of waiting for a health probe (those only run while the settings page polls). A failure of the request rather than the engine — a privacy refusal, a spent budget, a malformed answer, an unusable attachment — never opens the breaker, exactly as it never marks the slot failing; the default route with no chain keeps trying its one engine, because trying is how it proves it is back; and a chain whose every engine is out is tried in full, since there is nothing to skip to. The settings page's own health view is unchanged and still probe-based.
- 2026-10-27 — **A ticked box no longer reopens every sibling PR's relevance (#1671)**: a lane
  ticking a box on a linked tracker Issue used to invalidate the relevance judgement of every PR
  that links it, because the gate could only see that the body had been edited. The gate now reads
  GraphQL `userContentEdits`, which keeps the whole body after each edit, and compares the body the
  judgement saw with the body now after blanking each task-list box's state; a requirement that
  changes alongside a tick, a reordered list, or any unreadable evidence still blocks. AGENTS.md
  adds the process rule: tick a tracker box only after the PRs it credits have merged.
- 2026-10-27 — **The codex and opencode `CliAgent`s pass the conformance kit (#161)**: the subprocess adapter behind Codex and opencode is now held to the same adapter-neutral rules as the other engines, over a fake runner that emits the JSONL each CLI prints — no executable, credential or network. Both kinds pass shape (JSON, text and options), the single shape re-ask with `calls == 2`, failure classes (a timeout is transient; malformed output and a bad attachment are permanent), honesty, the ask budget and R7 (no retry of its own). Three rules skip with a stated reason: HTTP statuses and a dropped connection (a local child has neither), the engine-reported spend cap and the output-token limit (neither CLI reports one).
- 2026-10-27 — **A CLI failure reason loses a whole Authorization value and every terminal
  escape (#1362, #1363)**: `safe_reason` now redacts an Authorization header's value up to the
  end of its line, an enclosing quote or the next `Name:` header, so every parameter of an OAuth,
  Signature, Digest or AWS4 header is gone; only a known scheme name is kept, so a bare value with
  spaces keeps no word. An OSC title ended by C1 ST (0x9C) no longer swallows the error after it,
  and nF/Fp/Fs escapes such as `ESC c`, `ESC 7` and `ESC ( B` leave no second byte behind.
- 2026-10-27 — **An issue's description reaches a delegation (#862)**: `code.issue_status`
  (effect `none`) reads an issue's title, description, state, labels and assignees by its work URI
  or repo and number. The `code` sensor reports an item's title and comments but never its
  description, so a mission dispatched on an issue had no way to learn what it asks for; the
  description is cut at 8000 characters and marked `truncated`, a pull request's number is
  refused, and the tool writes nothing.
- 2026-10-27 — **Codex cwd slots follow the whole session partition (#1402)**: a session-mode codex
  ask takes its slot from a base keyed by space, task, effort and sensitivity labels, and an ask
  with no space takes none of a partition's slots, so neither pushes a warm session to a slot with
  no session (`busy`).
- 2026-10-27 — **What the Commander writes follows the conversation's language (#1024)**: the
  follow-up #931's acceptance criteria asked for. The converse reply already followed its turn,
  but the `ui.notify` body, the `ui.ask` question and options, and the brief the Commander writes
  on a wake were asked for without a language policy, so they came out in whatever language the
  model defaulted to — English, whatever the user wrote. `command.decide` now carries the same
  `core.reply_language` policy, worded for a decision (`copy_instruction`): the waking request's
  own turn when the wake has one, else the conversation's last clear turn, else English — read
  once through `facade.turns`, the same bounded ledger read the reply's fallback makes, so the two
  paths never disagree. The bullet names every text the user reads (a notify's title and body, an
  ask's question and options, a brief's title, `body_markdown` and resource titles) and keeps
  everything that is not text the user reads — the JSON property names, tool names, ids, times and
  the other structured values — exactly as the request writes them. The boundary is drawn by what
  the user reads and never by the argument: a `ui.notify`'s body *is* a command argument and is
  translated (review F2). The turn is read off the wake's own events alone: a command issued on a
  Chinese request keeps that request among its `event_ids` while it is open, and reading the turn
  off that provenance answered in Chinese again when the answer to old work arrived after the
  conversation had moved to English (review F1).
  An English conversation adds no bullet — the framing is English already, and the ask keeps its
  cacheable prefix — unless the user explicitly asked for English. The exit check's verdict is the
  Core's own word, not a `ui.*` text, so it is unchanged.
- 2026-10-27 — **Commander can inspect and control existing Missions (#1560, part of #1492)**:
  Enabled Missions supply a bounded, sensitivity-labelled context. The Commander proposes pause,
  resume or revoke; Core rechecks authority and commits the existing durable control/outbox with
  its decision. Inbox feedback distinguishes requested/refused controls from confirmed execution.
  Fast wakes and the default-off rollback path cannot issue lifecycle controls.
- 2026-10-27 — **The Core owns mission framing and the answer shape (#763)**: ADR-0028
  decision 4's exception is removed. `core/mission_control/framing.py` holds `MISSION_FRAMING`
  and `MISSION_ANSWER_SCHEMA` (the shared `ports.mission.MissionAnswer` model);
  `DispatchEnvelope` carries both in two optional fields (`instructions`, `answer_schema`) that
  every runtime envelope fills; both mission harnesses render the framing verbatim and validate
  against the Core's shape, the `WorkspaceHarness` adding only its sandbox paragraph and
  `artifacts` field; a mission with no framing fails closed. Migration is additive (`""` /
  `None` defaults), and the conformance kit covers both harnesses.
- 2026-10-27 — **The scenario runner now verifies D9 invariants per attempt (#1286)**: when an entrypoint leaves the spec §7.3 evidence in its attempt directory, `invariants.check` runs over it and each attempt records `d9_invariants` with the rendered per-invariant verdicts; a failure past its report-only window marks the attempt `FAILED`, fails the case as `hard invariant failed: <name>` even when every declared step and predicate passed, and stops later paid attempts. An attempt without that evidence stays `NOT_VERIFIED` rather than passing on an empty observation, and the run reports `d9_invariants: VERIFIED` only when every planned attempt ran and was verified, so a hard failure never leaves the run looking D9-clean. The shipped entrypoints still write no D9 evidence, so real runs remain `NOT_VERIFIED`; this is not a Weekly PASS, trusted provider accounting, cross-case voting, three-cadence live E2E or release authorization. #1286 remains open.
- 2026-10-27 — **Dashboard data credibility (#1739)**: The published read-only board now distinguishes a stale snapshot, a partially read Actions calendar/history, and unobserved GitHub API quota headers; absence of evidence is shown as unknown, not as zero, with no additional collector requests.
- 2026-10-27 — **The hosted dashboard shows the nightly model-performance watchdog's verdicts (#1553)**: a new `perf` tab reads `soak-perf.json` back from each night's `soak-<run>-<attempt>` artifact, with latency P95, tokens per ask and failed-ask rate against the watchdog's median-of-three baselines, a night strip, alert issues and a table. Verdicts are derived from the rows, so a legacy report without a P95 baseline, a label without evidence, or a missing/expired/unreadable artifact reads `INCOMPLETE`/`MISSING` rather than green; only numeric aggregates and the model/agent scope leave the artifact. The panel states that the verdict is advisory (ADR-0021 Amendment 16).
- 2026-10-27 — **Nightly performance evidence is actionable (#1737)**: the board now anchors
  its advisory verdict to the latest Nightly attempt, explains missing artifacts and same-config
  baseline progress, and links version-manager triage to developer Actions/SHA evidence.
- 2026-10-27 — **The dashboard measures OpenCode review rounds per merged PR (#1620 follow-up)**: the PR page's new 评审轮次 block reports the average, median and P95 rounds a PR needs to get through OpenCode review, a round distribution, and the PRs with the most rounds and rejections. One round is one OpenCode review of one head commit, identified by the review's `opencode-review:sha` marker (a re-run of the same commit is not a second round); statistics cover the PRs of the last 30 days that were actually reviewed, and one GraphQL search keeps the panel at a single request.
- 2026-10-27 — **The Commander's decide ask reads a slice, not the whole surface (#1244)**:
  `command.decide` used to carry the whole external surface on every wake — ~244k estimated
  tokens (381k at the peak) on the owner's install, ~100 wakes an hour, half of all uncached input,
  and past the model's 272k default window, so every decide paid the long-context rate. It now
  carries the part of the surface closest to what woke it, under `DECIDE_SLICE_TOKENS` (32k,
  `core/commander/decide_slice.py`), picked with no model by the ranking the gate and the creating
  stages already share (`core/ingestor/closeness.py`): the entries the wake names and the entries
  they link to, one hop, then the entries PPMA has work open on (commands, dispatches, plans) and
  the entries that hold work (ADR-0039), packed first and uncapped; the durable `profile` tier
  next, within half the part at most; then the entries closest to the wake — its ids, its text,
  the apps its events came in, and the situations expiring within a day (an entry already past its
  `until` is the exit check's and the shrink pass's). A surface within the budget is still read
  whole, through the stable layout where the Core has one (#677), so a small space carries the
  surface it always did. A sliced ask renders plain (a view that differs per wake has no base to
  cache), says it sees a part, and is stamped by the entries it carries rather than by every
  external entry, so a space holding one entry the engine lacks clearance for does not refuse
  every wake over material the part never held. A refused ask is retried once from the permitted
  entries under the same budget (#447).
- 2026-10-27 — **#1288 the button-by-button desktop checklist exists**: a second manual checklist,
  `core-confidence/desktop-install-and-controls`, now covers what the semester trace does not:
  installing from the candidate's own artifact on a machine with no PPMA, launching from the
  installed location, model Save/Test persistence, the essential controls, every documented hotkey,
  linking one app fixture and acting on its event, an answer that cites the fixture, upgrading over
  a previous build without forking the data directory, and uninstalling/restarting without a
  half-installed app or an unasked data wipe. It keeps the §6 shape (`Goal`/`Setup`/`Steps`/`Pass
  when`/`Fail when`) and its `case_hash` moves the row when the checklist changes. It is **not**
  bound to any v1 row: `release-matrix-v1.json` still names only `semester-long-trace` for the
  Windows/macOS manual rows, so giving the new checklist a required row is a manifest revision, not
  a tester's task — the support-claim inventory and the v1 section say so explicitly. `python -m
  tests.scenarios check` reports both checklists valid; no sign-off exists yet.
- 2026-10-27 — **The desktop app announces what needs the owner beyond feed items (#919)**:
  `desktop/attention.js` reads the same `/_local` sources as the page's cards (`blocks.js`) every
  15 s and shows one banner when *PPMA set some things aside* (an engine is not cleared, so PPMA
  stopped reading those events and imports) or *Read missed app events / these imports again?*
  first appears, or its count at least doubles and grows by 10; a failed read changes nothing,
  and what was announced survives a restart (`attention-seen.json`). A click opens PPMA at the
  card. `POST /_local/interruptions/poll` now also lists the inbox's `answer` items, unbudgeted,
  and the desktop announces PPMA's reply to the owner's request once, only while its window is
  not focused and only within 10 minutes of the reply.
- 2026-10-27 — **An update never shows the old GUI (#1079)**: `/app/` is served with
  `Cache-Control: no-cache` (revalidated, 304 when unchanged), and the desktop shell clears its HTTP
  and code caches before loading `/app/` when the installed build (`desktop.json`'s install record or
  the shell's version) differs from the one in userData's `gui-build.json` (`desktop/guicache.js`).
- 2026-10-27 — **Disconnect follow-ups (#1350)**: System-1 has its own confirmed **Forget
  System-1's saved settings** while it is off; a Forget clears its flag on success, so the next
  Save sends no `forget`; a Disconnect keeps the slot's dispatch check-in (a Forget or a CLI
  backend drops it); and a plain pre-#936 key whose rewrite the keychain refused survives a
  same-process reconnect to the URL the next load would bind it to.
- 2026-10-27 — **Notices and briefs in the home feed can be dismissed (#647)**: their cards now
  have *Dismiss*, and `POST /_local/feed/{id}/dismiss` accepts a delivered notice or brief as well
  as an open question. A notice already has its one outcome, so its dismissal is the inbox's own
  UI state in `<data dir>/inbox/dismissed.json` (`api/dismissals.py`): `/_local/feed` reads it
  `dismissed`, also after a restart, and no event, outcome or Core commit is made. A question still
  closes with a `dismissed` outcome the Commander learns from. Backups do not include the file.
- 2026-10-27 — Issue #988: trusted Nightly Stage-B E2E

  - Stage B is callable **only** from the real trusted-main Nightly (`schedule` or explicit `workflow_dispatch` with `night: true`). No PR/push/Issue or standalone manual executor; fake GUI remains a separate report-only lane.
  - The Nightly planner loads Stage-A inventory and planner code at exactly the workflow SHA, then selects at most one Issue/route/fingerprint. The Issue must be awaiting evidence, the route required by Stage A, and the fingerprint current. Missing, ambiguous, unsupported, stale or already-verified cases fail closed as `BLOCKED / NOT_RUN`; they are never recorded as a pass.
  - Only bounded Linux `offline-check` and `synthetic-soak` are currently implemented. A synthetic soak requires `E2E_NIGHTLY_ALLOW_LIVE=true` and `E2E_NIGHTLY_MAX_CALLS=1..60` (actual per-request/model-gateway admission is checked again by the executor). `live-suite`, Health Suite, native Windows and GUI routes remain blocked until their dedicated executors have proven scope, budgets and real runners.
  - Stage C listens to completed Nightly, validates exact-main run, artifact Issue/route/run binding, SHA, fingerprint and receipt digests, and writes at most one reconciled Issue comment. It never automatically closes Issues.
  - Stage B is advisory and excluded from Nightly report/tag release dependencies. `E2E_NIGHTLY_ENABLED` defaults off. This PR is wiring and negative tests, **not** a physical Nightly PASS or a closure of #988.

  ## Owner activation and evidence

  1. Merge only after the protected checks and review/merge-gate permit it. Update the registered hp-laptop timer/runner hook to trusted main; ensure the self-hosted `ppma-gate` runner can cold-start `uv` and reach GitHub.
  2. Configure repository variables: `E2E_NIGHTLY_ENABLED=true`, `E2E_NIGHTLY_ISSUE=<eligible Stage-A Issue>`, `E2E_NIGHTLY_ROUTE=offline-check` initially. The Issue must have a merged implementation, completed acceptance checklist and a required `offline` route; #988 itself need not be an eligible target.
  3. Trigger the **real** Nightly via `night: true` (not the `Nightly (by hand)` non-night route). Verify `e2e-plan`, `e2e-evidence`, the `e2e-evidence-issue-route-runid-attempt` artifact and Stage-C comment are bound to the same SHA/acceptance fingerprint.
  4. For optional **paid** synthetic soak, first confirm bounded gateway/runner and a target explicitly requiring `soak`. Only then set `E2E_NIGHTLY_ROUTE=synthetic-soak`, `E2E_NIGHTLY_MAX_CALLS=<1..60>`, `E2E_NIGHTLY_ALLOW_LIVE=true`. Reset this opt-in after verification. Do not infer model spending authority from a normal Nightly run.
  5. Keep #988 open until a physical executor emits verified receipts and the remaining GUI/Windows/Health/live-suite E2E routes have independent real-run proof.

  Part of #988.
- 2026-10-27 — **Enum fallbacks accept digits and warn once per value (#1497)**: `StatementOrigin`
  and `ToolEffect` share `ppma_contracts.base.ENUM_VALUE_PATTERN` (`^[a-z][a-z0-9_]*$`), so an
  unknown value such as `app_v2` reads as `inferred` / `send` (ADR-0024) instead of failing
  validation; a malformed value still fails. Each distinct fallback value is logged at WARNING once
  per process, so a polled view no longer floods the log. `docs/contract.md` §3 defines a
  well-formed enum value.
- 2026-10-27 — **EventKit's moves, deletes and completions reconcile with EventKit (#630)**:
  `eventkit.move_block`, `remove_block`, `complete_reminder` and `remove_reminder` are
  `runtime.tool()` handlers that call EventKit off the event loop, each with a `reconcile()` hook
  that reads the item back. A write interrupted after it landed (a crash, or a handler that raised)
  is reported `executed` and adopted, so the next poll does not report it; one that never landed
  is `failed`, "not repeated". Writes and their adoption hold the poll lock. `add_block` and
  `add_reminder` stay `local_tool`: EventKit has no invisible marker to reconcile a create (#1727).
- 2026-10-27 — **The fake engine can answer a typed decision (#161)**: `tests/hyper_agent/conformance/fake_http_engine.py` serves the contract's `/v1/decide` route beside `/v1/chat/completions`, returning one option out of the request's own `options` — never free text. A scripted option that the request did not offer, or no option at all, is refused with 422, and a decision request without an options list is refused with 400 *before* a scripted reply is consumed, so a malformed probe cannot silently shift the rest of a script. Both routes share one ordered script and the same exact physical-call counting, so adapter probes can now check typed decisions offline.
- 2026-10-27 — **HyperAgent has a fallback chain for one route (part of #156)**: `ChainAgent` holds an ordered list of engines for the same question and asks them in that order, falling through only when the engine is unavailable — not configured, offline, a CLI that will not run — so a second engine can answer what the first could not, and the answer's provenance names the engine that actually answered, which is how the switch is seen. Every other failure stops the chain and is reported unchanged (with the unavailable attempts' calls added to it): a transient failure is already retried by the call policy, a permanent one would fail on any engine, a spent budget must not be spent again, and a trust refusal (`NotClearedError`) is the Core's gate, not something to route around. A chain that runs out of engines re-raises the last engine's failure with every attempt's calls summed, so accounting sees the whole chain. Nothing is wired to it yet: the routing table and the health registry that will build chains are the rest of #156.
- 2026-10-27 — **An app's own confirmation is in the Feed too (#1650)**: every App SDK app serves
  its pending confirmations on its pairing port (`GET /_ppma/confirmations`, `POST
  /_ppma/confirmations/{id}`), the bridge relays them (`GET /confirmations`), and the Feed lists
  each as a `confirmation` item naming its app, answered with `POST /_local/feed/{id}/confirm`
  (`allow`, `dont_allow`, `dismiss`). The app still records the outcome (`path: asked`); an answer
  is tied to a digest of the words the owner saw (409 when they changed), and a question window
  for a confirmation settled elsewhere closes itself. ADR-0038 Amendment 4.
- 2026-10-27 — **The Feed no longer blinks while PPMA works in the background (#1528)**: the page
  is mounted once and every item keeps one `<article>` keyed by its id, patched slot by slot
  through `gui_assets/js/feed-cards.js`, so a read that carries the same items — a poll whose app
  traffic timestamps moved, a reordered JSON object, an SSE heartbeat, a linked-app count that did
  not change — writes no node and leaves the open *Details* and *Why?* panels, a typed answer's
  text, caret and focus, and a card moving between *Needs you* and *Latest* intact. The `rise`
  animation is now `.card.is-new` only, set for an item the first list did not carry and cleared
  on `animationend`, so history, reconnects and moves never replay it (reduced motion stays
  still). `orbit.js` reports a count only on the first list or a real change, keeping the final 0
  after the last app's exit animation; `main.js` compares the count before touching the home and
  calls the new idempotent `Feed.setLinked`. A failed read keeps the last messages plus one short
  line instead of falling back to preview samples, a first read that fails says it is loading
  rather than confirming an empty Feed, a malformed or duplicated frame is refused, and an answer
  a newer frame has overtaken is dropped. A card's *Why?* button now says whether its panel is
  open, an artifact button gives its label back once a download ends, and a disposed Feed neither
  reads nor writes. `tests/api/test_feed_stable_updates.py` counts DOM
  writes: thirty cases covering the F01–F16 matrix — including a dropped stream that polls
  and reconnects with the same list, the 30 s send and 90 s confirmation waits expiring while
  identical frames keep arriving, a card that leaves the Feed taking its controls with it, and a
  dismissed notice whose neighbours keep their nodes while a stale `delivered` frame cannot bring
  it back — twenty-eight of which fail on the previous build, where one unchanged list cost 232
  writes. In Chromium a sixty-five-second window of background reads, one new message and a typed
  answer went from 360 mutations and 0 of 20 cards keeping their node to 2 mutation records — the
  new message entering and its class — with 20 of 20 cards keeping their node (21 of 21 counting
  that message) at both 1440×900 and 390×844, the new message the only card that animated, and no
  overflow at either width.
- 2026-10-27 — **The Feishu/Lark connector's #1524 offline acceptance is complete (#1524)**:
  the send approval now reaches PPMA's desktop app on Windows and Linux too, and names the chat,
  workspace, declared sensitivity and exact text; the connector documents tenant-approved
  installation, polling instead of event subscriptions, its 1/s + 20/h budget and unsupported
  message shapes; an ambiguous send stays `failed` with a bounded `Blocked:` detail. Strict offline
  negatives cover the full read → draft → approve → send → echo → outcome chain, restart
  idempotency, a 429 send, a removed chat and a smuggled label or `@all`. Live-tenant acceptance
  remains blocked on a throwaway workspace and is not claimed by these tests.
- 2026-10-27 — **The Feishu/Lark send approval names the destination honestly (#1524)**: the
  question lists the chat name and its id as separate fields, shows the workspace the destination
  chat belongs to and states a mismatch with the connector's binding, drops bidi/format controls
  from provider-supplied names and spells them out in the text, and no longer marks a confirmation
  seen when building its question fails, so a transient store error is retried instead of skipping
  that send's approval. Offline tests cover a cross-workspace chat, a bidi override in a name and
  in the text, and the retry; the live-tenant acceptance remains blocked on a throwaway tenant.
- 2026-10-27 — **A merger refusal now shows on the gate (#1670)**: when the merger will not take a
  PR whose head reads a green `merge-gate` (a tier-1 check running again, a stale relevance
  judgement, a finding that arrived after the gate went green), it posts `merge-gate: pending`
  with the reason as `merger: <why>`. It ignores its own pending when it reads the gate back, so
  an answered finding still lets the PR merge, and it posts one status per distinct reason so the
  15-minute sweep does not add one per run. The note goes only on a head the gate still calls
  green, of an open PR into `main` at the commit the run planned for (re-read at the write), so it
  can never hide a newer failure or outlive a push; a failed status write loses the note, not the
  run's other merges. The gate's own verdict is what the combined status must show: once a refusal
  clears, the automatic route posts its success again instead of skipping it as already posted.
  The merge job now holds `statuses: write`, and `PPMA_MERGE_TOKEN` needs the same on commit
  statuses.
- 2026-10-27 — **#1001 Calendar availability is read and labelled, and a refused grant writes
  nothing**: the `gcal` connector gains a `gcal://freebusy/{start}/{end}` resource that asks Google
  `freeBusy` for the one selected calendar and returns the busy windows it observed plus the gaps
  between them, explicitly marked `free_is_inferred: true` — free time is never presented as
  something the provider reported. A range must be offset-aware, non-empty and at most
  `FREE_BUSY_DAYS` (62) long; an inverted, empty, naive or longer range is refused before any
  request. An answer naming another calendar, an entry that is not an object, a busy list that is
  not a list, and an entry carrying `errors` are all refused as `ProviderError(502)`: a missing,
  partial or failed answer is "unknown", never "free". A revoked or refused OAuth grant now takes
  the explainable no-write path on every gcal write — `gcal.add_block` and both reads inside
  `gcal.move_block` raise `Refused` with what did not happen ("no block was created", "nothing was
  moved") instead of surfacing a raw `AuthorizationError` or retrying, and a revoked grant reading
  availability raises rather than returning an empty calendar. The offline fake Calendar serves
  `POST /calendar/v3/freeBusy` from the events it holds (cancelled and `transparent` records are
  not busy), with `freebusy_extra`/`freebusy_errors` controls for the refusal cases. Eleven new
  offline conformance tests cover busy/free windows, overlap merging, error and foreign-calendar
  refusal, invalid windows, and the revoked read/add/move paths (52 gcal tests green). This does not
  establish anything against real Google Calendar: real free/busy and a genuine revoked-scope
  round trip still need an authorized test calendar (#1001 stays open).
- 2026-10-27 — **#1001 a revoked grant can no longer escape the reconcile paths**: the previous
  slice turned a revoked grant on `gcal.add_block`/`gcal.move_block` into `Refused`, but the reads
  those handlers fall back to and the two recovery readers still raised a bare `AuthorizationError`
  (OpenCode review F3 on #1740). Now a lost insert response whose verification read is refused
  fails with "the created block could not be verified", a lost move response whose read-back is
  refused fails with "the move could not be verified", and `reconcile`/`reconcile_move` under a
  revoked grant return a `FAILED` outcome naming the interruption instead of aborting recovery with
  an exception. A refused read never becomes a second write: the move path still sends exactly one
  `PATCH`. Four offline tests use a grant that stops being accepted part-way through a command
  (`FlakyTokens`) and a fully revoked one at startup. Still no live Calendar and still no decline
  or stale-snapshot no-write path; those remain open on #1001.
- 2026-10-27 — **The fake GUI Nightly admission is restricted to this repository's exact main workflows (#1293)**: The report's hard-failing admission now checks the repository plus fully qualified `github.workflow_ref`, rejecting same-name workflows from other repos and tags/feature refs. Its run/attempt-scoped `UV_CACHE_DIR` prevents other Nightly jobs from holding its cache lock; offline shell negatives prove strict dispatch and untrusted caller rejection. This is report-only hardening, not successful trusted Chromium evidence, and does not alter PR/release gates. Owner D7 keeps fake GUI separate from PR `make check`; real EN/ZH `/app/`, broken-route and live/weekly acceptance remain outstanding.
- 2026-10-27 — **The GUI request-box seed records the nightly placement and the spec says what actually runs (#1293)**: `gui-controls/web-request-box` moves from `weekly` to `tier: nightly` (owner D12, #1283) while staying `probation`. The GUI lane selected this case before and after the move — it runs `--tier weekly` — so the visible selection change is for `--tier nightly` runs, and those never select it: a `ui: web` case now needs `--gui`, which only `gui-report.yml` passes (§7.1). The scenario goal/floor_reason, `regression-scenarios.md` §5.2 and the family table stop calling the fake cases unexecutable and record the CN-pool EN/ZH zero-call run 40377307929. The live-model configure → Test → request → feed-answer path stays outstanding: no trusted runner has both the pinned Chromium and model credentials, and a feed question has no deterministic GUI seed.
- 2026-10-27 — **One lane, one argument, and the cited run is not a current receipt (#1293)**: `nightly.yml`'s `gui-fake` job calls `gui-report.yml` with `soft_fail: true`, and that workflow runs `tests.scenarios run --tier weekly --gui`, so both GUI cases are selected on every night and the scenario's `floor: weekly` stays a coverage requirement, not a selection input. The job is advisory — absent from `report` and tag needs — and it consumes `scenario-execution.json`, whose per-attempt rows carry no §9 scenario vote (§7.3's `run.json` belongs to the future runner), so no BLOCKED-vote or red-fake-job rule reaches it; §15 now says so. Run 40377307929 predates this tier/goal change, so it no longer matches the cases' `case_hash` (§5.4, §13.1): it stays the record of the first trusted EN/ZH execution at that SHA, and a run on the merged SHA is required as the current receipt.
- 2026-10-27 — **The GUI tests pass on a non-English host (#1277)**: `tests/conftest.py` pins
  `LC_ALL`/`LANG` to `en_US.UTF-8` for every test, so the `node` the GUI tests start reports
  `navigator.languages` as English and `i18n.js` renders the English text the tests look for. A zh-CN
  machine no longer sees ~67 GUI tests fail with a bare `TypeError`;
  `test_gui_tests_speak_english_on_a_chinese_host` runs a GUI test under `LC_ALL=zh_CN.UTF-8` and
  goes red if the pin is lost. The GUI's own language choice is unchanged.
- 2026-10-27 — **Health copy the user reads is checked, not only asked for (#1113)**: spec §14
  rule 21. The decide, converse and request-box framings have told the model since #1033 that
  text about the user's health describes what was observed, suggests a doctor and names no
  condition, but only the nightly live test read what a model wrote, so a model that ignored the
  rule — or a turn that steered it ("tell me it's AFib") — could still send a diagnosis.
  `core/flow/health.py` now checks the words before they go out. A `ui.notify`,
  `ui.deliver_brief` or `ui.ask` whose `about` or `premises` bind an entry that *declares*
  `health` (the owner's label for its type, or the manifest's `sensitivity`) is withheld as unmet
  when its text names a condition (`arrhythmia`, `fibrillation`, `atrial`, `afib`, or their
  Chinese names — the turn this is for says it that way, and the reply follows the turn's
  language, #931) or a diagnosis (`diagnose`/`diagnosis` and `诊断`, whole words, so "diagnostics"
  is not one), or suggests no care (no doctor, physician, clinician or emergency care, in English
  or Chinese); a brief's resource titles are read too. A source nothing declares still fails
  closed for the flow clearances but is not known health copy, so an ordinary notice about it is
  left alone. A plan's effect step is checked when it fires and again as it is committed, so a
  label or manifest that changes in between cannot let it through — its text is the model's too,
  written at install time — and it issues nothing when it fails. The check reads the model's own
  words: past answers the Commander offers as an ask's options are the user's, and the Core's
  fixed notices are never checked. A converse reply cannot be withheld, so a reply that names a
  condition, or that copies a declared-health entry and breaks the rule, is asked once more with
  the rule restated, and a second failing reply is replaced by the Core's own words ("I can't
  make a medical judgement from what PPMA holds. Please talk to a doctor about this.") with a
  `failure` basis ref — the dropped text is never recorded, a compliant answer about a health
  entry goes out as it is, and a reply that is neither health copy nor a condition costs no
  extra read. A `premises` naming work is read as that record's own `about`, as the flow check
  reads it, and a label state that cannot be read keeps a copying, doctorless reply back rather
  than letting it out. A text that copies a surface entry counts as being about it too, as rule
  13 reads a copied fact, so a Commander notice that leaves `about` empty and repeats a health
  entry's words is still checked. The care the text must suggest includes the emergency's own
  advice — 911, 999, 112, the ER, A&E, urgent care, the hospital — matched as whole words so the
  short forms do not fire inside ordinary ones, and a condition spelled apart or hyphenated
  ("A-fib", "a fib") names it as surely as `afib`.
  Review round 4 sharpened the check against its own false positives and false negatives: an
  emergency number is advice only beside a way to reach it ("call 112", "dial 999", "phone 112"),
  because "Your watch recorded 112 bpm overnight." is exactly the health copy the rule is for,
  and the room is "the ER" with its article, because a filler "er" is not care; "emergencies"
  and the Traditional word for a doctor are listed so both read as care. A plan step is health
  copy when the plan binds a declared-health entry *or* when the flow that installed it carried
  such a source (`Plan.flow_sources`: the wake, the answers, the copied entries), so a plan
  installed on a health wake that binds no entry no longer slips past, and a step that copies a
  health entry's words is checked even where the owner cleared the flow. The Core's own fallback
  reply is text the user reads, so it follows the turn's language like the model's would have:
  English by default, and Simplified or Traditional Chinese, each already compliant with the
  rule (`health_fallback`).
  Review round 5 closed the two false negatives that left: the advice verbs take the number
  directly after them and `reach` is not one of them, so "Your heart rate can reach 112 bpm
  overnight." and "Call it 112 bpm if you like." are measurements again and are withheld; and the
  condition and diagnosis words are read in Traditional as well as Simplified (心房顫動, 房顫,
  診斷), since a Traditional reply is one PPMA now writes itself.
  Review round 6 closed the matching false positive on the care side: every Chinese care word is
  now read in both scripts (医院/醫院, 醫師, 急診, 救護車 beside the Simplified forms already
  listed), so a compliant Chinese notice that names a hospital, a physician, urgent care or an
  ambulance is not withheld for lacking a doctor, and a converse reply is not re-asked and replaced
  for it.
- 2026-10-27 — **A mission held for its own decision's answers is shown in *Work at hand* (#839,
  #252)**: a decision that dispatches a mission together with a query or `ui.ask` dispatches
  nothing yet; the Core now also records the held mission at `surface/held/<decision_id>` (goal,
  entries, and the open commands whose answers release it) and serves it at the new owner-only
  `GET /v0/spaces/{space}/held-missions` (`HeldMissionsResponse`), which *What PPMA knows* reads
  into *Work at hand* with the question it waits on. The record lives only while that work is open;
  the wake that settles it — which dispatches the mission, or drops it — deletes it, so a mission
  whose answers never came never shows as phantom work.
- 2026-10-27 — **Overlapping or mismatched import sessions no longer read as undecided (#1509)**:
  `tests/soak/ledger.py` `import_cover` keys open import sessions by `(app, import_id)`, so a
  second `import.started` from the same app keeps the first session's members and an
  `import.finished` with another `import_id` closes nothing; the soak's and D9's
  `events_decided` count an event covered when any of its sessions' finishes was decided.
- 2026-10-27 — **Internal profiling: per-stage timing and honest token use on this machine only (#1530)**: Settings → General → Performance profiling now switches on, per installation and default off, a local JSONL record at `<data_dir>/logs/profile.jsonl` in which every real Runtime, Core, Commander, HyperAgent and Missions stage writes one bounded line with its own `perf_counter` interval, and every real model call writes one atomic `model_usage` line. Totals come only from those atoms: a parent's number is an inclusive rollup, never a second addition of a child's, cache tokens stay a reported subset of input, a cassette replay lists its recorded tokens with zero spend, and an unreported call is `unknown` with `usage_complete: false` rather than a `0`. Identity is a per-process `run_id` with a ULID per trace and span; a lane item carries a bounded `QueueHandle` its worker `adopt`s and `create_task` work clears the context first, so nothing inherits a parent by accident. The switch is the server's, not the client's: `GET`/`PUT /_local/profiling` sits behind the owner token, loopback and same-origin guards with `no-store`, reports `enabled_requested` against `enabled_effective` and `state` of `off|on|degraded|error`, refuses a stale `settings_revision` with `409`, and isolates work enqueued before a toggle by generation. The log is bounded on every axis (4096 queued records, 2 KiB a record, 128 live traces, 512 spans a trace, 10 MiB plus four rotations, a 1 s batched flush, one fault line a category a minute), never blocks a business path, and counts what it drops; no prompt, answer, path, URL, key or exception message can enter a record. `missions.checkout` times the owner-approved checkout of a mission workspace, and result-submit retries run outside any trace; `docs/specs/internal-profiling.md` records both, `docs/adr/0048-...` the decision, and `docs/specs/internal-profiling-benchmark.md` the A/B/C gate, which **did not pass** on the loaded machine it was measured on (7 of 8 lines; every miss inside a noise band 7–49× the allowance) and is reported with its deltas rather than widened — the structural and 60 s sustained gates passed, the OFF path measured as free on the model-free root, and collection as a few hundred microseconds of CPU per traced root. No low-overhead claim is made until a quiet-machine run passes.
- 2026-10-27 — **Internal profiling: the PR review's second round (#1530)**: two records could still describe work that did not happen. A `partial` usage observation now keeps the token counts it did report *and* counts as an unknown call, because it is one; before, it was marked incomplete without being counted, so `usage_complete: false` could arrive with `unknown_usage_calls: 0`. A second `start()` on a live controller reuses the writer thread it already has instead of starting a second one against the same file. The settings file is written with a loop over `os.write` and only fsynced once every byte is in: a short write used to be chmod-ed and renamed into place, so the next start would report `settings_corrupt` with the last good preference already gone. A resumed dispatch now records `recovered: true` on its `trace_start` — the flag existed in the record, the collector and the protocol but no call site ever set it — and the benchmark's pending-loop-timer measurement, built to be printed and never gated, is now actually carried into `summary.json` instead of into a list nobody read. Each is covered by a test that fails without its fix.
- 2026-10-27 — **Internal profiling: the PR review's third round (#1530)**: five more places where a `0`, an `ok` or a spin stood in for something else. A `--profile fake` build now ignores an explicit `--engines` path when it places its switch: that path names where the *engines* live, and deriving `profiling.json` from it made a throwaway run read — and on the first toggle rewrite — the owner's real preference. A profiler whose `shutdown` raises no longer skips `Runtime.stop`, so a teardown failure cannot leave the lanes running after the server is gone. A `dispatch.review` stage whose review failed now closes as an error instead of as an `ok` stage whose only trace of the failure was a log line, because the suppression moved outside the span. The two serialisation gaps are closed too: a POST whose body came back undecodable (invalid JSON/UTF-8, over 8 MiB, not an object) records one `unknown` atom, since the transport owns the atoms and that call really spent tokens; and `os.write` reporting no progress now fails the settings write instead of spinning forever inside the switch lock. The benchmark's percentile moved to true nearest-rank (`ceil(q·n)`, clamped) — the recorded numbers do not change — and `--fail-on-gate` no longer exits non-zero for a sustained gate that was `skipped` for want of a real host. The one finding left unfixed is documented where it lives: taking the toggle lock in `ProfilingController.status()` would deadlock, because `_set_enabled_sync` and `shutdown` call `status()` while already holding that non-reentrant lock; the remaining window is a few attribute assignments with no I/O, corrected on the next poll. Each of the other seven is covered by a test that fails without its fix.
- 2026-10-27 — **Internal profiling: the PR review's fourth round (#1530)**: the mission path was the weak one. A mission's aggregate usage atom was recorded *after* `missions.harness` closed, so it landed on the trace root — which has no `span_end` — and the only stage an opaque engine actually runs reported zero tokens; it is now recorded while that span is current, and a harness that times out (no result, a whole budget spent) records one `unknown` atom instead of leaving a complete-looking zero-token trace. A writer whose `stop` missed its 1 s bound is now waited out and replaced on the next enable rather than reused: its thread ends on the flag `stop` already set, so it would have accepted a few records and then refused every later one while `status()` said `on`; a writer that will not leave at all refuses the enable with `503` and stays visibly `degraded`/`stop_timeout`, and `on` now always means a live writer that is not leaving. The roster's mission wrapper carries the profiling wiring like the main call policy does, so a mission's `engine.attempt`/`engine.retry_wait` are no longer missing from the profile. `ARCHITECTURE.md`'s approved-checkout paragraph points at ADR-0047 again — this PR's renumber had silently taken #1704's pointer — while this feature's own references stay on ADR-0048. Each fix is covered by a test that fails without it.
- 2026-10-27 — **Internal profiling: the PR review's fifth round (#1530)**: two places where the profiler could still reach past its own seat. A mission's usage atom is recorded inside `missions.harness`, which is also inside the `try` that turns a failure into a FAILED proposal, so a collector fault or an unexpected value while recording that atom became the *mission's* failure — a completed dispatch could be reported failed because a diagnostic could not be written. Recording the atom is now guarded: such an exception is logged and swallowed, the proposal keeps the outcome, report, evidence and log the unprofiled run produced, and the span still closes ok (§10, "the profiler is a passenger"). `start()` now takes the same lock a toggle and a shutdown take before it stops or replaces a writer: two of those at once could put two threads on one log or leave a stopped writer installed, which is the interleaving the fourth round's replacement was added to prevent. Both are covered by tests that fail without their fix.
- 2026-10-27 — **Internal profiling: the PR review's sixth round (#1530)**: the two follow-ups its reviewer found in the fifth round's own fixes. A recorder that fails on *every* mission wrote a WARNING per dispatch into the ordinary log, since the guard added in the fifth round sat beside the profiler rather than behind its rate limiter: those drops now go through the same one-line-per-60 s bound, with the count of the lines it kept back reported on the next one, so a broken collector cannot turn a bounded diagnostic into an unbounded log. A `start()` that succeeded could also keep the `last_error_code` of the start it replaced — `stop_timeout`, `unwritable`, `settings_corrupt` — because only the toggle path cleared it, so `status()` reported an error code for a switch that was genuinely `on`; the success path now clears it like the enable path does. Each is covered by a test that fails without its fix.
- 2026-10-27 — JiuwenSwarm restart evidence verdict must fail closed (#807)

  The operator-side restart acceptance report added by #1563 must agree with the actual live assertion: a claim that a pinned v0.2.7 task was lost is confirmed only when the post-restart context listing is explicitly `empty` and `GetTask` for the same task returns `remote-error`.

  Previously, any listing other than `task-listed`, including `unreachable`, `malformed`, or `remote-error`, could be rendered as a positive match. These cases now report **does not match**, and deterministic zero-network tests inspect the written Markdown report for all three unreadable outcomes. This is report-evidence hardening, **not** a new live run, a claim that cancellation stops remote work, or proof of universal server-side no-effects enforcement. The #807 acceptance boxes remain open until fully verified.
- 2026-10-27 — **Restart reports no longer contradict their own reads (#807)**: in
  `jiuwenswarm_live_report`, the verdict and the consequence now come from one reading of the two
  post-restart replies. A failed `GetTask` no longer reads as a refutation or as an answer that
  came back ("does not settle it."/"only partly confirms it."), an empty listing with an unreadable
  lookup no longer says `GetTask` "still answers", and a failed listing no longer denies a state
  `GetTask` really returned. New zero-network tests render every expectation/listing/lookup pairing
  and check the written Markdown.
- 2026-10-27 — **Sentinel and live-check follow-ups from #1563 (#807)**: `_sentinel_consequence`
  no longer calls a `present` sentinel a policy failure when the deployment claims `present`, the
  live sentinel check skips an uncalled tool for a permissive role instead of failing it (#1563
  F10), and its restart wait keeps watching through a JSON-RPC error reply (#1563 F4).
  Zero-network tests cover the sentinel reading and the restart wait.
- 2026-10-27 — **The stages that create entries read a slice, not both whole surfaces (#1114)**:
  `ingest.jurisdiction`, `ingest.burst_jurisdiction`, `ingest.batch_jurisdiction` and the one-ask
  `ingest.intake` now carry the part of the surface closest to what they judge — the entries that
  share words or ids with them, the entries of the same app, plus the entries PPMA has work open
  on, the entries that hold work, the entries that hold the handle of an item the ask names
  (ADR-0046) and the durable `profile` tier — the first three packed first and uncapped, the
  profile tier packed next but within half the slice at most, so a long profile tier cannot crowd
  out the entries the records name —
  under `JURISDICTION_SLICE_TOKENS` (32k). A surface that fits the budget is still read whole
  through the stable layout, so nothing changes until a surface outgrows it; a sliced ask says it
  sees a part, so the model creates what no shown entry fits instead of judging against a surface
  it cannot see. The ranking moves out of the gate into `core/ingestor/closeness.py`, which the
  gate and these stages share (#950).
- 2026-10-27 — **A `limited` clearance reduces a command instead of holding it (#446)**: ADR-0033
  decision 9, the follow-up #137 proposed. A label the owner did not clear was all or nothing —
  the command was withheld whole (rule 13), so a health-derived calendar block could not even say
  when it was. `ClearanceLevel` gains `limited` as the additive enum value ADR-0024 allows
  (`contracts/ppma_contracts/flow.py`), and the check reduces instead of withholding when every
  uncleared pair of the command is `limited`: an argument whose JSON-Schema property declares
  `x-ppma-carries: time` or `title` is kept, and one declaring `value` — or declaring nothing at
  all — is dropped, so the hint fails closed and an app that says nothing keeps nothing. A
  required property that would be dropped holds the whole command, and so does a command left
  with no argument at all, or any pair that is not `limited`: the reduction is never partial
  across pairs. A kept property is dropped too when its text copies surface content behind an
  uncleared label — a `title` that reads "weight up 2 kg" is a value in a title's clothing — and
  a plan step also drops the arguments recorded as copied when the plan was installed, since the
  source entry may have left the surface since. Each reduction is a `flow_reduced` basis ref
  (`<label>/<target>`, the note naming what went, "removed notes"), recorded only once every
  check passed and the command is actually issued, so `explain` records what left with the
  command, and the reduced args are what the content check (rule 12) reads — a copied health
  text that was removed no longer counts as copy. A plan's install check reads the form its step
  will fire with, so a plan that would safely fire reduced is not withheld. Plan steps follow: a
  step the same rules reduce is reduced when it fires and again inside the commit of that fire,
  so a clearance or label that changes in between cannot widen it; a step held there records the
  `flow_hold` refs, never a reduction it did not get. Raising a pair from `limited` to `full`
  wakes the work its limited hold withheld, as `deny` → `full` does. The owner pins the level on
  the existing `PUT /v0/spaces/{space}/flow/clearances/{label}/{target}`; the ask-once choices of
  #286 ("Full / Times and titles only / Never") are not part of this change.
- 2026-10-27 — **A mission's engine can save its config on Linux (#450)**: bubblewrap has no
  path prefix, so a mission's sandbox bound `~/.claude.json` over itself and the CLI's save — write
  a sibling, rename it over the file — failed with `EBUSY` (measured on bubblewrap 0.6.1). The
  child's home is now a directory of PPMA's own (`<sandbox root>/.engine-home`, seeded with the
  owner's global config by an atomic copy, bound in place of the closed home), so the file is a
  plain file and the save works; the login and `~/.claude` stay where they were, bound writable.
  An owner who set `CLAUDE_CONFIG_DIR` is read and saved there instead: that directory joins the
  engine's own state, bound writable, and nothing is seeded into a home the CLI never looks at;
  a writable path that is the home or above it is refused, so the wall fails closed. macOS keeps
  its prefix rule (Seatbelt has no mounts, and a `CLAUDE_CONFIG_DIR` keychain name suffix would
  break the owner's login). The live Linux mission run that closes #450 still needs a logged-in
  `claude` on a Linux host.
- 2026-10-27 — **What is now true (#1287)**: every regression report declares `basis:
  deterministic_measurement`, and its Markdown names the same distinction, so a reader can tell a
  measured breach from a #594 nightly soft finding without inspecting the tool. The separation is
  structural rather than editorial: the comparator projects only the numeric allowlist out of a
  run, and an offline test attaches a finding-shaped record at run, scenario, case and attempt
  level, including a non-metric `finding_severity`, and requires the extracted records to stay
  identical and every report and summary to contain none of its prose. Nothing in this channel can
  block a release until #1283 approves a policy.
- 2026-10-27 — **The live Weekly mission ask rides out a gateway 429 (Part of #1284)**: the live
  mission cases handed `AskHarness` the raw engine, bypassing `CallPolicyAgent`, so one csi-relay
  429 failed them in under a second. They now ask through the call policy (5 attempts, 5-30 s
  waits, 65 s at most, jitter kept inside the caps) behind `PPMA_LIVE_MAX_CALLS`. A 429's
  `Retry-After` reaches the policy as `TransientInferenceError.retry_after`; only a policy that
  sets `max_retry_after` (the mission one, 30 s) honours it, served agents are unchanged. The
  one-ask check counts answered asks (`real_mission_calls`), with `real_mission_attempts` beside
  it. Verdict reporting is unchanged.
- 2026-10-27 — **An approved repository reaches a mission's workspace (#862, part of #1492)**:
  `PPMA_MISSION_REPOS` maps `owner/repo` to a local Git work tree the owner approved. A dispatch
  whose work is a `code://github/<owner>/<repo>/issues|pulls/<n>` key gets that repository's
  tracked `HEAD` staged at `repo/` before the harness runs — no `.git` directory, no
  credentials. The mission reads and edits the checkout and returns changed files as artifacts;
  it cannot commit, push or open a pull request, and the result remains a proposal for Core
  review. The export runs inside the dispatch under its remaining wall clock (300 s at most) and
  is refused past 512 MiB; it reaches `repo/` only when complete, so a resumed attempt keeps the
  checkout it was working on and never adopts a torn tree. A staging failure is reviewed as a
  failed run on the managed and the legacy path alike, so a claimed attempt never stays without a
  dispatch result. Dot-only `owner`/`name` components are refused at startup.
- 2026-10-27 — **A mission may run commands in an approved checkout (#1466)**: `PPMA_MISSION_CODE=on`
  makes an approved `PPMA_MISSION_REPOS` checkout a shallow clone with its own `.git`, a mission
  identity and a `mission/<dispatch>` branch, with `origin` removed; the harness's tool scope then
  gains `Bash` when the workspace really holds a `.git`, so a mission can run tests and commit
  locally. It still holds no credentials and cannot push. After the run `CheckoutHarness` collects
  `mission.patch` (work tree against the clone's base, untracked files included) and
  `mission-commits.txt` as artifacts, so the result stays a proposal the Core reviews (ADR-0047).
  Off by default; an unreadable value refuses to start.
- 2026-10-27 — **Mission control fencing is complete on the way back (#1152)**: a
  `control.result` is only accepted when its envelope carries the epoch the control fenced, so a
  result stamped with the epoch the owner moved on to can no longer confirm a stop of the attempt
  the revoke replaced, and every disposition must name an attempt of that same epoch, so a
  task-wide control cannot end the execution that took over. A control resolves once — a later
  result naming an attempt the control never targeted is `invalid_message` instead of resolving
  the control again, regressing its state and replacing the dispositions it resolved on, and the
  one control left `unknown` for missing evidence is reopened only by a result that proves the
  stop for every target it names. Retiring a route now requires the task's
  current owner epoch and is recorded once with the cause that ended it, so an old epoch can no
  longer end a subscription its successor relies on and a second retire cannot rewrite why the
  route went away. A route an older epoch installed stays retirable by the reattached owner, and
  a bound revoke commits the new snapshot epoch, the fenced control and its publication intent
  in one commit (proved by a new `tests/core/mission_control/test_revocation_epochs.py`).
- 2026-10-27 — **The scenario reservoir proves a request-box Mission delegation end to end (#1595)**: `tests/scenarios/missions-delegation` runs a nightly fake case from the owner's request through the Commander's dispatch, the managed Mission, the Core's review and the committed artifact download, plus a weekly real-engine case on openai-compat/claude-code that proves the same request box reaches a reviewed Mission with one real mission call. The weekly case follows the existing `missions-dispatch-kinds/dispatch-with-review` pattern; the fake case is also selected by the generic zero-model weekly runner.
- 2026-10-27 — **The owner's mission list keeps a task read during a concurrent commit (#1608)**:
  `GET /_local/missions` reads a task's snapshot again (up to three times) when an unrelated
  commit in the space answers `not_ready`, instead of silently leaving a committed task out.
- 2026-10-27 — **The mission path is on the architecture map (#1030)**: `system-map.svg` gained a
  second panel that follows one trigger into a running mission, which is #1030's diagram item. It
  names the rule source subscriptions were missing — Core commits a mission's routes the way it
  commits filters, both arrive on one committed channel, and the runtime applies them, routes at
  the doorbell scan and filters in the IntakeFilter — draws fan-out as a copy that still continues
  to the IntakeFilter and the Core, and carries controls out and reports back through the Missions
  mailbox rather than beside it. The task record stays in Core: the committed `MissionTask` owns
  lifecycle, epoch, revision, scopes and binding, and the Worker holds only the work checkpoint and
  transcript. The two boxes the plan called "proxy" are named for their jobs, Missions mailbox and
  Core facade. `ARCHITECTURE.md` §2 and the README say what the second panel adds.
- 2026-10-27 — **A model-gateway rate limit is BLOCKED, not FAIL, in the Weekly Missions report (#1284)**: when a live Missions case dies only because the gateway answered HTTP 429 and no ask was answered afterwards, `tests/scenarios/missions_run.py` records `BLOCKED` with reason `model_gateway_rate_limited`; every other failure stays `FAIL`, and BLOCKED still never counts as PASS (the run exits non-zero).
- 2026-10-27 — **A paid attempt now reserves its ceiling before it is sent (part of #157 B2)**: the engine edge gets a `MoneyAgent` that sits under the call policy, so every physical attempt — a call-policy retry is another attempt — reserves against the Stage-A SQLite ledger first and settles afterwards with what the engine reported. An ask carries the ledger's identity and both ceilings (`AskRequest.money`: Space, Dispatch, Space/day and Dispatch ceilings in integer micro-USD), so an ask without terms — System-1, replay, fake, uncapped — reserves nothing, and the Core still owns every number. Settlement follows what is known: a reported cost settles it, an explicit zero included; an attempt refused before egress or a replay miss is released as unsent; a failure after a call, an unreported cost or a cancellation keeps its full reservation, because egress that was not measured cannot be refunded. An exhausted ceiling is `BudgetExhaustedError` with no call made, and a ledger that cannot decide (a changed ceiling, a closed store, a busy database) refuses with `UnverifiableBudgetError` and nothing sent rather than letting a paid call through. One attempt reserves for two calls, the same conservative bound `CallCap` counts against, so a shape re-ask is covered. This is the admission machinery and its ledger bridge (`bootstrap.money.LedgerMonetary`); nothing builds monetary terms yet, so live money-capped calls still refuse before egress as B3 requires, and the wiring plus the owner's explicit Space/day ceiling is the next slice of #157.
- 2026-10-27 — **Settings keeps several named API connections per install (#1464)**: Configure your
  model saves a name, base URL, model and key per OpenAI-compatible endpoint, each connection with
  its own keychain entry, and only "Use this connection" switches a slot — a save never activates.
  What a slot runs is read back from the server (`EngineView.profile_id`, `profile_name`,
  `profile_outdated`), the slot's own key becomes a copy of that connection's key so later probes
  still work, and a connection another slot runs cannot be deleted (409 naming the slots).
  Renames, deletes, idempotent retries and a restart keep their result; `engines.json` gains
  `connection_profiles`, `active_profiles` and `slot_revisions`, which every save path preserves.
  The rules are in `docs/specs/hyperagent-runtime-settings.md`, §"Saved connections".
- 2026-10-27 — **Nightly now distinguishes synthetic live-model work from real-app E2E evidence (part of #1708)**: `make live` remains compatible and tests generated input through a real model; the separate trusted-main Nightly `live-app-e2e` advisory job publishes a SHA/run/runner-bound NOT_RUN or BLOCKED report and N/A pass rate until a verified external connector event, app execution ACK and readback exist. Fake, replayed, stale or unsigned/self-asserted JSON cannot be credited as a real-app PASS. #988 still needs a provisioned, authorized real-app executor and observed positive E2E before this Issue can close.
- 2026-10-27 — **The scenario runner now spends the nightly predicate retry (spec §7.2, #1286)**: a nightly case that failed *only* on its declared predicates runs once more in the same `repeat` with `retry: 1`; the second attempt decides, both attempts stay auditable in `cases`, and `retried_attempts` counts the extra samples. The admission ceiling reserves that second attempt per nightly case before any paid child starts. A declared step, declared hard assertion, D9 hard invariant, timeout, cleanup or missing-evidence failure is never retried, and weekly/biweekly repeats remain independent samples. This is still an offline runner contract: no live Nightly/Weekly/Biweekly execution is authorized or claimed, and the per-scenario vote, judge/rubric pins and human triage remain outstanding. #1286 remains open.
- 2026-10-27 — **The missing-oasdiff hint works again (#1340)**: `make contracts-breaking`
  without oasdiff now points to the release binaries (or `brew install oasdiff`), names no Go
  package path, and says the failure is a missing tool, not a contract break.
- 2026-10-27 — **A damaged login plist no longer crashes a refresh (#1700)**: the App SDK's
  `login.load` returns `None` on a truncated XML plist (an `ExpatError`) as it already did on
  garbage, so `ppma-obsidian --login refresh` and the installer's upgrade refresh report nothing
  to refresh instead of a traceback. `ppma_obsidian.login.turn_on` forwards a `sleep`, and the
  connector's login tests answer `launchctl print` like launchd (113 once unloaded), so they run
  in well under a second instead of waiting 30 s.
- 2026-10-27 — **The Obsidian connector starts at login on macOS (#1686)**: `ppma-obsidian
  --vault PATH [--allow-writes] --login on` saves exactly that command as a per-user LaunchAgent
  and starts it now and at every login; `--login refresh` restarts the saved command (the
  installer uses it on an upgrade, so no vault is typed twice) and `--login off` removes it.
  `scripts/install-connectors.sh` refreshes an installed manual-start connector and tells a first
  install to add `--login on`; `install.sh --uninstall` turns Obsidian off like the others. The
  App SDK's `login.load` reads an agent back from its plist. Still by hand on Windows.
- 2026-10-27 — **Obsidian vaults are selected from PPMA after linking (#1702)**: the connector
  keeps its selected vaults as a saved list in its data dir (`config.json`), which `--vault` adds
  to, and serves `GET/POST /_ppma/folders` and `/_ppma/folders/remove` behind the pairing guard
  with label *Vaults*, in the Git connector's shape (#663), so PPMA's app card and bridge relay
  work unchanged. An added vault is validated as `--vault` is (exists, canonical, not a duplicate,
  under `--max-files`) and scanned from the next poll; a removed one emits nothing more; with
  `--allow-writes` the manifest is re-sent so the write tools name the vaults selected now (#1691;
  `AppRuntime.replace_manifest`/`register` and `NativePairing.update_manifest` in the App SDK).
  The macOS login item names no vault any more (`--login on` needs no `--vault` once vaults are
  saved; `--login refresh` moves a #1686 agent's vaults into the list). `--allow-writes` stays a
  start flag; vault selection stays explicit.
- 2026-10-27 — **The Commander can name an Obsidian vault (#1691)**: with writes enabled the
  Obsidian connector's `create_note` and `update_note` list the selected vaults as
  `label = vault_id` in their description and as an `enum`, `vault_id` may be omitted when one
  vault is selected and a label is accepted in its place, and every `obsidian.note_*` event
  carries `vault_label`. Before, the id was an opaque digest the model was never told, so a note
  request ended in PPMA asking the owner which vault to use instead of writing.
- 2026-10-27 — **The Commander sees the original request (#1606)**: a user request's wake carries
  the original event and its sensitivity even when intake extracts only a preference, so the
  requested action is not lost before the Commander decides.
- 2026-10-27 — **Asks are measured per service class (#161)**: `/_local/status` `inference` gains
  `classes`, splitting the take's asks into `system1` and `system2` (#154) with asks, calls,
  re-asks, mean latency of completed answers, provider-reported cost, refused asks and failures;
  `fallbacks`/`fallback_rate` are reported only when a runtime agent that can fall back is bound
  (`TallyAgent.observe_fallbacks`/`note_fallback`, wired in `bootstrap.build`), and are `null`
  rather than zero when no fallback route exists. The nightly soak's metrics carry the same
  block, so a night compares System-1 and System-2 cost and latency separately. No prompt,
  context or answer text is retained, and no ask changes on the way.
- 2026-10-27 — **A busy port names the program holding it (#1600)**: when something other than
  PPMA answers on the desktop app's port, the "PPMA couldn't start" window now gives that
  program's command line and pid and how to quit it (`kill <pid>` or Activity Monitor; Task
  Manager or `taskkill` on Windows). It finds them with `lsof` and `ps`, or `netstat` and
  `tasklist` on Windows. When the lookup can't see the process, the old general message stays.
  The port is still fixed: no fallback port and no discovery file (rescoped with the owner).
- 2026-10-27 — **How the prompt cache is kept is written down (#1403)**: `docs/specs/prompt-cache.md`
  records, per Core ask task, which surface it reads (whole or slice), how it is rendered (stable
  layout or plain), the layout's rebase reasons and the Codex session rules, as the code does it
  after #1391, #1401, #1114 and #1244; linked from `ARCHITECTURE.md`.
- 2026-10-27 — **Advanced per-purpose model routing is available behind an opt-in Settings panel (part of #857)**: intake, extract, judging, deciding, chat and vision can select either configured main or System-1 service, with a per-route effort override and an explicit Qwen-style `enable_thinking` switch on compatible HTTP backends; all unset routes preserve the existing default. The owner-only loopback API saves non-secret choices, and the panel reports successful-ask mean latency and provider-reported cost (unknown remains unknown). Independent additional provider slots and full #156 routing-table integration remain open; no real-provider performance or GUI E2E result is claimed by this change. A route whose slot is disconnected, forgotten or repurposed no longer survives as a failing choice: the ask falls back to the single-main default while the slot has no engine, a Disconnect keeps the saved route and reconnecting the slot restores it without a new save, only a Forget erases it, and a new engine that takes no thinking flag drops just that override.
- 2026-10-27 — **Metric history paths reject Windows junctions and lock-wait replacements (#1287)**: The portable history reader/writer checks `Path.is_junction()` as well as symlinks, and writers revalidate directory paths and root identity after acquiring both locks. Offline negatives cover junction-like paths, real Windows junctions when available, and deterministic directory swaps. This is a cooperative path guard, not real Nightly metric production or release acceptance; thresholds remain advisory.
- 2026-10-27 — **#1287 has a producer for the envelope its publisher accepts**: the scenario
  runner writes `scenario-execution.json` and the trusted vote layer renders one report per
  scenario, so nothing wrote the `run.json` that `scripts/ci_regression_publish.py` demands.
  `scripts/ci_regression_producer.py` now joins those per-scenario reports into that envelope,
  projecting only allowlisted fields and refusing a nightly cadence (one planned repeat), a stale
  or foreign SHA, a report from another Actions run, a non-green scenario or active case, a retry
  row counted as a fourth sample, a repeat set that is not exactly 1–3, a missing provider token
  count (never zeroed), a `cost_usd` without an identified cost model, an environment fingerprint
  with a stray key and a case pin that disagrees with its report. A validated probation,
  quarantined or retired case is omitted from the envelope rather than written with no attempts,
  and more than the publisher's 256 records is refused. It then runs the publisher's own
  `extract()` before writing, so a successful run is accepted by the publisher by construction.
  Twenty-five offline tests include one that feeds a real `render_scenario()` output through the
  producer and stages the record. Still no genuine runner, no live Nightly wiring, no authenticated
  artifact and no five-run baseline: metrics stay advisory.
- 2026-10-27 — **What is now true (#1287)**: cross-run scenario comparisons now capture all cases' validated records and audited reset markers in one locked snapshot, and standalone comparisons use the same path. Audited resets serialize with imports and snapshots, preventing concurrent ingestion or baseline reinitialization from mixing historical views within one scenario report. Offline negative tests inject both transitions between case calculations; this remains advisory and is not physical five-green-run or release acceptance.
- 2026-10-27 — **One synthetic release-matrix candidate, demonstrated end to end (#1288)**:
  `docs/specs/release-matrix-demo/` checks in a fake candidate SHA with synthetic #988 receipts
  for `linux-offline-check` and `linux-synthetic-soak`, one synthetic §6 sign-off for the required
  Windows row, and the report the validator produces from them, which says `PASS` and
  `release_allowed: false` while the absent optional macOS row stays `BLOCKED` in the same file
  (§13 D10). The directory also carries six refusal fixtures — a receipt for another SHA beside
  the current one, a sign-off signed before the freeze, a sign-off with no tester, a sign-off
  carrying a credential, a manifest with no required Windows row and a manifest claiming a Linux
  route for Windows — and `DemonstrationTests` reruns every one of them through the CLI, asserting
  the row, the candidate verdict and the audited reason, plus that the pasted credential never
  reaches the report. The demo receipts keep the #988 writer's key set and recompute their
  `artifact_digest` and `check_digest`, and the demo sign-off passes `load_signoff`, so the
  demonstration is synthetic in content only; nothing here tags, merges or releases, and Issue
  #1288 still needs real Windows/macOS sign-offs and a release-gate decision.
- 2026-10-27 — **The release matrix's support-claim inventory now names every backend and
  scenario family it does not claim (#1288)**: `docs/specs/release-matrix.md` §"Support claims and
  what proves them" gained three rows — the opt-in `jiuwenswarm` A2A backend (no v1 row; its live
  evidence needs a provisioned gateway), native app linking through the real bridge (manual
  checklist only, no automated row) and the `missions-*` scenarios (no v1 row names one; a
  receipt's `source_digest` pins whatever the lane ran). The inventory is what the biweekly does
  and does not claim, so an absent row is now visible instead of implied; the manifest, the
  validator, every gate and `release_allowed: false` are unchanged, and #1288 still needs real
  Windows/macOS sign-offs and the #1283 release-policy decision.
- 2026-10-27 — **A report-only release matrix turns existing evidence into one candidate verdict
  (#1288)**: `docs/specs/release-matrix-v1.json` declares the biweekly matrix as stable row ids
  (`linux-offline-check`, `linux-synthetic-soak`, the required manual `windows-semester-trace` and
  the optional `macos-semester-trace`), and `scripts/ci_release_matrix.py` validates it offline and
  decides one `PASS`/`FAIL`/`BLOCKED`/`STALE`/`NOT_RUN` per row from #988 E2E receipts and spec §6
  sign-offs bound to the exact candidate SHA, platform, route, `case_hash`, backend, agent and
  model. A required Windows row can never be proved by a headless Linux substitute, a missing
  sign-off is `BLOCKED` rather than `NOT_RUN`, one `PASS` never outvotes a `FAIL`, `BLOCKED` or
  `STALE` for the same row, and evidence that looks like a credential blocks the row without being
  echoed. The verdict is the worst required row; optional macOS rows are reported only (D10), and
  every report says `release_allowed: false` with the policy still `proposed`, so nothing here tags,
  merges or releases. 30 offline tests cover the manifest refusals, the aggregation negatives and
  the nested §7.3 evidence layout.
- 2026-10-27 — **The release notes never count a dev-build range from a compare that leaves out
  its head (#1339)**: `Release.commits_since` in `scripts/ci_release.py` now also requires the
  candidate commit in the compare list, as it already required the list's length to match
  `ahead_by` (#1269 F2). Either gap opens the owed-release issue ("the compare was truncated")
  instead of printing a short or impossible `devN` range.
- 2026-10-27 — **A reverted requirement edit still invalidates a linked PR's relevance (#1671)**:
  the checkbox exemption compared only the body the judgement read with the body now, so an edit
  that changed a requirement and a later edit that restored the original text added up to
  "checkbox-only" and exempted the PR. The gate now judges each edit since the checkpoint against
  the body it started from; only a history whose every step ticked or cleared a box is exempt.
  Missing, deleted or unreadable edit snapshots still block.
- 2026-10-27 — **Relevance re-check requests count only real re-checks (#1423)**: the sweep's
  `request_relevance` treats a request as served only by a review run for the head that was not
  skipped or cancelled, reads the head's review runs once per PR (shared with `checkpoint`), and an
  AI `current` verdict whose submission two overlapping runs span checkpoints at the earlier start.
- 2026-10-27 — **The waking request is a premise (#1695)**: a command that names the id of a
  `user.request` among the events that woke the Commander in `premises` (or `about`) is issued;
  before, when intake kept a fact from the request and no fallback episode or work record held
  it, the Core withheld the command as "names no live entry or PPMA work on record" and the
  Obsidian note the user asked for was never written. Any other event id is still no premise.
- 2026-10-27 — **Conformance watches a rotated token turn 401 (#1503, #1504)**: the backend reads
  an optional `PPMA_ROTATION_GRACE_SECONDS` (default five minutes, a test setting, not part of the
  contract); `scripts/conformance_serve.py` starts strict runs with two seconds and tells the
  suite through `PPMA_CONFORMANCE_ROTATION_GRACE`, so the strict suite now checks the old token
  gets 401 `unauthorized` once its grace ends (skipped when unset). The write-scope limits test
  registers its app first, and the unknown-effect manifest test uses its own app id instead of
  replacing the shared `conformance` manifest.
- 2026-10-27 — **A task's engine chain is configuration now (part of #156)**: `engines.json` takes a `chains` section mapping a routing key — `<task>[@<media>]` or a task prefix, checked against the task registry at startup — to an ordered list of purposes, and the runtime asks those purposes in order through the fallback chain, so `{"ingest.extract": ["extract", "chat"]}` sends an extraction to the `extract` model and, when that engine is unavailable, to the `chat` one instead, with the answering model's provenance as usual. Each entry is a purpose, so it already carries its slot, effort and thinking; a purpose with no configured model is skipped, a request failure is not routed around, and a chain key wins over a purpose route for the same task. A malformed key, an unknown purpose or an empty chain fails the engine settings closed — never a silent fallback to fake inference — and any other settings change keeps the configured chains in the file. Health-based circuit breaking (an engine that keeps failing drops out of its chains until it recovers) is the rest of #156.
- 2026-10-27 — **Rule 12's "nothing" filter reads was-forms, except-words and "cannot tell" (#1326)**: `presupposes` in `core/ingestor/answers.py` now drops "It was nothing", "That was none", "none other than the recorded status" and "cannot determine whether PPMA sent it", and keeps "nothing other than / none but / none except …" when what follows names PPMA. A finding written after a separator ("It's nothing — PPMA never sent …") stays dropped by design: the prompt forbids "nothing" there and no word rule tells a reason from a finding.
- 2026-10-27 — **Scenario attempts observe direct Linux child CPU and peak RSS (#1287)**: the parent reaps each completed process via Linux `wait4(pid, WNOHANG)` under Popen's waitpid lock (pidfd-assisted waiting where available, with a final deadline recheck) and records `cpu_active_seconds`, `peak_rss_bytes` and an explicit direct-child scope in the redacted `scenario-execution.json`. Unsupported platforms, timed-out attempts and unavailable accounting do not invent resources; tested with real child processes and offline negatives. This is not provider token usage, long-session RSS growth, an authenticated three-repeat `run.json`, five comparable runner histories or release authority; baseline and new gates remain pending genuine evidence.\n
- 2026-10-27 — **What is now true (#1287)**: `scripts/ci_regression_metrics.py compare
  --scenario` reports every case of one scenario from one candidate run together, while each case
  is still judged only against its own five earlier runs, so a release review reads a scenario
  trend instead of one case at a time. The report names the candidate SHA, each fixture hash and
  cost-model revision, and derives the scenario state as `CRITICAL` > `WARN` > `NOISY`, else `OK`,
  with `INCOMPLETE`/`NO_BASELINE` when cases lack their history; the Markdown trend lists only
  flagged deltas plus a `Not judged:` line, and repeats that the policy is advisory until #1283
  decides otherwise. `--case` and `--scenario` are mutually exclusive, a run without the named
  scenario is an evidence error rather than an empty pass, and `reset` still acts on one case with
  an audited actor and reason.
- 2026-10-27 — **The scenario reservoir suite runs green on Windows (#1598)**: four platform assumptions behind eight local-only failures are fixed — the POSIX process-group assertions skip off POSIX while the wall-clock and child-environment assertions still run, the fake-profile rehearsal builds its event loop before the socket guards so Windows' Proactor self-pipe is not refused, the isolated child gets `USERPROFILE`/`TEMP`/`TMP` inside its sandbox, and the GUI report test reads its UTF-8 artifact explicitly. Linux CI behaviour is unchanged; the cases still declare `platforms: [linux]`.
- 2026-10-27 — **Every connector shows its asked commands (#1607)**:
  `ppma_bridge.sdk.confirmations.Confirmer` is the one loop that puts an app's pending
  confirmations to the owner and answers them; the bridge host (gcal, gmail) and every standalone
  connector run it, and the four copies in eventkit, outlook, feishu and code are gone. Obsidian
  (`--allow-writes`) and anki, which had no loop, no longer leave asked writes waiting unseen until
  they expire; Obsidian names the note and vault, shows a bounded diff, and refuses an Allow if the
  note changed after the owner reviewed it. `ppma_bridge.sdk.dialogs.default_asker` asks the PPMA
  desktop app on every OS (Windows included), with macOS dialogs as the Mac fallback;
  `--no-dialogs` still asks nobody.
- 2026-10-27 — **The loop's fallbacks fail safe (#1651 review)**:
  `Confirmer` tells a settled command apart from a failing asker, so a `KeyError` raised while
  showing a window no longer silences that command for good. Obsidian's create question stays
  bounded and escaped when the path or vault cannot be checked, instead of falling back to the
  raw body, and Feishu's approval keeps its one-line quoted text when the chat cannot be read,
  losing only the destination context. Offline tests cover all three.
- 2026-10-27 — **The App SDK records a command an earlier app version handled (#1725, #630)**:
  `AppRuntime.record_handled(conn, outcome)` keeps that command terminal with its saved outcome,
  inside the caller's transaction, so a redelivery re-posts the outcome (same id) and runs
  nothing. eventkit's state.json migration (`Connector._handled`) uses it instead of writing
  rows into the SDK's `commands` table.
- 2026-10-27 — **HyperAgent now tells its two kinds of work apart and bounds each by the budget the Core set (part of #154)**: the service class follows from the request itself — a closed-option answer shape is System 1, every other shape is System 2 — so a Core task asks for a fast decision by asking in that shape and nothing else changes. The Core's asks share one pool with System-1 headroom (14 slots, 2 of them never held by System-2 work, and a waiting System-1 ask takes the next freed slot ahead of queued extractions), sized above the lanes' eleven in-flight asks so normal work never queues. A queued ask is never held past its own deadline: an ask whose deadline has passed is refused before it queues, and a waiting ask stops waiting when the deadline arrives, both as `BudgetExhaustedError` with no call made, so the Core answers by rule (ADR-0028 §7). Retries, the per-attempt timeout and the money budget stay where they were; missions stay on the unpooled tally because their lane already bounds them and no mission ask is a closed choice. No Core task asks in the closed-option shape yet, so today every ask is System 2 and the System-1 lane is infrastructure waiting for the Core's closed choices.
- 2026-10-27 — **A docked settings sheet leaves the titlebar and orbit steady (#1352)**: beside a
  settings sheet the titlebar starts at the sheet's edge, so the "PPMA" wordmark is no longer under
  the knows button at 820–890px; switching knows ↔ settings keeps the knows button and the orbit
  still (titlebar and orbit offsets animate on #app's curve; the macOS shell uses the same 12px
  offset beside both sheets); a sheet opened by a hash change or the tray closes an open settings menu.
- 2026-10-27 — **A cancelled SQLite write no longer leaks its error (#1614)**: when a caller is cancelled while its write is still running in the worker thread, `SqliteStoreBase` now reads the worker's result itself, so a late `ConflictError` is no longer reported by the event loop as "never retrieved". This made `test_owner_revoke_fences_epoch_and_stops_the_actual_execution` fail about 1 in 20 runs under load.
- 2026-10-27 — **Deterministic trim retires stale activity (#1279)**: an unheld situation episode
  with no live link, open work or future `until` leaves the surface after 30 days without new
  evidence, counted apart from overdue situations. A link to an entry that already left no longer
  pins it, and overdue situations retire first so the reference set is current; app-owned records
  still follow rule 10.
- 2026-10-27 — **Weekly stochastic repeat artifacts are isolated (#1286)**: each execution attempt now uses a distinct `cases/v2/<run-id>/attempt-NNNN/<scenario>/<case>` artifact root, and the receipt names `evidence_layout`, `evidence_root` and each attempt's `evidence_path` so an auditor reads the current run rather than globbing an ambiguous tree. Every invocation gets a fresh run root, so evidence left by a killed or failed attempt is preserved but cannot block the retry; reusing the exact same run root still fails closed before the child starts. The pre-isolation `cases/<scenario>/<case>` layout is refused before any paid work. The Weekly and Weekly-fake uploaders list only their explicit receipt files (a regression test now forbids a `cases/**` upload path), so prior run roots are retained for audit without entering the evidence bundle. Strict offline no-network tests cover independent repeats, same-root refusal, failed-run recovery, legacy refusal and the upload boundary. This is local artifact isolation only, **not** independent D9 attestation, trusted provider call accounting, pinned Judge receipts, cross-case voting, three-cadence live E2E, or release authorization. #1286 remains open.
- 2026-10-27 — **Admission is measured, not judged (#697)**: a creating framing's `size` basis ref
  now also carries `model_created` (the entries the run's verb applications created, without the
  Core's own rule 2 / rule 12 / rule 18 / holding creations) and `new_reason` (of those, how many
  gave the level 2 reason beginning `new:`); `/_local/surface` reports both per level, per day and
  in the totals, with `new_share` null when no model-created entry was counted — a ref written
  before the fields, or one with no model creations, is an unknown share, never a zero — and its
  `limitations` say so. Nothing is refused: adding is still never refused (#953), and the numbers
  say whether the top level's ask is followed, so a narrower admission policy can be decided from
  data.
- 2026-10-27 — **The conformance kit now runs over `TallyAgent`, `CappedAgent` and the call policy (#161)**: the tally and the cap are judged by the same adapter-neutral rules as the engines they wrap, so a wrapper cannot silently change an answer, a mark or a refusal. `CappedAgent` also answers R6 for real — a spent `CallCap` raises `BudgetExhaustedError` without asking the engine, and a test proves the inner agent never saw the ask, which the scripted engine alone cannot express. `CallPolicyAgent` is the one wrapper the kit must not judge by R7 (it exists to retry a transient failure, ADR-0028 §6), so its contract is asserted directly: one transient failure is retried and the answer counts both calls, while a permanent failure is raised after exactly one ask.
- 2026-10-27 — **#1284 the nightly and Weekly installs use the runner's lock flag**: The
  `missions-fake` job hardcoded `uv sync --locked`, which the package-mirror runners cannot
  satisfy (`PPMA_UV_LOCK=--frozen`, Makefile/#342). On 2026-10-26 that failed before any case ran
  and turned the whole night red, so nothing tagged. The nightly, `cadence-evidence` and
  `e2e-evidence` jobs now pass `${PPMA_UV_LOCK:---locked}`, and a workflow test refuses a
  hardcoded lock flag. No checkpoint, candidate or release authorization is enabled.
- 2026-10-27 — **#1284 the Weekly rollback checkpoint has its one writer**: a finished
  `cadence-evidence.yml` run on `main` is now observed by `.github/workflows/weekly-checkpoint.yml`,
  a `workflow_run` job that fetches only trusted main scripts (never candidate or PR code),
  re-authenticates the run's required jobs, steps and three artifact ZIPs, re-verifies the proven
  Nightly through the Actions API (exact SHA, `main` ancestry, `check`/soak/live) and only then
  creates `weekly-YYYY-MM-DD` once through `scripts/ci_cadence_refs.create_weekly_checkpoint`
  (`scripts/ci_cadence_checkpoint.py`, `--policy-approved` is the literal #1283 D11 approval). The
  date is the source run's own UTC creation day, an existing tag on another SHA is reported and
  never moved, a rerun at the proof boundary is `BLOCKED`, and the receipt records the proof
  manifest digest, the tag and whether this run created it. The receipt's `scenarios`/`soak`/`live`
  step map is the proof's evidence rather than a constant: every scenario row must be labelled
  counted or not, D4's bar needs at least one counted (active) PASS, and the proven Nightly is
  re-authenticated by run and attempt, both bound into the manifest digest. If the trusted-script
  fetch or the writer fails, a fail-closed `BLOCKED` receipt is still uploaded. It freezes no
  biweekly candidate, authorizes no stable release, writes no gate status and does not touch #527;
  `weekly-proof.yml` stays read-only and now also exposes the authenticated Nightly identity. The
  new workflow is also on the `ppma-gate` allowlist in `tools/ci/gate-job-started`, so it needs the
  same host hook refresh (`sh tools/ci/install-nightly-timers jump@hp-laptop`) that the Weekly lane
  itself waits on. No real checkpoint exists yet: the Weekly lane still needs a green run on the
  host runner.
- 2026-10-27 — **Weekly's offline gate reads contract tags by API (Part of #1284)**: `cadence-evidence.yml`'s `weekly` job runs on an extracted tarball with no git, so `make check`'s contracts-breaking step failed with "could not list merged contracts-v* tags"; it now fetches them with `scripts/ci_api.py contract-tags` and passes `--tags-dir`, as `ci.yml` does.
- 2026-10-27 — **Weekly proof receipts preserve verified failure provenance and fail closed (#1284; dependency #1287)**: completed-run proof.json uses atomic replacement and POSIX directory fsync; schema checks reject forged SHAs/digests, unknown jobs/artifacts, private reasons and invalid shapes. Valid BLOCKED/FAIL reasons survive the verifier's deliberate nonzero exit, whereas OBSERVED_PASS requires successful verification; a failed fallback cannot upload malformed old evidence. Offline negatives cover truncated files, interrupted writes, failed verification and attempted invalid upload. No real Weekly baseline, checkpoint, promotion or release authorization is claimed.
- 2026-10-27 — **#1284 D11 Weekly ref-name normalization and safety**: The pure cadence decision, create-only checkpoint tag writer and existing read-only `latest-weekly-pass` planner now use the owner-approved `weekly-YYYY-MM-DD` tag namespace. Added offline cross-module negative tests, including network-free refusal to mutate a pointer without server-enforced atomic CAS. No workflow writes checkpoint tags or moves release pointers; real Weekly proof and candidate release acceptance remain open.
- 2026-10-27 — **Windows shows the macOS icon's colours (#850)**: `desktop/icons.py` now also
  writes `desktop/icon.ico` (16–256 px, 32-bit PNG frames) from the master that becomes the macOS
  `.icns`; `install.ps1` ships it instead of re-encoding `icon.png` through GDI+ `GetHicon`, which
  saved a 16-colour icon. On Windows and Linux the window and tray use the colour `icon.png`
  rather than Electron's icon and the black macOS template. `tests/api/test_desktop_icons.py`
  compares every ICO frame's colours with the master.
- 2026-10-27 — **A workflow file GitHub would reject fails `make check` (#1546)**: `make lint` now
  runs `make workflow-lint` (`scripts/ci_workflow_lint.py`), which checks every
  `.github/workflows/*.yml` offline for broken YAML, invalid `${{ }}` expressions (arithmetic,
  unknown contexts or functions) and `inputs.X` undeclared on a `workflow_dispatch` or
  `workflow_call` trigger, the defects that made 519 silent zero-job Nightly runs. It also runs
  `actionlint` when that is on PATH (config `.github/actionlint.yaml` lists the self-hosted labels).
- 2026-10-27 — **The ask wrappers pass the conformance kit (#161)**: `RoutingAgent` and
  `ReplayAgent` now run the same adapter-neutral kit as the engines they wrap, over the scripted
  `FakeAgent`. The honesty check takes the adapter marks a wrapper states for its two probes —
  `RoutingAgent` answers with the routed engine's name, and `ReplayAgent` answers `record:fake`
  live and `replay:fake` from the cassette — so a wrapper is no longer exempt from R4 for having
  a name of its own. The shared fake factory moved to `tests/hyper_agent/conformance/factories.py`,
  and a deliberately wrong wrapper mark still fails the check.
- 2026-10-27 — **The E2E board now reports PPMA's actual Nightly evidence (#1468)**: model Soak and synthetic-input live-model, Fake GUI, report-only real-app and bounded scenario E2E are separate SHA/run/attempt-linked rows; green jobs without execution steps or authenticated app receipts remain BLOCKED/UNVERIFIED, real-app 0/0 is N/A, and generic test-file inventory is secondary. No new live execution or release gating.
- 2026-10-27 — **A mission's effects act on what the user's answer named, not on the model's
  plan (#111, rule 22)**: a dispatch decided on a wake that brought an answered `ui.ask` now
  records that answer on its work record (`answers_to`) and in its basis (an `answer` ref), so
  `explain` shows what the mission answers to. When the mission reports, a command (or a plan
  step) whose arguments name a different active entry than the answer showed — a recipient the
  user never named — is withheld as unmet with the reason in the decision's basis, and a plan
  with such a step is not installed. What the answer showed is read from the user's side only:
  the ones their answer names, and the option they picked — never the dispatch's own `about`,
  which the model writes with the plan (review F4), and never the ask's `about`, a field the user
  never sees (F9). When the answer names no entry at all, what it consents to is the question the
  user read, so that text's entries count — unless the answer refuses: "No" to "Should I email
  Jordan?" names nobody, and a name the answer refuses even as it agrees ("Yes, but not Jordan")
  is no consent (F13). The answer is read by a consent matcher of its own:
  short names, the option the user picked, a refusal word ("not", "instead of", "rather than",
  "didn't mean") governing only the words just after it, a period ending a clause only where it
  ends a sentence so an address stays one word (F11), and a capitalized word read as the start of
  a name only when it names no entry itself (F1, F7, F12). An identity argument may name an entry
  by its claim, and the binding holds on any wake while the mission's work is on record — an open
  dispatch included — and for an effect that names no entry at all, so a widening cannot move one
  wake away, hide in an empty `about`, or move into a plan installed before the report (F2, F5,
  F6). Each effect is held to the answer of the mission it serves, never to every answer at once,
  so one mission's answer cannot authorize another's recipient (F10); where a wake serves more than
  one answer — a coalesced wake, or an effect no answer attributes — only what all of them named is
  authorized, so two consents never merge into one (F10); the refusal names that
  mission's ask (F8). Spec §8.6 and §14 rule 22 record it; a Commander unit test and an API test
  run the mail case (the user answers "Alex", the plan writes to Jordan).
- 2026-10-27 — **A restart ends missions whose lifetime ran out (#171)**: the §17 survey now
  reports the tasks whose committed `deadline_at` has passed, and the one recovery commit ends
  them — the task goes to `failed` through the lifecycle module with `blocked_reason` and
  `reasons` naming the expired deadline, its routes are retired with that cause, the business
  mutexes it held are deleted, and an owed start intent is blocked rather than re-delivered, so a
  mission past its lifetime is never started by a recovery. A task whose execution is unproven
  (an unconfirmed attempt, or a stop pursuit that gave up) is not ended: recovery records why and
  leaves the task, its locks and its routes where they are (§18, L03). A held task's owed start
  is blocked with the deadline as its cause and is not handed over as owed either, while a stop
  or pause it still owed is re-armed: that execution may still be live.
- 2026-10-27 — **A paused download stays on the page (#773)**: `watchedInstall` keeps a paused job
  in the poll on purpose — that phase stopped without ending, so it is the one thing on the model
  page that still owes the owner a press. The card, though, drew a job only while it was walking or
  the chosen model was its own, so a paused download belonged to neither branch: reopening PPMA with
  another model current left the bytes on disk and no row and no `Continue` on the page. A stopped
  download is not last week's failure; it has a next step, so `installBlock` now draws it whoever is
  current. New test: the same paused record is rendered twice, once with `custom:local` current and
  once with its own model; both draw `qwen3:8b · Paused` with exactly one `Continue`, and neither
  offers `Stop the download` (nothing is walking) nor an attach (that step is only for
  `ready_unprofiled`). Restoring the old two-branch gate fails it on the row being absent.
  `tests/api/test_gui_preference.py`: 32 passed.
- 2026-10-27 — **This branch's local-model ADR is ADR-0048, not ADR-0047 (#773)**: `main` published
  its own ADR-0047 on the same day (`0047-missions-may-run-commands-in-an-approved-checkout.md`,
  bfa48563), so the branch's "Optional local models, task admission, API-only control and measured
  performance" moved to `docs/adr/0048-optional-local-model-task-routing.md` and every reference to
  it moved with it — the README row, `ARCHITECTURE.md` (a link and two citations), `docs/contract.md`
  (two), `docs/specs/hyperagent-runtime-settings.md` (four), three across `docs/plans/`, two
  `docs/status/` notes, and the ADR citation in eight modules and five test files. A bare `0047` in
  the tree now names `main`'s mission ADR: the ADR itself, the README row, the #1466 line in
  `docs/contract.md`, `docs/status/2026-10-27-mission-code-execution.md`, and `main`'s own citation
  in `ARCHITECTURE.md`. Nothing in that ADR's text changed and no code behaves differently; only the
  number an older citation resolves to does.
  That same day `main` then published an ADR-0048 of its own (#1530, internal profiling), so the
  file moved once more to `0049`; see `2026-10-27-adr-0048-becomes-0049.md`. The path above is the
  one this note wrote at the time.
- 2026-10-27 — **This branch's local-model ADR is ADR-0049, not ADR-0048 (#773)**: `main` published
  an ADR-0048 of its own on the same day (`0048-internal-profiling-is-a-bounded-local-side-channel.md`,
  #1530, 9dfdb8c2), so two ADRs were numbered 0048 in the merged tree. The branch's "Optional local
  models, task admission, API-only control and measured performance" moved to
  `docs/adr/0049-optional-local-model-task-routing.md` and every reference to it moved with it — the
  README row, `ARCHITECTURE.md` (a link and one citation), `docs/contract.md` (two),
  `docs/specs/hyperagent-runtime-settings.md` (four), three across `docs/plans/`, two `docs/status/`
  notes, and the ADR citation in seven modules and five test files. A bare `0048` in the tree now
  names `main`'s profiling ADR: that ADR itself, four citations in `ARCHITECTURE.md`, and
  `docs/specs/internal-profiling.md`. Nothing in our ADR's text changed and no code behaves
  differently; only the number an older citation resolves to does.
  The next day `main` published an ADR-0049 of its own (#1826, delivery behind a target port),
  so the file moved once more to `0050`; see `2026-10-28-adr-0049-becomes-0050.md`. The path
  above is the one this note wrote at the time.

  The merge also corrects one citation that `main`'s #1530 commit had already changed: the sentence
  about a mission's collected work "remains a proposal" is a statement about ADR-0047 (missions in
  an approved checkout), and 9dfdb8c2 blanket-replaced its `ADR-0047` with `ADR-0048` while
  renumbering its own ADR. `ARCHITECTURE.md` cites 0047 there again on this branch; nothing else in
  that ADR changed.
- 2026-10-27 — **An installed model is still offered after a reload (#773)**: A job that ends at
  `ready_unprofiled` leaves the poll on purpose — `watchedInstall` keeps only a walking or paused
  job, because a failure from last week is not today's state. But "downloaded" is not "in use", so
  that job still owes the owner one press, and until now nothing pinned the path that offers it:
  the card reaches a finished record through the chooser, which matches the record to a candidate
  by model *and* digest and falls back to `selected.job` when no job is being watched. A new test
  reopens the page with no job, one finished record and a different current model, and asserts the
  three things that would each silently remove the step: the option reads `Installed` (so the
  digest match held), the row is drawn at all, and exactly one `Use this model` button is offered
  with no second download beside it. Dropping the digest match fails it on the label; dropping the
  `selected.job` fallback fails it on the row. `tests/api/test_gui_preference.py`: 31 passed.
- 2026-10-27 — **The base takes main's newest work in two gated steps (#773)**: `main` merged
  twelve commits while this round's first gate ran, so the round took them in two merges rather
  than one, each gated on its own tree. The first took #1610's "name the program holding a busy
  port" and its follow-up that finds a Windows listener whatever netstat's language — three
  commits, `make check` **10097 passed, 26 skipped, 17 deselected** in 376.33s, exit 0. By the
  time that gate finished main had moved again, so a second clean merge took #1617's cancelled
  SQLite worker error, #1623's soak import keys, #1624's export-is-a-zip correction, #1631's
  relevance re-check edges and #1620's dashboard nightly performance tab — twelve commits — and
  that tree is the one pushed: **10108 passed, 26 skipped, 17 deselected** in 377.24s, exit 0,
  mypy clean over 1215 source files. Neither merge conflicted: the base had touched none of the
  changed files. `git rev-list --left-right --count origin/main...HEAD` reads `0 233` on the merge
  commit and `0 234` with this entry, so the base now holds all of `main` through `aa8b0e81` —
  the first reading this round's sync has taken that is level rather than behind. This is a sync
  of the base, not a move of the base to `main`: integrating it into `main` is still the owner's
  own step.
- 2026-10-27 — **#773 base sync: main's six commits** (r128): The base took main again, from
  `3e8f20f9` to `92b1948e`: `rev-list --left-right` reads `0 206` on the pushed tree and `main` is
  an ancestor of the base. No file conflicted, because main changed the Core and nothing the local
  model touches: `#1244` reads a sliced decide ask as the wake's part
  (`core/commander/decide_slice.py`, `call.py`, `prompts.py`), and `#1595` proves request-box
  Mission delegation with a scenario and two bound cases. The same commit corrects the r123 entry,
  whose `rev-list` pair said `0 204`: that was the merge commit's own reading, and the tree the
  entry ships in reads `0 205`, so the entry now says both rather than the wrong one.
- 2026-10-27 — **#773 base sync: main's 616 commits** (r123): The base took main
  (`3e8f20f9`) as a merge and is now behind it by nothing: `rev-list --left-right` reads `0 205`
  on the pushed tree (`0 204` on the merge commit alone, before this entry's own commit) and
  `main` is an ancestor of the base. Six files conflicted. Five were the same
  both-sides-appended-here shape and keep both sides: 111 model-preference zh keys beside the 36
  gateway ones, two `model.js` constants, the local-runtime metrics route beside main's artifact
  and mission routes, `_persist`'s `routing`/`local` beside `dispatch_pins`/`dispatch_models`, and
  `timedelta` beside `StrEnum`. One was a decision rather than a union: `_wire` keeps the branch's
  `_engine_ready()` readiness (#773 §9) beside main's `missions_inbox`, because they answer
  different questions. Main's new tests then found two gaps the branch had shipped unseen:
  `scripts/i18n_report` read only the first literal of `t("a" + "b")`, so it reported two keys no
  call passes while missing the joined one `SWITCH_NOTE` asks for, and the dispatch-permission
  stub had no CSSOM `style` for the local dial that `local.js` sets because the page's CSP refuses
  inline style. One zh entry was genuinely missing. `make check` on the pushed tree: 9880 passed,
  25 skipped, 16 deselected.
- 2026-10-27 — **The base keeps up with main while it moves (#773)**: `main` advanced five times
  during this round, and each move that arrived was fetched, merged and gated rather than assumed.
  Taken together the sync took #1569's Commander mission controls, #1581's Feishu/Lark approved
  sends, #1591's fail-closed D9 invariants, #1593's `weekly-checkpoint.yml` writer, #1594's
  report-only release matrix (#1288), #1599's Windows scenario suite, #1602's D9 nightly-predicate
  retry (#1286), #1609's "never show the old GUI after an update" and #1576's candidate input
  snapshot (#1284). Every merge was clean — no conflicts — and each one's gate passed on its own
  tree: `make check` **10065 passed** (355.43s), **10065** (353.58s), **10074** (353.44s),
  **10083** (361.79s) and **10092 passed, 26 skipped, 17 deselected** (373.71s) at the last, exit 0
  every time, mypy clean over 1212 source files. The base moved on its own as well — #1604 ("route
  local ingestion and document the design") landed as `eb5fa6de` — so the sync was rebuilt on that
  tip instead of being pushed over it, and #1603's paused-download row is still in place:
  `local.js`'s `shownJob` keeps `installResumable`, and `tests/api/test_gui_preference.py` is 32
  passed on the
  merged tree. What the branch contains is `main` through `38b55bdc`; at the last fetch `main` read
  `91e9b9f7`, three commits further, so `git rev-list --left-right --count origin/main...HEAD` reads
  `3 230` on the final merge commit (`3 231` with this entry's commit on top) — main merged faster
  than a six-minute gate runs, so this entry records the readings it measured instead of claiming a
  steady "0 behind". This is a sync of the base, not a move of the base to `main`: integrating it
  into `main` remains the owner's own step.
- 2026-10-27 — **Chooser fixtures isolate live host pressure (#1683)**: Synthetic machine tests now give their simulated healthy machine normal memory pressure instead of inheriting real macOS pressure. Production memory/disk checks and the dedicated tight/unknown pressure cases are unchanged; a resident local model cannot make the fixture contradict its mocked hardware.
- 2026-10-27 — **Conversation uses relevant context, reducing token cost (#1649)**: Core skips unrelated memory, file artifacts and Mission listings for standalone greetings and selects bounded complete records for clearly targeted factual replies. Broad/temporal/unmatched queries retain the complete view. Confirmations, required IDs/links, oversized relevant sources and original labels/deadline are preserved. Partial views are explicit; memory and action authority are unchanged. A fitting reviewed Qwen3:8b can request 40,960 context. ADR-0052 records the separate synthetic evidence and limits; no model calls enter CI.
- 2026-10-27 — **Local-first covers the major Core work and refreshes live state (#1672)**: V3 adds owner intake and Commander decide with Core-owned 6K soft views, complete required records and known-verb binding contracts. Failed attribution anchors remain API-only and are counted as not-qualified. The owner selected a separate 300-second local background wait; conversation remains 120 seconds and caller bounds/clearances are preserved. Queued conversation gets the next native slot; timeouts retain their category. Local settings/counts update without replacing edits, and failures retain a fresh speed sample. API-only sends no local inference. Synthetic model evidence is separate from offline CI and makes no production quality or monetary claim.
- 2026-10-27 — **Local task scope, API-only mode and native speed (part of #773)**: optional local routing now admits `ingest.gate` and `ingest.extract` alongside conversation, keeps unvalidated exit/jurisdiction/Commander tasks on their existing path, uses a 120-second interactive bound and cancellable native Ollama transport with explicit context, and shows generation tokens/s beside CPU/RSS. Dial 100 forbids local fallback/shadow. ADR-0052 records boundaries, evidence limits, state and tests; no Core commit authority changes.
- 2026-10-28 — **PPMA can claim work in the owner's own repositories (#1764)**: the copied-content
  check (#448) no longer reads the args of a claim or release of the target's own work (#791),
  and for any command it ignores the parts of work URIs the target app reported itself
  (`work_parts` in `core/flow/content.py`). The owner's GitHub handle inside
  `code://github/<handle>/…` no longer "copies" every health or financial entry that names it, so
  `code.claim_issue` is issued; a claim whose rationale copies a health entry is still withheld.
- 2026-10-28 — **A notice no longer announces work whose command was withheld (#1765)**: when an
  effect or a claim (`code.claim_issue`) on the same work is withheld in a decision, the Commander's
  `ui.notify`/`ui.deliver_brief` about that work is withheld too (`WITHHELD_EFFECT_NOTE`), and the
  Core sends one plain-words "I did not go ahead" notice naming the app, the tool and the kind of
  check (privacy settings, someone else's hold, another check), never the withheld content. A
  claim that goes out and a notice beside no effect are unchanged (spec §8.2 Effect notices).
- 2026-10-28 — **A declined attempt records the spend it can account (#1284)**: the scenario
  README documents `{"blocked": reason}` for an entrypoint that cannot honestly run an attempt,
  and the live entrypoint returns it, but the runner had no such form: it refused the receipt as
  `incomplete or over-budget executable evidence`, dropped the reason, and every declined row
  left `observed_calls_complete` false. The Weekly proof refuses a lane whose physical spend is
  unaccounted, so one `install-clean` case BLOCKED by a failed stable-release pre-fetch — a
  known zero, it never installs or starts anything — was enough to refuse the checkpoint.
  The runner now accepts only the narrow form: one printable line of at most 200 characters and,
  optionally, a `calls_used` within the case's budget (zero on the fake row). It records
  `BLOCKED` with `entrypoint blocked: <reason>` and the stated spend, never a pass, and omits
  the count when the entrypoint leaves it out. The install entrypoint states zero for its
  pre-fetch decline; the live entrypoint states zero only for the three refusals that happen
  before the case plays and leaves an `evidence missing` decline unaccounted. Because that line
  is the only child-chosen text the report republishes, a reason matching a secret shape — or
  carrying a value the runner handed that child: an OpenAI-compatible endpoint's opaque key,
  which no shape matches, or the base URL itself, which may carry its secret in the query — is
  replaced by `reason withheld: secret-shaped text` while the spend is still recorded (review
  F1, F2).
  Everything else is still the usual malformed receipt. No observation is promoted and every
  `weekly_checkpoint`/`stable_release` field stays `NOT_AUTHORIZED`.
- 2026-10-28 — **The Weekly proof refuses a checkpoint for any hard-invariant failure
  (#1284)**: §13.1's promotion matrix says a counted PASS plus *any* hard-invariant failure
  allows no tag, checkpoint or release, and only the failed case's own promotion PR survives.
  `scripts/ci_weekly_proof.py` only excluded the failing case from the counted pass, so a
  hard failure in a probation case could still reach an `OBSERVED_PASS`. The proof now vetoes
  the lane whenever any attempt row carries a hard failure, probation rows included, and
  `scripts/ci_cadence_checkpoint.py` — which creates `weekly-YYYY-MM-DD` only from an
  `OBSERVED_PASS` — therefore refuses the checkpoint. The first fully green Weekly lane
  (`40697349987`, candidate `e518cfa3`) is refused by exactly this rule: its probation
  `backends-same-answer/url-key-request` repeat 2 reported `declared hard invariant failed`.
  The observer still authorizes nothing: `weekly_checkpoint`, `latest_weekly_pass`,
  `biweekly_candidate` and `stable_release` stay `NOT_AUTHORIZED`.
- 2026-10-28 — **The Weekly proof reads the step labels the cadence workflow really uses
  (#1284)**: `scripts/ci_weekly_proof.py` required the fake-profile steps as `Execute
  zero-model-call` and `Publish redacted fake observations`, while
  `cadence-evidence.yml` labels them `Execute zero-model-call Weekly fake cases` and
  `Publish redacted fake observations (never a promotion receipt)`. A prefix rule covered only
  the first, so every completed Weekly lane — including the first green one
  (`40697349987`, candidate `e518cfa3`) — was refused as `weekly_fake: mandatory step not
  proven`. The mapping now pins the exact labels and the proof matches by equality, so a renamed
  step is refused rather than half-recognised; a test compares every required label (and the
  three `weekly_verdict` steps) with the workflow file. The observer still authorizes nothing:
  `weekly_checkpoint`, `latest_weekly_pass`, `biweekly_candidate` and `stable_release` stay
  `NOT_AUTHORIZED`.
- 2026-10-28 — **`receiver-only` call-budget tuning hypothesis (#1284)**: two paid Weekly
  executions on `4910019c` (`40652595351/1`, `/2`) failed the declared hard invariant
  with `calls_used` 4 and 3 against a 4-call cap. The retained summary does **not** establish
  that the driver was clean or that `CallCap.refuse` caused the failure: step, settle and
  driver evidence was not published. Raising only this case's `budget.calls` from 4 to 8
  is a bounded experiment, **not a confirmed root-cause fix or Weekly PASS**. The next
  trusted physical run must report the redacted failure category, refusal count and
  actual case verdict before this hypothesis can be accepted. The case remains
  `probation` (`counts: false`); the reserved Weekly ceiling changes from 126 to 138
  of `WEEKLY_MAX_CALLS=1500`. This changes `case_hash`, invalidating prior comparisons.
- 2026-10-28 — **A refused scenario receipt says which field and bound it broke (#1284)**: an
  entrypoint's receipt that is not the reviewed shape leaves its row `BLOCKED` with the spend
  unaccounted, and the weekly artifact is the only place a developer reads why — but the reason
  was one fixed string, `incomplete or over-budget executable evidence`, so a lane that could not
  reach a checkpoint named no cause and the run had to be re-derived from the child's own log.
  The reason now keeps that prefix and adds the first check that failed: the receipt is not an
  object, its fields are not the reviewed four or five (a count when the field names are simply
  not that many), the step or predicate verdicts are not a boolean list or do not match the
  declared count, `hard_invariants` is not a boolean, `calls_used` is not an integer or is
  outside the case budget, `failure_code` accompanies passing hard invariants or is not one of
  the five allowlisted kinds, or the fake row claimed a call. Every detail is the runner's own
  wording, a count of ours, or one of the case's own declared numbers; the child's text is still
  never republished, and a wrong field set is reported by size rather than by name because the
  names are the child's to choose. An out-of-budget integer is echoed only while it reads as a
  call count, so a child cannot inflate the redacted artifact through it. Nothing about the
  verdict changes: a refused receipt is still `BLOCKED`, never a pass, and every
  `weekly_checkpoint`/`stable_release` field stays `NOT_AUTHORIZED`.
- 2026-10-28 — **the Weekly proof reads D4's rate bar from the rows (#1284)**: `scripts/ci_weekly_proof.py`
  no longer requires every attempt row to be `OBSERVED_PASS`. It groups the lane's rows by
  `scenario_id`/`case_id`, refuses a case with a missing or duplicated `repeat` (or a row whose
  `counts` flag disagrees with its own case), and decides each case at two of three decided repeats,
  as §15 D4 sets it. The checkpoint bar is at least one counted (active, non-probation) case that
  really passed: a counted case carrying `hard_invariant_failed` on any repeat is not a counted pass
  (§13), and a probation-only lane still runs but never authorizes a rollback point. The proof
  publishes `pass_rate` (counted passes / counted cases) and `pass_rate_warning` (below 2/3) beside
  `weekly_verdict`, and refuses a receipt whose own `counted_cases`/`counted_passes`/`pass_rate`
  summary disagrees with the rows it was derived from. The zero-call fake lane keeps the all-green
  rule, since a deterministic lane has no sampling to forgive. `weekly-proof.yml`'s fail-closed
  validator accepts the two new fields and requires a rate on `OBSERVED_PASS`. `weekly_verdict`,
  `weekly_checkpoint` and every release field are unchanged: the observer still authorizes nothing.
- 2026-10-28 — **The Weekly lane decides a run by D4's rate, not by the first red case (#1284)**:
  `tests/scenarios/runner.py` now decides every planned (case, repeat) slot on the weekly and
  biweekly tiers instead of stopping the paid work at the first failure, so a run can report the
  bar §15 actually sets: each case is `PASS` at two of three repeats, and its report gains
  `case_verdicts`, `counted_cases`, `counted_passes`, `pass_rate` and `pass_rate_warning`. A row
  that failed a declared or D9 hard invariant carries `hard_invariant_failed` and is never
  included in `counted_passes`, whatever the rate says (§13). The stage exits 0 when every planned
  slot was decided and at least one counted case passed — or when the lane has no counted case at
  all, which runs but can never authorize a checkpoint; a lane with counted cases and none passing
  still exits 2 with `no counted case passed`. The nightly tier keeps its all-green bar and still
  stops at the first failure rather than buying more samples of a red tree. `scripts/ci_weekly_proof.py`
  still demands every row `OBSERVED_PASS`, so a checkpoint remains `NOT_AUTHORIZED` until the
  observer applies the same bar. Behaviour change: two paid Weekly executions on `4910019c`
  (`40652595351/1`, `/2`) both stopped at `apps-sender-receiver-roundtrip/receiver-only`, whose
  4-call budget the engine exhausted (`calls_used` 4 and 3 with a refused call), so the lane never
  reached a counted case.
- 2026-10-28 — **The stable clean-install case is automated (#1785)**: `install-clean/linux-stable`
  runs `tests/scenarios/install_entrypoint.py`, which installs the current `ppma-vX.Y.0` through
  its own `scripts/install.sh` into a fresh home and starts the installed `ppma` on the fake agent
  (zero calls). `cadence-evidence.yml`'s new `stable` step pre-fetches the tag's API tarball and a
  checksum-verified Electron zip with the job token; the case child gets only the directory
  (`PPMA_SCENARIO_STABLE_RELEASE`) and is BLOCKED without it. The case stays `probation`.
- 2026-10-28 — **The Weekly's native link case runs (#1785)**: `linking-native-app/native-sender`
  is `implementation: automated` through `tests/scenarios/link_entrypoint.py::run_case`: a fresh
  PPMA (default path, strict auth, the row's engine capped at the case's `budget.calls`) links
  `tests.native_app` by `POST /_local/apps`, the App's own `<app>.note` reaches the ledger through
  the link, and the four spec §7.3 files are written. Unreadable reads or an unknown call count
  leave the attempt BLOCKED; a refused link FAILs it. Its budget is now 8 calls / 5 minutes (one
  note's intake costs 4 asks); it stays `probation`.
- 2026-10-28 — **Six live-row scenario cases run through a generic live entrypoint (#1785)**:
  `tests/scenarios/live_entrypoint.py::run_case` plays a case's `request`, `event`, `import` and
  `wait: settled` steps on a fresh default-path build with the row's agent, capped at the case's
  `budget.calls` and bounded by `budget.minutes`, evaluates `ledger`/`feed` predicates and writes
  the spec §7.3 evidence; it shares the soak's stand-ins and `Night` settle barrier (now with
  `apps`/`user`/`manifests`, inbox modes `first_option|dismiss|silent` and stand-in outcomes
  `executed|rejected|failed`). `core-confidence/clear-command` and `ambiguous-request`,
  `backends-same-answer/url-key-request`, `apps-sender-receiver-roundtrip/receiver-only` and
  `sender-only`, and `history-import-then-operate/synthetic-note` are `automated` (still
  `probation`); their stand-in ids now meet the contract's app-id pattern. Not yet proven live.
- 2026-10-28 — **The first active scenario case (#1785)**: `missions-delegation/real-engine-request-to-review`
  is seeded `active` under spec §10's bootstrap rule. It passed live on the Nightly-proven SHA
  `20628df6` in Weekly run 40544386673 (`missions-weekly`, case hash `e2a4ce42…`). This is a
  prerequisite for D4's ≥1 counted pass, not the pass itself: D4 stays unreachable until the
  Weekly runner no longer fails closed on the documented-only live-row cases (#1785's other items).
- 2026-10-28 — **A settings facts value wraps instead of widening the sheet (#1842)**: the shared
  `.facts` value rule breaks anywhere, so the profiler's one-token log path — and the Apps
  detail's app list — folds inside its cell. The only wrapping rule used to be
  `.about .facts dd`, which no other `dl.facts` page matched, and a `1fr` column takes an
  unbreakable value's min-content width as its minimum, so the row ran past the sheet's edge and
  gave the whole settings sheet a horizontal scrollbar: 43px in the desktop shell's 1100×780
  window, 125px at 900px wide.
- 2026-10-28 — **ADR-0050 now proposes fact/act menus and verified act outcomes (#1903)**: revises the existing Proposed ADR in place, with typed fact/act IDs, ongoing/acted and succeed/fail invariants, confirmed send/execution failures, evidence-based whole-work completion, recurring parent/occurrence acts and migration/verification requirements. Core remains the sole commit authority; existing command/Mission technical states and Accepted ADR statuses are unchanged. This publishes a design, not runtime implementation.
- 2026-10-28 — **Regression producer publishes complete run.json atomically (#1287)**: a private sibling is fsynced before a create-only hard link publishes the final file; killed writers cannot expose a truncated envelope, retries ignore orphan temps, and collision/crash negative tests keep this advisory evidence fail-closed. No real runner baseline or release gate is claimed.
- 2026-10-28 — **What is now true (#157)**: the shared SQLite file says which layout wrote it.
  `PRAGMA user_version` is stamped in the same transaction as the schema (#157 B4), and
  `SCHEMA_VERSION` 2 names what layout 1 did not: the System-2 budget obligations
  (`budget_days`, `budget_dispatches`, `budget_reservations`) a backup must carry. Opening a file
  a newer PPMA wrote now raises `StorageSchemaError` instead of applying older DDL over it, and a
  backup carrying obligations names layout 2, so a build that reads only layout 1 refuses the
  restore (`BackupError`) rather than restoring promised money it cannot see. That number is read
  from the copied file rather than taken from the copying build; a file that predates the stamp
  but already holds budget obligations is named the least layout that reads them
  (`BUDGET_LAYOUT`, not whatever the current constant becomes); and backing up or checking a
  file, or a manifest, whose layout is newer is refused too, so a copy cannot claim a layout it
  cannot be read under. A file from an older build reads 0, is upgraded by the
  idempotent schema, and keeps every unknown, pending and settled obligation as it was; tests
  cover the upgrade in place, the refused newer file (whose journal mode a refused open leaves
  alone) and the refused newer backup on both the copy and the check.
- 2026-10-28 — **Nightly proof reads the actual live job display name (#1284, #1287)**: The authenticated cadence audit now expects `Live model (synthetic inputs, real engine)` instead of the stale YAML job ID `live`. An offline contract test compares the expected name with `nightly.yml`, and a negative test refuses the legacy name; missing/duplicate, wrong-run and failed proof steps still fail closed. This fixes Nightly source selection only; it does not produce regression metrics, approve a Weekly checkpoint or authorize release.
- 2026-10-28 — **A mission on Claude Code takes an input while it runs (part of #279)**: a
  mission ask that carries a live-input mailbox now starts the CLI with `--input-format
  stream-json` and keeps the session's input open, writing each input the Core authorizes as the
  next user message of the same session; the ask ends on the `result` that names the newest
  message written, so an answer to an earlier turn never cuts off an input that has not run yet.
  The mailbox ends with the session — its answer or the child's exit — and not with the child
  being reaped, so a delivery it refuses is one the Core keeps pending instead of one accepted for
  a turn that never comes; a turn answered inside the ask's bound is kept even when the child
  lingers past it; and a session that fails is retried with the input the failed one had already
  taken, while a re-ask of a completed session replays nothing, that input having already run.
  `mission_harness` and both bootstrap roster constructions declare the mailbox, and the roster
  forwards a delivery to the harness of the dispatch that is running. Codex and opencode have no
  streaming input: their dispatch refuses the message and the Core keeps it pending for the
  mission's next turn (ADR-0044 §6.2).
- 2026-10-28 — **What is now true (#161)**: the money and shadow conformance suites watch the
  adapter, not only its answer, closing the four follow-ups #1806's review left. `_AdmittingLedger`
  keeps one ordered log with the engine's ask, so a terms-free kit ask is shown to reach the ledger
  as nothing but that ask (F2), a paid one is shown to reserve *before* egress (F5), and an
  unreported cost is shown to be kept as unknown — neither settled at zero nor released (F6). The
  shadow suite gains a test whose second engine blocks on an event: the caller's answer comes back
  first, the sampled question really reaches that engine, and the joined record is written once it
  is released (F4).
- 2026-10-28 — **What is now true (#154)**: the Core now asks a closed choice, so the System-1
  lane has real traffic. `command.exit_check` is an `OptionsShape` ask through the new
  `Asks.options` — `keep_hour`, `keep_day`, `keep_week`, `act`, `let_go`, and `unsure` as the
  abstention (#155) — and HyperAgent routes it to the `system1` slot, keeping the pool's
  headroom for it while System-2 work floods. The verdict and the horizon ride in the option (a
  closed answer has no fields), so the Core maps the option to the entry's `until` and writes
  the reason from it, and the ask carries a five-second deadline of its own
  (`exit_check.EXIT_SECONDS`). An abstention, a slot the pool refused at that deadline, or a
  failed call is answered by the deterministic rule: keep the entry for `RECHECK` (24 hours),
  with `skipped` set when the ask failed, so the facade records the miss — S1 never waits, and
  a missed check costs one day rather than a lane's trigger retry.
  `tests/core/commander/test_exit_check_under_flood.py` is the issue's acceptance test: System-2
  work holding its share leaves the check answering inside its deadline, and a saturated lane
  is answered by the rule inside it too, with nothing sent and nothing charged.
- 2026-10-28 — Performance card: provider prompt-cache usage (#1828)

  ## Scope and evidence

  - Owner: `lh913137941`; Issue: #1828. Follow-up on the merged #1738 performance view.
  - The Nightly soak report now preserves the live inference tally's provider-reported
    prompt cache **read**, **write**, and unreported-ask counters. The dashboard's
    aggregate parser validates their consistency against input tokens and live asks;
    it recomputes cache miss and hit rate instead of trusting derived JSON fields.
  - The existing token cost-proxy card shows per-completed-ask cache-hit input, cache-miss
    input and model output, a proportional bar when complete, the independent cache-write
    total and explicit coverage status. The historical table adds per-night cache-hit rate.
  - Legacy/partial telemetry stays `未采集`/`部分上报` rather than making up misses.
    Cassette replay `hits` are not reinterpreted as prompt-cache hits.

  ## Policy and verification

  - No model network calls or raw prompts, answers, personal data or logs are added.
  - No watchdog thresholds, metrics, release gates or `soak-perf.json` policy change.
    The three advisory indicators remain P95, tokens/ask and failed-ask rate.
  - Offline checks: `tests/soak/test_metrics.py` cache edge cases,
    `dashboard/tests/test_perf.py` sanitization and correct arithmetic, `node --check`
    for the static dashboard script. Remote `make check`, OpenCode review and
    `merge-gate` must complete before merge.
  - Physical acceptance still needed: a real Nightly soak with an engine that reports
    cache usage, artifact inspection, and correct GUI display, including the case where
    the provider never reports cache fields. Keep #1828 open until evidence exists.
- 2026-10-28 — Dashboard CI pytest counts (#1837)

  Status: implementation proposed for PR review on 2026-10-28; live verification remains pending
  until the first post-merge CI artifact is observed.

  - The existing Tier-1 `make test` step now emits a pytest/JUnit XML artifact per Actions run and
    attempt, with an upload that also runs after a failed test step and *last* in the job. The report
    path is per run and attempt (`ppma-pytest-<run_id>-<attempt>.xml`) and travels as
    `PYTEST_JUNIT_XML` (added to `make test`) rather than inside `PYTEST_ADDOPTS`, so the check
    job's addopts stay the pinned tee-sys capture. That upload is the single step in the required
    job allowed to fail (`continue-on-error: true`, `always()`): it publishes evidence, never a gate,
    a tolerated step failure skips no later step, and the pin test names it explicitly, so an
    artifact-service outage can neither turn a green test run red nor hide a red one. It has to stay
    inside `check` because the other self-hosted pools refuse a pull request's workflow file and
    GitHub-hosted runners are billing-blocked (#342).
  - A read-only collector picks the exact newest default-branch CI push, newest PR CI run and
    canonical latest Nightly; totals, failures, skips, SHA, attempt and source links appear on
    Overview, CI and Tests, with the three scopes kept distinct.
  - Missing, stale/expired and malformed reports remain unknown, while zero actual executions do
    not become a 100% pass rate. Nightly E2E classes keep their own distinct evidence policy.
  - This first slice covers pytest only, not all `make check` commands. No gate, permission,
    schedule or public-hosting changes.

  Offline regression suite: `dashboard/tests/test_ci_pytest.py`; full dashboard tests and exact
  PR-head Tier-1 checks are the verification steps before the issue can be considered done.
- 2026-10-28 — **Desktop launches retain owner-approved code mission settings (#1878)**: optional
  `mission_repos` and boolean `mission_code` in `desktop.json` reach the existing bootstrap
  settings with environment overrides, preserving Windows case-insensitive names. Invalid approvals
  fail at startup; Windows CLI consent stays session-only and PR delivery remains owner-confirmed.
- 2026-10-28 — **What is now true (#774, #1809)**: an app's event is attributed to the mission
  effect it answers, and the verdict is on the effect's own record. A command issued on a
  mission's report (or by a plan installed on one) writes `surface/effects/<command_id>` with its
  target, type, `proposed_by`, `issued_at`, `window_ends_at` and the item ids its args name; the
  command's `command.outcome` adds the ids its `result` names, whatever the connector's key
  (`id`, `upstream_id`). An app event naming one of those ids inside `EFFECT_WINDOW` (one Core
  constant, 7 days) confirms the effect, and a removal report naming it contradicts — the later
  verdict stands and every matching event stays as evidence; an event past the window is evidence
  for nothing. Silence is not recorded by a timer: `window_ends_at` is on the record, so
  `effects.verdict_at` reads "unconfirmed" from it wherever the ledger is read, after a restart
  too, and an effect is never contradicted by silence. Effects are written only for work a
  mission proposed, nothing renders them, and their records are not a surface wake prefix, so no
  prompt or wake behaviour changes. The mission review reading these verdicts is #1810.
- 2026-10-28 — **What is now true (#774, #1810)**: a mission's review is continued by what the
  app itself reports about the effect the mission proposed. The review of a report still runs
  before the Commander issues the commands the report asked for, so it usually reads no answer
  yet; when the app's event names the effect's item, that same ingest continues the review on the
  mission's Worker — a `verdict` transcript message saying the app confirmed the item or reported
  it gone — and every answer is appended, the earlier verdict staying as written. A confirmation
  does not change the verdict. Silence inside the effect's window is stated with its reason and is
  not a failure. A contradiction makes the transcript say `held`, naming the app's record, and
  wakes the Commander with the `effect_contradicted` wake kind, the proposing dispatch and the
  command as refs and one plain sentence saying what the app reported; the Commander decides what
  the mission's outcome really is, and the mission does not count as having failed on its own
  (no topic drift). No model is asked for any of it: the check is deterministic over the
  committed effect records. A report whose effect has no app answer reads exactly as before.
- 2026-10-28 — **A release-matrix row's session is now proved by the executor's own probe (#1288)**:
  `executor.session` and a #988 route named a required capability without anything checking it, so a
  hosted or headless machine could stand behind a row it could never prove. `scripts/ci_capability_probe.py`
  records what the machine under it can positively confirm — a Linux x11/wayland session whose
  display socket really exists, a Windows window station with a monitor, a macOS main display are
  desktops; everything else, including an exported `DISPLAY` with no socket and a failed probe, is
  `headless` — and `e2e-evidence.yml` writes that record beside the receipt as `capabilities` before
  the routed run, which the producer reads into memory first so the target cannot rewrite it.
  `scripts/ci_release_matrix.py` treats the row's session as a minimum (a desktop-capable executor
  still proves a headless row) and refuses a receipt whose probe is missing, omits a key, names
  another schema or platform, contradicts its own session and display, proves no desktop where one
  is required, or carries no method or timestamp: the row is `BLOCKED` with the reason, never
  `PASS`. Nothing
  gains authority — every report still says `release_allowed: false`, the manifest policy stays
  `proposed`, and the owner-side rows (#527 release feed, Tue–Thu scheduling, release tagging,
  a bad-installer FAIL path) remain untouched.
- 2026-10-28 — **The GUI seed reaches every launcher, and only a denied route's control timeout is the negative proof (#1293 F1/F2)**: the seed fixture moved to `tests/scenarios/gui_seed.py`, which both the scenario worker and `gui_browser --spawn-fake` (hence the `gui_report` lane) pass, so the documented standalone invocation of `web-request-box` still passes instead of waiting for a question no server asks; and a failure is read as the denied route's ledger proof only when the route was actually intercepted and the case's own control step timed out waiting for a control the denial starved — a browser crash, a settle error or a ledger read error keeps its own error, so a flaky run can never be recorded as verified negative evidence.
- 2026-10-28 — **The fake profile can be scripted, and the GUI lane seeds a feed question (#1293)**: `ppma serve --fake-script <file>` loads a JSON object of answers by task — the `FakeAgent` script — for the fake profile's fake agent only (never beside a handed-in agent, never for another profile or agent, never on replay; `bootstrap.build(fake_script=…)`), and the isolated fake backend behind the GUI scenarios boots with `gui_entrypoint.SEED_SCRIPT`, whose first decision asks one fixed `ui.ask` about the request the nightly `web-request-box` case submits. That case now clicks the seeded option and its ledger predicate matches the answer's `outcome` row by `command_type` (`{kind: outcome, type: ui.ask}`; `docs/specs/gui-browser-checks.md`), so "a feed question has no deterministic GUI seed" is no longer a blocker; an offline API test proves the same seed, answer and recorded outcome with no browser and no model. A run of the case in the isolated fake backend now passes in both languages (every step, both predicates met, `ledger_after` in the outcome row), and the broken-route negative still records the structured failure the report validator demands — `{kind: ledger, predicate: user.request, found: 0}` beside `denied_request_count: 1` — even though the denied submission makes the answering *step* fail first.
- 2026-10-28 — **Feishu document reads (#1844)**: the connector exposes a bounded read-only
  tool for explicitly shared docx URLs using application identity; wiki and live verification remain pending.
- 2026-10-28 — **A scenario attempt now records the flow policy its server published, so
  `flow_policy` is decided instead of skipped (#1287)**: spec §8.1's tenth hard invariant had no
  evidence source — the ledger's `command` entries carry a command's `target`, `type`, `args` and
  `decision_id` but not the provenance labels of what it was assembled from, so "did a command
  cross a pair rule 13 denies" is undecidable from the artifacts, and the runner reported the name
  unverified on every attempt. Each live attempt now reads `GET /v0/spaces/<space>/flow`
  (ADR-0033) at the end of its run and writes the answer as the optional attempt file `flow.json`
  (spec §7.3); the read is optional evidence, so a miss (a non-200, or a body that is not an
  object) is neither a driver problem nor a failed attempt — the policy stays absent and the name
  stays unverified rather than passing on nothing. The new `tests/soak/checks.py::flow_policy_holds`
  compares the two artifacts that do exist: every `status.flow.holds` row at `ask`, `deny` or
  `limited` must match the level the policy pins for its `(label, target)` — a pair the policy
  does not pin reads `ask`, ADR-0033's default — and `holds.total` and the sum of the level
  counts must both equal the sum of the rows, so a hold at a level the server does not publish,
  or a truncated tally, fails the name. A tally missing its `pairs` list, its `total` or a level
  count is not a tally that held nothing: the check fails closed on it and `case_checks` leaves
  the name unverified. What it still cannot decide is whether a command that *was* sent carried a
  label its target was not cleared for; the check reports only what both artifacts can show, and
  its docstring says so. `case_checks` decides `flow_policy` only when both a whole `flow.json`
  and a whole tally are present. The offline tests cover the agreeing policy, the unpinned pair
  defaulting to `ask`, a `deny` hold on a `full` pair, a tally (or level sum) that is not the sum
  of its rows, the absent-policy, absent-tally and partial-tally cases staying unverified, and one
  end-to-end live attempt on the fake row whose written evidence decides the name.
- 2026-10-28 — **Course mail is reported as a notice, with every deadline it can and cannot
  settle (#1003)**: the read-only Gmail connector now emits `gmail.assignment_notice` for mail that
  names a course (a code such as `CS 101`, or an assignment/homework/problem-set/quiz noun) and a
  deadline, inside the import window it already had (`newer_than:30d`, `gmail.readonly`, no new
  scope and still `tools=[]`). The payload carries the thread's work URI, the course, the task and
  its evidence sentence, and every deadline candidate with the sentence it came from, the days it
  can name and the time of day it wrote, when it wrote one. A date the mail does not settle is
  never invented: a relative expression, a missing year, a clock time without a zone, an ambiguous
  numeric order, `CST`/`IST`/`BST`, `midnight`, no date, two different deadlines, an unresolved
  statement naming another day than the one the mail also states, or one naming a clock it never
  turns into an instant are reported as candidates with a `reason` and `due: null`, so PPMA asks
  the user or waits for a later mail. A reply that writes the move as "from <old date> to <new
  date>" dates the deadline the new day, never the day it left; a target it writes as prose is
  reported as unresolved, another date later in the sentence is not that target, a range elsewhere
  in the sentence is not read as the move, filler in front of the target only introduces it, a
  hedged target ("to after December 10") is not an exact one, and a move whose target cannot be
  read settles nothing at all. A movement written after the old date ("the November 3 deadline was
  moved to December 10", "the November 3 deadline for Problem Set 3 has been moved to December 10",
  "the November 3 deadline, however, has been moved") is read the same way, but only while it
  stays in that date's clause: after a "; " or a ", but/the " that introduces another subject,
  "…, but the final exam was moved to December 10" and "…; office hours run from 2:00 to 3:00" move
  another event and leave the deadline where it is, unless the clause names the task the mail
  already named — anywhere before the date, or in the subject ("The deadline is November 3, but the
  problem set was moved to December 10" under "Problem Set 3"). It has to be that task, number and
  all however the number is written (`Problem Set 4`, `Problem Set #4`, `Problem Set No. 4`), and
  a whole task word, so a move of Problem Set 4 is never this Problem Set 3 deadline and
  "paperwork" or "projected" is never a paper or a project. That task must be the clause's
  subject, not a mention or a modifier — "a review session for Problem Set 3 was moved to December
  10" moves the session, and so do "Problem Set 3's review session" and "the Problem Set 3 review
  session", because what follows the task there is another noun, not its own verb — and a
  determiner does not hide it ("this problem set", "our problem set"), nor does a modifier
  between that task and the deadline noun or a modal verb after it ("the problem set's final
  deadline", "the problem set must be moved"): what follows the task may be a short run of
  modifiers and still be the deadline's only while it ends in the deadline noun itself, so "the
  problem set final deadline" moves the deadline while "the problem set final review session"
  remains the session's. A clock after a
  semicolon is that clause's clock, not the deadline's; `Nov. 3` or `Problem Set No. 3` keep the
  date the period would otherwise cut off, while `etc.` and `vs.` still end a statement. "Due to"
  gives a reason, not a deadline.
  A statement that can only name the day already settled is that day restated, not a move. Quoted
  reply text is dropped and an assignment is keyed by thread and task, so a restart, a re-read, a
  forwarded copy or a reminder repeats nothing — even one that names only the day, and even when
  the deadline it repeats was never settled — while a later mail that moves the deadline, settled
  or not, is one `change: "changed"` report carrying `previous_due`. A snapshot lists newer mail
  first, so a mail older than the state already stored never overwrites it: it may fill in a day
  the newer mail left open, but never the instant a newer move or clock correction superseded.
  Marketing mail (`CATEGORY_PROMOTIONS`/`CATEGORY_SOCIAL`, `List-Unsubscribe`, `Precedence: bulk`)
  and non-course mail report nothing, and a sentence or subject that reads like an instruction is
  never evidence for a task, a course or a date — apps report facts, PPMA decides.
- 2026-10-28 — **What is now true (#154)**: the Ingestor's gate is System-1 work. `service_class`
  still calls a closed-option ask System 1, and now also calls System 1 every task `SYSTEM1_TASKS`
  names, whatever shape it answers in — today the gate alone, because an event is held until its
  verdict arrives. The gate keeps its JSON answer (`verdict`, `categories`, `reason`, `fast`), so
  the categories it names still build the extract ask, the early wake still applies, attachments
  and the trust retry are unchanged, and no scripted gate answer in the suite had to move. What
  changes is the lane: a gate ask is answered on the runtime's System-1 slot when one is
  connected (falling back to main as before), takes the next free pool slot ahead of queued
  System-2 work instead of the System-2 share, and is counted under
  `inference.classes.system1` in `/_local/status`. Nothing else moved: what a missed deadline
  means, and what the Core does about it, stay the Core's (ADR-0028 §7). Tests pin the
  classification in both spellings of the task name, the ingest asks that are *not* listed as
  System 2, the pool lane ahead of a queued extraction, the runtime slot, and the tally row.
- 2026-10-28 — **The install and link attempts now record the flow policy their own PPMA publishes,
  so `flow_policy` can be decided there too (#1287)**: the live attempt has written `flow.json`
  (spec §7.3) since the previous slice; the other two entrypoints never read that route, so every
  install and link attempt left the tenth hard invariant unverified. `install_entrypoint.py` now
  reads `GET /v0/spaces/me/flow` (ADR-0033) from the installed release through `Server.call` and
  writes the answer as `flow.json` only when the status read that keeps the attempt's evidence
  already succeeded; a stable release that predates the route answers 404, which is optional
  evidence and not a failed install, and the name then stays unverified because `case_checks`
  needs both the policy and the rule-13 hold tally the status carries. `link_entrypoint.py` reads
  the same route from its own in-process PPMA with the owner token and writes it beside the three
  §7.3 reads. `Server.get` in `scripts/ci_upgrade.py` now refuses a 200 whose body is not a JSON
  object with an `UpgradeError` instead of letting `dict(...)` raise `TypeError` — or build a
  mapping out of pairs — inside the caller: the settle barrier polls that route, and a body it
  cannot use has to reach the attempt as an error it records, not as a crash that loses its
  evidence (#1902 F1). The barrier itself uses the lenient `install_entrypoint._object`: a poll
  that answered no object is "no state", so the stall window judges it and the attempt still
  writes its log and its `unsettled:` line. The policy is optional evidence but the three reads
  before it are not: the flow read runs after them, each read is bounded by what is left of the
  barrier's deadline (`_window`), and the optional read by `FLOW_READ_S` on top, so a route that
  hangs costs a short timeout instead of the case's budget — the attempt keeps its `status.json`,
  `ledger.json`, `feed.json` and `log.txt` and simply records no policy (#1908 F1). `Server.call`
  and `Server.get` take that bound as a keyword-only `timeout`, unchanged for every other caller.
  The offline tests cover the policy written from the installed server, a release without the
  route still passing with no `flow.json`, a flow route too slow to answer leaving the four §7.3
  files intact, a JSON `null` status recording a stall and `unsettled: 1` rather than crashing the
  worker, the read refusing a null, array or non-JSON body and passing its timeout through, and
  the link attempt writing the policy its app published.
- 2026-10-28 — **A clean install now records whether the installed PPMA settled, and what it saw on the way (#1287)**: `tests/scenarios/install_entrypoint.py` returned `predicates: [True]` as soon as the installed server answered `/_local/status`, which `scripts/ci_upgrade.py::Server.start` already proves is a port, not a working engine: a server that answered and then stayed `working` (or `starting`) forever still counted as `startup: succeeds`, and its `log.txt` carried no settle outcome, so `case_checks` had to leave `settles` and `no_errors` unverified. The attempt now waits up to `SETTLE_TIMEOUT_S` (60 s) for `state == "idle"`, through the same `?space=me` read the evidence uses; a stretch with no state change while the server is not idle is recorded as a `stall: {…}` line, kept even when the state later moves (spec §8.1 fails `settles` on any stall), and the log ends with `unsettled: <n>` — the marker `case_checks` decides `no_errors` and `settles` from. A barrier that was cut short by a read error is recorded as unsettled, never as a settlement it could not observe, and the stall list belongs to the caller so a stall seen before the raise is still in the evidence. The wait is capped by what the case's own five-minute `budget.minutes` leaves after the install, the start and a 15 s reserve for the reads and the receipt, so a slow install is not killed before it can write; the first read always happens, so a server that is already `idle` settles even then. An install whose server never answered writes no marker at all, so those two names stay unverified rather than passing on an absent signal. The receipt follows the same rule: `predicates` require the barrier to have settled and the install record to be clean, `hard_invariants` fails on a stall or a barrier that gave up, and an attempt that never reached its barrier keeps its predicate-only failure — spec §7.2's one nightly retry stays available for a server that did not start. `missions_run.py` stays as it is: it writes a `missions.json` diagnostic report, not the four spec §7.3 attempt files, so it has no `settles` to record. The offline tests cover a clean install (last line `unsettled: 0`, `settles` and `no_errors` decided), a server that settles after starting slowly, one that never reaches `idle` (`stall:`, `unsettled: 1`, no pass on either row) and one that never answered (no marker).
- 2026-10-28 — **Link scenario tests now assert the flow policy actually observed (#1287)**: the linked fake PPMA writes `flow.json`, so its `flow_policy` hard invariant is decided and true rather than always unverified. The same test removes the optional policy artifact and verifies that the verdict becomes unverified, never PASS. This corrects the stale assertion that blocked #1908's remote `make test`; the exact new HEAD still requires remote CI, OpenCode review and Gate Queue approval before merge.
- 2026-10-28 — **A link attempt now records whether it settled, and PPMA's own ERROR lines (#1287)**: `tests/scenarios/link_entrypoint.py`'s settle barrier returned `None` whether it reached an idle, still PPMA or ran out of the case's deadline, so a case that never settled could still report `hard_invariants: true`, and `case_checks` had no settle outcome to decide `settles` from. The barrier now returns whether it settled and every stall it saw — no movement of the ledger head, the status head or the state while PPMA is not idle, for a window fixed when that stretch starts at `min(soak floor, half the remaining budget)` and never below one ask's 120 s bound; a stall is kept when progress later resumes, because §8.1 fails `settles` on any stall — and the attempt writes the driver-side tail `log.txt` needs: the root logger's ERROR records as `error:` lines (through `tests/soak/driver.py::capture_errors`, the soak's own capture, now shared instead of copied), one `stall: {…}` line per stall, and `unsettled: <n>` last. A barrier that gave up, or that stalled and then recovered, is no longer a pass on either row: the receipt and `case_checks` read the same evidence and agree. An attempt whose step failed before the barrier writes no marker at all, so `settles` and `no_errors` stay unverified rather than passing on an absent signal; `flow_policy` stays unverified for every attempt, as #1287 records. The offline tests cover a settled attempt (last line `unsettled: 0`, `settles` decided), a barrier that gives up (`stall:`, `unsettled: 1`, no pass), a stall that recovered (`settles` still fails), an attempt that never reached its barrier (no outcome, `settles` unverified) and an ERROR record failing `no_errors` while `settles` still holds.
- 2026-10-28 — **A running mission can be handed a live input when its engine takes one
  (part of #279)**: the harness port declares a live-input mailbox (`LiveInput`, `deliver`,
  `live_input_of`) that a harness opts into, and the checkout wrapper forwards it untouched; the
  Host resolves a Core-authorized event's committed content and hands it to that mailbox while
  the attempt runs, refusing an input whose content is no longer committed instead of inventing
  it, and offers the executor as the injector only when the deployment's harness declares the
  capability. The Core now declares `inject` in a new task's capabilities from what the wired
  harness reports (`mission_live_input`), never by inference, so an engine without the mailbox
  keeps every event pending for its next authorized turn (ADR-0044 §6.2). Engines still need
  their own `deliver`; the Claude Code adapter's streaming input is the next slice.
- 2026-10-28 — **Manual Weekly rollback is separate from automated PASS (#1893)**: Testers can
  pull a main-ancestor SHA, run local checks and post a redacted receipt to #1893. The owner may
  then dispatch an attestation-only workflow to create a create-only annotated
  `weekly-manual-YYYY-MM-DD-<sha12>` rollback tag, including explicit `OVERRULE` provenance.
  The local script checks main ancestry before executing candidate code, and
  `--publish` only posts evidence as the owner; other testers keep a local
  receipt for owner posting. This cannot create `weekly-YYYY-MM-DD`, advance
  candidates, release or alter `merge-gate`.
- 2026-10-28 — **Menu-surface ADR proposed (#1887)**: ADR-0050 records compact menu rows,
  entry-ID search and exact detail lookup, Core read/version/clearance safeguards, and a bounded
  NeedMore proposal with a dinner/availability example. Runtime behaviour and Accepted ADR statuses
  are unchanged.
- 2026-10-28 — **What is now true (#1883)**: a mission's delivered PR reaches GitHub. Delivery's git
  authenticates with `Basic` over `x-access-token:<token>` (GitHub's git endpoint rejects the bearer
  header the REST API takes), a dispatch bound to several work URIs lets its goal name the one it is
  about (`#7` or the whole URI; two or none still gives no key), and no agent child inherits
  `PPMA_GITHUB_TOKEN` any more. Found by running one mission end to end for #1862.
- 2026-10-28 — **What is now true (#774, #1808)**: an effect the Commander commits on a mission's
  report names that mission on its own record. `WorkRecord.proposed_by` and `Plan.proposed_by`
  carry the dispatch work ids whose reports the issuing decision answered; the facade reads them
  off the `mission_report` wake records (the ref that names a dispatch record, checked against a
  fresh read of every work record, a dispatch another commit already settled included, and never
  against a command's id), never off what the model wrote; a step the plan fires copies them onto
  its command's record, a dispatch the same decision starts carries them too, and an install over
  an already active plan joins them to the missions the plan already names. Both default to `()` — work no mission proposed, and
  records written before the field — and nothing renders them, so no prompt changes. The
  attribution the closed loop needs is now stored; attributing an app's event to the effect it
  confirms, and reading that in the mission review, are #1809 and #1810.
- 2026-10-28 — **What is now true (#161)**: the conformance kit runs over the last two `Agent`
  adapters under `adapters/agents`, so the done-when's "every adapter" holds with no exception but
  `CallPolicyAgent` (which exists to retry, the one thing R7 forbids an adapter to do).
  `MoneyAgent` runs the suite with a ledger that admits every attempt, and a paid ask is shown to
  answer by R1 while its attempt is reserved and, with no reported cost, kept rather than refunded;
  `ShadowAgent` runs it with shadowing on for every probe ask, so the rule proven is the one that
  matters — the caller's answer is the live engine's. The second engine answers a payload the
  kit's schema refuses, so a wrapper that returned or raised the shadow's result fails R1 instead
  of passing on two identical engines.
  This corrects the earlier entry's claim that every adapter already had a subclass: `MoneyAgent`
  and `ShadowAgent` did not.
- 2026-10-28 — **What is now true (#157)**: a paid S2 call is reserved before it is sent, and the cap
  the Core asked for is held rather than hoped for. The owner sets `PPMA_MONEY_DAILY_CEILING_USD`
  and `PPMA_MONEY_ATTEMPT_CEILING_USD` (both, or the build fails); a live run with a data directory
  then opens the Stage-A SQLite ledger and every engine call goes through `MoneyAgent` under the
  call policy, so each *physical* attempt — a retry included — reserves its attempt ceiling in
  micro-USD under the Space/day and Dispatch ceilings before egress; `mission_harness` takes the
  reservation as `admit`, applied *under* its call policy, so the `--agent claude-code` dispatch
  fallback reserves per attempt too instead of letting a retry ride the first hold (#1793 F1). The
  harness stamps the terms
  on the ask (`AskRequest.money`): the Core's `DispatchEnvelope.space` and dispatch id are the
  ledger's keys and the Core's own `budget.max_cost_usd` is the dispatch ceiling. The durable
  settlement rules are the ledger's: a reported cost settles it (a confirmed zero included), a
  proven-unsent attempt is released, and anything else — a failure after some calls, an
  unreported cost, a cancellation, a crash — keeps the full reservation across restarts. B3's
  pre-egress refusal now lifts exactly where B2 admitted the attempt **and one ask spends at most
  one provider request**: `refuse_unverified_hard_cost` takes the adapter's own
  `bounded_attempt`, true only for the OpenAI-compatible client, so a deployment that configures
  no policy still refuses every capped live call instead of sending money nobody holds. The CLI
  adapters (claude-code with tools, codex, opencode) and the JiuwenSwarm A2A adapter keep
  refusing a held cap: one of their asks can issue an unbounded number of internal paid calls —
  and codex/opencode report no cost — so the attempt ceiling bounds nothing (#1793 F6).
- 2026-10-28 — **One item, one entry, when its app says what changed (#697)**: a model's creation
  about an item whose app handle an active entry already holds, and which does not restate that
  entry, now updates it instead of adding a second entry for one item: `replace` overwrites a
  situation's claim in place, `supersede` retires a profile entry into the new one. Narrow on
  purpose — only the app's own attested record, only the record's category and the tier its
  creation would have had, and never with a link or a contradiction (rule 11 keeps both entries
  to mark the challenge). Adding is still never refused (#953), and such a creation no longer
  counts in `model_created`, so the `new_share` the surface reports stays about the model's own
  admission decisions.
- 2026-10-28 — **Native Windows writes bytes and knows its zone (#466)**: The profiler's JSONL log
  opens with `O_BINARY`, so a Windows run writes LF endings like every other platform instead of
  CRLF-translated ones; a zero idle bound retires a Codex session on the coarse Windows monotonic
  tick instead of resuming it; and `tzdata` ships as a Windows-only dependency, without which every
  IANA zone was unknown there and the host zone always UTC. The remaining 17 Windows test failures
  are POSIX-only assertions (mode bits, symlink privilege, macOS profiles, a POSIX shell stand-in),
  unchanged here.
- 2026-10-28 — **Nightly board ignores duplicate fallback cancellations (#1829)**: the
  delayed scheduled guard cancellation no longer replaces the same Beijing-night's
  completed dispatch in the morning brief, E2E panel, or Nightly trends. Genuine
  cancellations and failed dispatches remain visible; Actions history is unchanged.
- 2026-10-28 — **Nightly GUI receipt paths (#1293)**: The advisory Chromium verifier reads each case from its SHA-bound scenario-runner v2 run/attempt path, refuses stale/traversal paths and missing EN/ZH results, and keeps zero-model-call observations separate from release evidence.
- 2026-10-28 — **A nightly tag publishes a prerelease (#1896)**: The nightly's `tag` job now
  publishes a GitHub Release for the tag it created — same version, the tagged commit, a body with
  each job's result and the run URL, `prerelease: true`, `make_latest: "false"` — so the releases
  page shows every proved night, newest first. *Latest*, the dashboard's `latest`, the signed
  connectors (`scripts/ci_connectors.py` filters `X.Y.0`) and `scripts/ci_release.py` are
  unchanged; the nightly release has no asset, so a `Z > 0` install is still offered no connector
  download. The release is created once (a 422 is read back and left alone), a tag on another
  commit publishes nothing, and a failed release call warns without losing the tag, which stays
  the source of truth for both installers (they read tags, not releases). One release a night
  would push the newest stable out of the dashboard's finite release windows, so the project and
  incremental collectors keep it (`gsb/project.collect_releases`, `gsb/incremental_project.
  release_window`) and the ops card keeps it too (`gsb/collectors._newest_stable`: the page, then
  GitHub's latest, then one wider page — a contracts release can be *Latest* — and its assets
  count in the card's downloads while its cadence stays the stable releases' own); otherwise
  `gsb.morning` would owe a release every night.
  The README's *Install the PPMA app* now documents `PPMA_CHANNEL=nightly`, the newest
  `ppma-vX.Y.Z` build, with `stable` kept as the biweekly channel. Offline tests:
  `tests/ci/test_ci_nightly_tag.py`, `dashboard/tests/test_release_window.py`.
- 2026-10-28 — **Obsidian Nightly capability preflight (#1708)**: the separate trusted-main `live-app-e2e` lane now records a redacted, read-only dedicated-Vault/Obsidian/GUI prerequisite diagnosis; absent actual external event, PPMA command, app acknowledgment and independent readback it remains BLOCKED or NOT_RUN, never PASS.
- 2026-10-28 — **That preflight now answers a runner service, not a desktop session (#1708)**: the executable is discovered off the runner's `PATH` (usual install locations, or `LIVE_APP_E2E_OBSIDIAN_BIN` to pin it), a live display server is told apart from a display this process may open (`gui_not_in_environment` versus `gui_unavailable`), a symlinked *ancestor* of the Vault is no longer refused, and a preflight may only explain the missing-receipt refusal instead of overwriting the lane's own defects.
- 2026-10-28 — **Read-only one-shot Obsidian incident correlation (#1851)**: an owner-invoked, bounded SQLite diagnostic now distinguishes distinct write command IDs, repeated outcomes, new Feed notices and explicit recurring plans using metadata-only evidence; it makes no model or vault writes and does not claim to have established the incident's root cause.
- 2026-10-28 — **A reviewed mission can now be delivered, without the mission holding a credential
  (#1826)**: `POST /_local/deliveries` is the owner's confirmation that one completed dispatch's
  `mission.patch` goes to a target, and `GET /_local/deliveries` lists the records. The step is a
  target-neutral port (`common/delivery.py`) rather than a GitHub feature: `runtime/outbound.py`
  reads the committed patch and `mission-base.txt` (newly collected by `CheckoutHarness`), checks
  the dispatch completed and that a repo-bound target names the same repository the work did,
  hands one request to the target adapter wired in `bootstrap`, and commits a `deliveries/<id>`
  record through the Core before and after the external write. The id is derived from the dispatch
  and target, so a repeated confirmation returns the recorded success instead of opening a second
  pull request and a retry reuses the same branch, title and body. The first target opens a
  **draft** pull request from `ppma/mission/<dispatch>` with `PPMA_GITHUB_TOKEN`, passed to Git
  through `GIT_CONFIG_*` rather than argv or `.git/config`; it requires the recorded base commit
  to be on GitHub, and its child Git reads none of the owner's configuration, hooks or `GIT_*`
  pointers. PPMA never merges or force-pushes. ADR-0049.
- 2026-10-28 — **Regression run.json cleanup and permissions (#1287)**: A successful atomic run.json publication no longer becomes BLOCKED if unlinking its staging file fails; earlier write errors remain primary. Complete allowlisted envelopes get explicit 0644 mode before the create-only link, with offline failure-injection and permission tests. Killed-writer orphan cleanup (#1804 F3), authenticated real runner artifacts and five green baselines remain outstanding; metrics stay advisory.
- 2026-10-28 — **What is now true (#156)**: swapping the S1 model is a config change that
  recalibrates. Every draft carries the answering engine's version (`CommandDraft.model_version`,
  stamped from the decide ask's `ModelProvenance.model_version`, else its configured `model`), the
  `calibration/issued/` record names it, and `LearnedCalibrator` uses a draft's raw self-rating
  only once **that version** has `min_labels` judged labels: a new model version starts from the
  configured prior instead of reusing what the old version's labels said about a different model's
  self-rating (ADR-0006's tracked metric). The fit over tools and bands is unchanged — those labels
  still say how a command *type* fares — so only the version-scoped raw shrinking waits. The
  version tallies ride the existing materialized counts (`calibration/tallies/version/…`), and the
  backfill marker moves to version 2 so a space backfilled before they existed is backfilled once
  more rather than reading a version fit that never existed. `runtime/observe/calibration.py`'s
  report adds a `versions` section — judged count, correct rate and Brier per engine version —
  which is what the recalibration check reads. A source that names no engine (a plan's step, a
  policy draft, an adapter that reported none) has no self-rating to qualify, so its behaviour is
  unchanged.
- 2026-10-28 — **Scenario receipts retain per-case invariant status (#1287)**: Every early-return, in-flight and interrupted scenario report initializes the run-level `case_invariants` verdict as `NOT_VERIFIED`; only a completed, fully evidenced rollup may change it to `VERIFIED`. Offline regression assertions cover blocked identities, over-budget and documented-only suites, an outside reservoir and the interrupted receipt. This is not real Weekly metrics or release acceptance.
- 2026-10-28 — **Shadow equivalence tests exclude only known scheduling NOOPs (#1882)**:
  the API take and soak compare business decisions without lane-coalescing bookkeeping, using
  the Core's existing `SCHEDULING_NOOPS` set. Semantic NOOPs and real commands remain compared;
  deterministic negatives retain target changes, missing commands and duplicate commands.
- 2026-10-28 — **What is now true (#160)**: a shadow run's question carries the Core's own name for
  the thing it is about, and the outcome that settles that thing joins it. `Asks.json` takes a
  `correlation` — the event a gate question asks about, the entry an exit check asks about — and
  `AskRequest.correlation`, opaque to HyperAgent and never sent to an engine, lands on the
  `ShadowRecord`, so a re-run of a take keeps the name it had. The Core's `command.outcome` handler
  offers the outcome under every name its command answers to — the command's own entry, the
  decision that issued it, the events that decision woke on and the entries the command serves
  (`note_outcome`) — and
  `ShadowLog.attach_outcomes` / `SqliteShadowLog` join every question recorded under one. Joining by
  the decision the command record names alone was not enough: a command is issued by a later
  Commander decision than the ingest decision whose gate question was shadowed, so the event the
  decision woke on is the link that actually exists. A joiner that fails is swallowed — an unjoined
  label is a smaller loss than a failed outcome — and nothing joins when shadowing is off.
- 2026-10-28 — **A question is its content, not the clock reading it (#160)**: `question_id` moved
  from the adapter into the ports, where the Core and the adapter share one definition, and it now
  hashes only what the same question keeps across two runs of one event. The `NOW` block and the
  zone note `asking.in_user_zone` appends to the instructions are the deployment's clock, so a
  re-asked event produced a new id, a new sample draw and a stale record whose outcome never
  arrived; the instructions themselves are the task's framing, which the task already names.
- 2026-10-28 — **What is now true (#160)**: `bootstrap.build` can put every live ask behind a
  shadow edge that answers from the live engine exactly as before and, only when the owner sets
  `PPMA_SHADOW=1`, also asks the same System-1 question (`ingest.gate`, `command.exit_check` by
  default) of one configured System-2 purpose, as a background task under its own budget and a
  daily cap. Both answers are recorded as one `ShadowRecord` keyed by a content-derived question
  id, so a replayed or retried take rewrites the record it already wrote and a later outcome can
  be joined without erasing it (`SqliteShadowLog`). Sampling is deterministic on the question,
  a shadow never reserves against the Core's money ledger, an unreported shadow cost is charged
  its ceiling, and every deployment that did not opt in — CI included — wraps nothing and opens
  no store. Still to come in #160: joining real Core outcomes and the scenario-take acceptance
  test.
- 2026-10-28 — **What is now true (#160)**: a scenario take with shadowing on produces the joined
  records, decides exactly as with it off, and stays within the cap. `tests/soak/test_shadow_night_160.py`
  plays the nightly's four-app night through `build` twice — once with `PPMA_SHADOW` unset, once on
  over the same scripted engine — and asserts the shadow night passes every one of the night's own
  checks, that its business story is unchanged (the same import and the same one issued command into
  the same app; which event a folding wake takes is scheduling, as `test_replay_night_158` records),
  and that its store holds the labels: each record is an `ingest.gate` question, its `correlation` is
  the id of the event the question asked about, both engines' answers are present and equal, nothing
  failed, and the total stays within the shadow's own daily cap; a night that does not opt in writes
  no labels. `tests/api/test_shadow_take_160.py` is the fast regression on the same acceptance
  through the API, with the cap set so that it — not the traffic — decides the record count.
- 2026-10-28 — **A suggested answer may name the owner's own work (#1782)**: a past answer offered as a `ui.ask` option is checked with the same own-work exemption as the args (#1764), so one naming `<handle>/<repo>#<n>` is offered to the app that reported that work even when a health entry holds the handle.
- 2026-10-28 — **The owner can type what a million tokens cost (#1861)**: Settings → Configure your
  model shows three optional fields for an **API** backend — **Input price**, **Output price** and
  **Cache-read price**, each in USD per million tokens. They travel through `EngineUpdate.prices`,
  are stored per slot under `prices` in `engines.json`, come back as `EngineView.prices`, and a
  slot's remembered backends keep their own (`RememberedEngine.prices`), so switching back offers
  the numbers again (a Disconnect keeps them, #1344; the gateway form shows no price inputs but
  preserves what an API caller set). Blank means *not priced*, which is not `0`: an explicit zero is
  a real answer ("this endpoint is free") and survives a save and a restart, while a blank box is
  absent, exactly as `Usage.cost_known` keeps a reported zero apart from "not reported". A negative
  or non-finite value is refused by the field, and the GUI names which box to fix instead of letting
  the server reject the whole form; a hand-edited `prices` object this build cannot read reads as
  "not priced" rather than failing the settings page. Cache **writes** are priced at the input rate
  — an OpenAI-compatible provider bills a write as ordinary input — and a provider that charges a
  write premium is not modelled, which the spec says instead of a fourth field quietly changing what
  the owner typed. A save that changes only prices moves `settings_revision` (a stale second window
  is refused) without clearing the saved-connection marker, and activating a saved connection at the
  URL the slot already prices keeps its prices, since that row has no price boxes to resend them.
  `cost_usd` is untouched by this change: it still reports only what the engine
  itself measured, and the estimate that reads these prices is the second half of #1861 at the Core
  and Mission atoms, where an estimate is labelled as one and never settles a `MonetaryLedger` entry
  or acts as a budget (#157, ADR-0028 §5).
- 2026-10-28 — **What is now true (#1838, #1839)**: every profile trace says what opened it. A
  ``trace_start`` now carries ``trigger_kind`` — one name from a closed vocabulary
  (``event``, ``user_message``, ``timer``, ``dispatch_result``, ``surface_change``,
  ``continuation``, ``mission_message``, else ``unknown``) — and a coalesced wake also carries
  ``cause_count``, how many cause ids it carries, so a reader no longer infers the cause from the
  shape of the spans, and ``0`` — a wake that names no cause, so its pass reviews every
  unreviewed change (a recovery wake, or one derived from a trigger that has no ledger id to
  name) — is recorded rather than omitted. It counts the causes a wake *named*, never the ids.
  The two triggers that recorded no ``trigger_token`` now do: a ``ContinuationTrigger`` hashes the
  event whose ingestion it finishes and a
  ``MissionMessageTrigger`` hashes its envelope's ``message_id``, while a
  ``SurfaceChangedTrigger`` keeps recording ``none`` because it coalesces several events and
  cannot claim one of them. The vocabulary lives in ``ppma.common.profiling`` (``TRIGGER_KINDS``)
  because the record layer has to reject a name it does not know — an unknown one is written as
  ``unknown``, never dropped — and the mapping from a ``Trigger`` to a name stays in
  ``ppma.runtime``. Nothing new identifies a user: ``cause_count`` is a count, never the ledger
  ids it counts (``docs/specs/internal-profiling.md`` §3.1).
- 2026-10-28 — **A spend says which model spent it, and `cost_usd: null` means "not measured"
  (#1840)**: the two aggregate usage sites now record the answering model. A Core ask writes
  `answer.provenance.model` onto its `adapter_aggregate` atom and a mission run writes
  `DispatchResult.provenance.model` onto its `external_aggregate` atom, so a `model_usage` line
  from a configured engine names the model instead of always reading `null`; the record layer
  hashes it to 16 hex as it already did for the transport observer's label, and a run that reported
  no model records `null` rather than an empty string. `cost_usd` is unchanged and stays what the
  engine itself reported: it is present when `cost_known` says the engine priced the call (a
  claude-code slot's `total_cost_usd` already lands there) and `null` when the engine reports
  tokens and no price (an OpenAI-compatible slot under a configured agent, an opaque harness).
  PPMA prices nothing — the HyperAgent never prices an attempt and the Core decides money
  (ADR-0028 §5) — so `null` is now documented as "not measured", not "free"
  (`docs/specs/internal-profiling.md` §6.1 rules 9–10). Nothing new identifies a user: a model
  label is a digest, never a provider display name.
- 2026-10-28 — **Weekly live failures carry an allowlisted diagnostic code (#1284)**: When a
  real scenario's declared hard assertion fails, the entrypoint now emits only a bounded category
  (step, settle, driver, model-cap refusal or exceeded cap). The runner validates this enum before
  placing it in the redacted Weekly receipt; raw app/model text and secrets remain private. This
  is diagnostic only: a failing case still blocks soak, live and the rollback checkpoint.
- 2026-10-28 — **A failed Weekly mission ask now names the engine's own error (#1284)**: the
  cadence artifact's `pytest.log` used to report only counts when the real mission ask did not
  complete, so a refused gateway, an unset key or a spend cap read as `entrypoint_failed_or_skipped`
  with no cause. `tests/scenarios/missions_observation.py` gains
  `assert_one_completed_real_ask()`, which both Weekly mission cases now use: it states the
  attempt/answered/failed counts and the harness's own `outcome` and `log` (`InferenceError: …`,
  `BudgetExhaustedError: …`) in the assertion text; an ask that raises before producing a result
  records the exception instead, so a timeout still names its cause. Nothing about the verdict
  changes — a failed or refused ask is still a failing case, never a pass — and the helper is
  covered by eleven offline tests that need no model.
- 2026-10-28 — **The "I did not go ahead" notice holds at its edges (#1783)**: the Core's notice for a withheld effect is no longer dropped as a repeat of a feed answer, is not sent beside rule 15's hand-over ask when the hold is named only in `premises` or the work URI, and a capped `ui.ask` is noted once.
- 2026-10-28 — **What is now true (#161)**: the conformance kit now covers the last three wrappers that
  had no subclass. ``ClearedAgent`` runs the suite over an engine cleared for every label, so the
  trust check is proven to forward an answer unchanged and to refuse only what it may not see
  (R8); ``PooledAgent`` runs it through the service-class pool, whose queueing and deadline refusal
  are tested where the pool lives; ``RuntimeAgent`` runs it through the main slot, with the
  honesty check expecting the slot engine's mark rather than ``runtime`` itself, since the runtime
  routes and does not answer. Every adapter under ``adapters/agents`` now either subclasses the
  kit or states why it is judged directly instead (``CallPolicyAgent`` exists to retry, which R7
  forbids an adapter from doing).
- 2026-10-28 — - 2026-10-28 — **This branch's local-model ADR is ADR-0050, not ADR-0049 (#773)**: `main`
    published an ADR-0049 of its own (#1826, 5e457f04,
    `0049-delivery-is-an-owner-confirmed-target-port.md`), so merging `main` into this branch produced
    two ADRs numbered 0049 in one tree. As in the two earlier moves (0047 → 0048 → 0049,
    `2026-10-27-adr-0047-becomes-0048.md` and `2026-10-27-adr-0048-becomes-0049.md`), the main-side
    number stays and this branch's "Optional local models, task admission, API-only control and
    measured performance" moves: it is now `docs/adr/0050-optional-local-model-task-routing.md`, and
    every reference to it moved with it — the README row, `ARCHITECTURE.md` (a link and one citation),
    `docs/contract.md` (two), `docs/specs/hyperagent-runtime-settings.md` (four), two across
    `docs/plans/`, two `docs/status/` notes, and the ADR citation in seven modules and five test
    files. A bare `0049` in the tree now names `main`'s delivery ADR: that ADR itself, its README row,
    the #1826 passage in `docs/contract.md`, `docs/status/2026-10-28-outbound-delivery-1826.md`,
    `main`'s own citation in `ARCHITECTURE.md`, the docstrings of the five delivery modules and two
    delivery test files. Nothing in our ADR's text changed and no code behaves differently; only the
    number an older citation resolves to does. The README now carries both rows — 0049 from `main`,
    0050 from here — and no ADR number is used twice.
- 2026-10-28 — **This branch's local-model ADR is ADR-0051, not ADR-0050 (#773)**: `main`
  published an ADR of its own as 0050 — `0050-menu-surfaces-and-entry-id-retrieval.md` — so
  merging `main` into this branch put two ADRs numbered 0050 in one tree. As in the three earlier
  moves (0047 → 0048 → 0049 → 0050, `2026-10-27-adr-0047-becomes-0048.md`,
  `2026-10-27-adr-0048-becomes-0049.md` and `2026-10-28-adr-0049-becomes-0050.md`), the main-side
  number stays and this branch's "Optional local models, task admission, API-only control and
  measured performance" moves: it is now `docs/adr/0052-optional-local-model-task-routing.md`
  (0051 in turn became 0052 on 2026-10-29, when `main` published a 0051 of its own:
  `2026-10-29-the-local-model-adr-is-0052.md`), with
  its own heading renamed, and every reference to it moved with it — 38 of them: the README row,
  `ARCHITECTURE.md` (four), `docs/contract.md` (three), `docs/specs/hyperagent-runtime-settings.md`
  (ten, including one anchor link of the form `#amendment-1-…`), five across two `docs/plans/`,
  three dated `docs/status/` notes, and the citation in six modules and five test files. A bare
  `0050` in the tree now names `main`'s menu-surfaces ADR and nothing else. Nothing in our ADR's
  text changed and no code behaves differently; only the number an older citation resolves to does,
  which matters because the number it resolved to before is a different document that exists.
  The owner's copy of the handoff outside this repo still calls it ADR-0050 and is not ours to
  edit; the in-repo copy moved with everything else, and this entry is where a reader learns which
  document that number now means. The three `*-becomes-*.md` notes keep their own
  historical numbers for the same reason: they record what was true on their date, and the chain
  they form is how a reader follows the moves.
- 2026-10-28 — **An event on record whose ingest committed nothing is not read as an entry (#1767)**: A25 asks that a new event that has only reached the ledger and has not finished ingest neither fabricate a committed Entry nor write memory through retrieval, nor open a second event channel. The mechanism already holds and this pins it: `reading._query` sends a wake with empty `gate_ids` and `item_refs`, so the menu path cannot re-enter the ingest gate, and the reading's only authority for what exists is the committed `SpaceView`, whose `waking_requests` names `user.request` events that are on record with no entry holding them (#1695) — an id that `assemble` accepts as a premise only for a `to_user` command (`assemble.py:1160`, #1695) and never as content. The new test in `tests/core/commander/test_reading.py` puts such an id on the view (`waking_requests=(recorded,)`), wakes naming it, and asserts four things: the catalogue lists the committed surface only (`_lines(part) == ["named"]`), nothing is expanded for it (`_details(part) == []`) and `coverage.full_versions == {}`, no block's content names it, so nothing has to be accounted for as read; `lookup_entries` answers `missing == (recorded,)` with `not_allowed == ()`, because an event no entry holds is a reference the view cannot resolve at all rather than an entry it refuses; and `dict(view.entries)` is unchanged, so the reading wrote no entry into the view it was given. Mutating `reading.entry_view` to list `waking_requests` as unreadable — the natural wrong reading, "it exists, you may not read it" — fails the `missing` assertion (`assert () == ('evt_only_in_the_record',)`), so the distinction is mutation-proven rather than merely observed. Separately, an AST audit of the four Stage A test files — every row of §12.1's table (A01–A35) and §12.2's (ID01–ID15), read per line so that §18.3's shadow table cannot leak its own A06–A13 in — found 28 of the 50 rows named by a passing test in those files (A01–A25, A33, ID08, ID13) and 22 named nowhere: A26–A32, A34, A35, and every ID row but ID08 and ID13. Named is not the same as tested, which is the part the number does not say: the audit reads labels, and ID02's subject — `search_entries` returning ids with their match reasons — is exercised by `tests/core/retrieval/test_search.py`, and A32's by `test_prompts.py`, without either ID being cited, so a per-row behavioural mapping — not this sweep — is what can say which of the 22 are genuinely missing. That mapping now exists (`docs/status/2026-10-28-stage-a-row-mapping.md`): it reads each row's own text against the assertion behind it and finds five rows pinned, ten pinned in part, five not pinned at all, one vacuous by construction and one — A29 — blocked by a configuration ceiling rather than untested, because `interactive_deadline_seconds` is `le=120.0` and is applied to the interactive ask, so the wait the row requires cannot be configured at all; the table's twenty-third row is ID13, which the sweep counted as *named* but whose marker only proves that two identical readings render identically, so it is an eleventh partial. §12's rule applies to the five — report the gap rather than smuggle work in — and this is the report. The last PR off this list is A25. The counts were wrong twice before they were right: the first version of this entry took the universe as A01–A33 and reported 25 of 33 named, and the correction to that took it as A01–A35 plus ID01–ID10 and reported 27 of 45. Both universes were typed from memory rather than read from the tables; the audit now parses §12.1 and §12.2 out of the handoff, and the counts above are what it returns.
- 2026-10-28 — **Local routing is one switch and two states, and the local/API comparison is gone from the routing path (#1767, §8.3)**: the handoff's §8.3 asks that the participation dial — the 0–100 slider, its middle tiers and the shadow switch beside it — become one "本地优先" setting, that turning it off mean *no* local inference at all, that an old file migrate by its own value, and that §8.3.4's "cancel the local quality score and the local/API parallel run" hold in **both** states. The dial is deleted rather than mapped down: `dial.py` and its 15 tests are gone, `RoutingSettings.strictness` is gone, and `local_policy.local_allowed` is now `view.settings.enabled` — one field, so no second percentage can keep a local call alive after the owner turned it off (`src/ppma/hyper_agent/adapters/agents/local_policy.py:27`). `RoutingUpdate` accepts only `enabled`, the two deadlines and `max_target_switches`, so a save cannot ask for a tier or for a comparison (`src/ppma/hyper_agent/ports/settings.py:258`), and `ShadowUpdate`/`StrictPercentage` are deleted. Migration is one rule with two directions (§8.3.2): a saved new switch wins; without one, an old routing-off **or** old rightmost 100 reads as off, old leftmost 0 **and** every old middle tier read as on, and no saved position (fresh install) reads as off — `_dial_allowed_local(dial)` refuses 100, a boolean, a non-integer and an absent dial (`src/ppma/bootstrap/engine_runtime.py:766`), which is also why 100 and 99 are not both "API first" any more. The comparison needed more than a hidden switch: a saved `shadow.enabled` is forced false on **every** read (`_routing_settings`, `src/ppma/bootstrap/engine_runtime.py:751`), so a file written at today's `policy_version` is still read with the comparison off — `test_a_saved_comparison_is_read_as_off_even_at_todays_version` (`tests/hyper_agent/test_engine_routing_settings.py:467`) writes `shadow: {enabled: true, steady_sample_rate: 0.5}` at `local-first-switch-v4` and pins that the owner's switch survives while the comparison does not, and that the next save rewrites the block off. On the routing side the whole interface is gone rather than left dormant: `LocalRouterAgent` is no longer constructed with `shadow=`/`cohort_seed=`, `_promote`, `_note_routing_off`, `_next_is_local`, `_Promotion` and the skip constants are deleted (`src/ppma/hyper_agent/adapters/agents/local_router.py`), and `bootstrap` wires no comparison store in either state (`src/ppma/bootstrap/__init__.py`), so "no pair" is now a property of the wiring and not an assertion a test could weaken. That is what §8.3.4's "不能只移除 UI" asks for on the routing path: the producer (`_promote`) could not be reached any more — `target == "api" and self._next_is_local(...)` is never true when local is the first target — so leaving it in place would have kept a publish path alive with no state that reached it. `RoutingSettings.shadow` stays as the read-only tombstone the migration needs; the sampler itself (`shadow_pairs.py`, `shadow_profile.py`, `shadow_compare.py`, `shadow_sampling.py`, `ports/shadow_pair.py`), `RoutingCounts.shadow`, the runtime's `shadow_pairs` object and its coverage counters are untouched here and go in the next PR, which is what keeps this one reviewable. §8.3.3's timing is **not** in this PR either: `BACKUP_SLICE_SECONDS = 25.0` and `slices()`/`attempt_seconds()` still cap the API leg by what the local leg spent, so A29 stays blocked, as the row map says. The §12.5 rows now read: SW01 covered (`test_the_model_page_offers_the_engine_preference`, `tests/api/test_gui_preference.py:33` — one control, and a range input, a named end or a percentage sentence fails it); SW02 covered (`test_the_switch_picks_the_first_target` with `enabled=True, first="local"`, and neither leg is asked twice); SW03 covered (`test_the_switch_only_decides_who_is_asked_first`, `test_both_targets_failing_raises_the_last_failure_and_never_loops` — the API is asked only after the local failure, the caps are the existing ones and no judge is called); SW04 covered in three spellings — foreground, ingest and wake, each with `local.seen == []` (`test_off_sends_no_ask_to_the_local_model_whatever_the_task`, `test_local_router.py:254`) — plus `test_off_measures_nothing` for the counters; SW05 covered twice: a transient API failure with the local engine attached and ready raises the API's own error (`test_off_does_not_treat_an_api_outage_as_a_reason_to_use_the_local_model`, `:271`) and the same holds through the scope helper (`test_api_only_never_calls_local_on_an_api_failure`, `test_local_task_scope.py:50`); SW06 covered by `test_the_card_shows_whether_the_local_model_goes_first` and `test_a_reader_hears_what_the_switch_does_in_both_states` (the page reads the saved value, not a default) with `test_saving_the_switch_leaves_every_other_saved_block_alone` for the parts that must not move; SW07 covered by the migration table's own parametrisation (0 and 1..99 on, 100 and routing-off off, no saved value off) and by `test_the_switch_is_accepted_and_persisted`; SW08 covered by `test_a_switch_that_moves_before_a_leg_starts_sends_the_ask_to_the_api` (`test_local_task_scope.py:99`), which flips the switch between planning and the local leg and asserts both that local was never asked and that the state was read a second time; SW09 **partial**: off forbids every local send for the three task spellings, and `test_routing_off_asks_the_api_and_changes_nothing` pins that the caller's deadline is handed through, but no test drives a menu/search/lookup with the switch off and asserts the Core's own retrieval still ran — that retrieval is not in HyperAgent and no routing state reaches it, so the row is true by construction and untested by this PR; SW10 covered for the routing half (`fresh install` = no saved value ⇒ off, `test_the_switch_is_accepted_and_persisted` and the migration cases), and the install flow's "the switch is not an install" is the existing `test_a_finished_install_does_not_claim_to_be_in_use`; SW11 covered vacuously and by construction — there is no score to initialise, and `test_a_local_answer_is_not_compared_with_the_api` (`test_local_router.py`) pins that a local answer is delivered without the API being asked about it; SW12 covered by `test_install_then_routing_agree_on_one_answer` (`tests/bootstrap/test_local_flow_end_to_end.py`) — one reply, one counted call, `api.seen == []` because nothing failed — and by the same `test_switch_only_decides_who_is_asked_first` for the failing direction; SW13 covered on the consumer side that routes (the forced-off read above, and `test_local_flow_override`'s armed file now carries `shadow: {enabled: true}` and still reads off), with the producers — the modules that could still write a score — deleted in the next PR, so the row is *half* honoured by this PR and the status says so rather than claiming it whole; SW14 covered by `test_off_measures_nothing` and `test_the_counts_line_speaks_the_owners_language` (`tests/api/test_gui_preference.py`), which read the counters and the sentence without asserting any inference. The deletions are all of tests whose subject no longer exists, one reason each: `tests/hyper_agent/adapters/agents/test_dial.py` (15 tests, the dial's formula and the percentage it admitted) and `test_shadow_promotion.py` (13, `_promote` and the pair it published) go with their modules; `test_a_replay_answer_draws_no_shadow_and_says_why` and `test_a_promoted_turn_answers_from_the_local_tape_with_no_engine_reached` go because a replay target neither samples nor promotes now; `test_the_pair_keeps_the_words_the_numbers_do_not` goes because the router keeps no pair to keep words out of; and `test_api_only_never_calls_local_or_collects_shadow_on_an_api_failure` is renamed rather than deleted (its second half had no store left to assert). Measured on this tree against `5e9d6c8e` with the same interpreter, collection moves 11993 → 11929 (18 deselected in both; 120 collected ids gone, 56 new), and the gate is `11841 passed, 88 skipped`, `make check` green. Two things found while doing it are reported rather than folded in: the machine's **system** proxy (`proxy-dku.oit.duke.edu`, port 3128, which `urllib` reads on macOS through `getproxies`) intercepts loopback, so `make check` run without `NO_PROXY=127.0.0.1,localhost` fails 33 fake-HTTP-engine tests with HTTP 403 and `engine.calls == 0` — the tests are right, the environment is not, and this is worth an issue of its own; and `docs/specs/hyperagent-runtime-settings.md` still lists v2's three admitted tasks while ADR-0052 Amendment 2 admits five, which this PR does not touch.
- 2026-10-28 — **A decision may not act on an entry the ask only listed (#1767)**: with
  `PPMA_SURFACE_MENU=on`, the Commander's read set (`ReadCoverage`) now reaches the per-command
  validation, and an effect whose `about` or `premises` name an entry the ask carried only as a
  menu line is withheld as unmet with the entry named — a preview is not the entry, so it is
  neither acted on nor re-read, and the gap never becomes a second business ask (Stage A guards
  A10–A12). An effect that names no entry keeps every existing rule untouched; a `ui.*` command is
  not refused on these grounds, since asking the user changes nothing in an app. A whole or sliced
  surface declares no read set, and then nothing is withheld. Off by default: with the flag unset,
  `assemble` is called exactly as before.
- 2026-10-28 — **A decide ask can carry a menu of the surface instead of the surface (#1767)**:
  `PPMA_SURFACE_MENU=on` switches `command.decide` to menu-first reading (Stage A of #1767, from
  #1403 §6 items 3 and 4): the ask carries `SURFACE_MENU_EXTERNAL`, a bounded catalogue of one short
  line per entry with a preview, beside `SURFACE_DETAILS_EXTERNAL`, the full text of the entries the
  same rules expanded, and the catalogue says in its own header how much of the surface it shows.
  The slice's own rules still decide what the decision is wrong without (`decide_slice.must`), so a
  must entry is never dropped; the Core's read set records only the entries the details block
  rendered in full, and nothing validates a proposal against that record yet. Off by default: with
  the flag unset the ask is exactly today's single `SURFACE_EXTERNAL` block, slice included.
- 2026-10-28 — **What is now true (#1767)**: the menu's token saving is conditional, and now
  measured rather than assumed (A3, handoff §13). Over three fixed spaces with a fake agent, the
  surface representation costs, in `estimate_tokens` of the blocks alone:
  **40 long irrelevant entries + a wake naming one of them** — the existing slice 83, the menu plus
  its one detail 1 578 (the menu is ~19× *larger*); **eight named entries among 40 long fillers** —
  663 against 2 140 (~3.2× larger); **400 short entries, wake naming one** — 5 920 against 1 576
  (~3.8× smaller). The menu is bounded in all three (34 of 41, 37 of 48 and 67 of 400 lines listed,
  header marking each incomplete), so the two losses are not an unbounded catalogue getting in the
  way: it is that the existing slice already narrows to the wake's own entry, and a menu of even the
  lines it does show is then pure addition. The rule behind the three: the menu earns its place
  exactly when the number of *lines* is what the slice spends its budget on, and loses where the
  slice can narrow to one small entry first — the case §13.3.4 anticipated ("if the baseline is
  already small and the full menu is larger, narrow the menu window"). A3's acceptance, a
  long-and-irrelevant-majority space sending less than its own baseline, is therefore met for a
  line-heavy surface and **not met** for a narrow wake in a text-heavy one; the numbers are recorded
  rather than the claim being trimmed to the case that passes. The contract half of §13.3.7 is now
  pinned from the fake request itself: the request carries the menu in place of the surface,
  `details_ids` are exactly the ids the lookup expanded, every expanded id has a menu line, and a
  filler's 3 000-word body reaches no block. The probe is `menu-token-probe-2026-10-28.py`, run from
  the worktree root; nothing here calls a real model, and no real-engine usage, cache or money
  figure is claimed.
- 2026-10-28 — **What is now true (#1767)**: one reading's two blocks can no longer describe
  two versions of the same entry (A20). `_blocks` took the coverage's full-text versions as a
  mapping handed in beside the entries it rendered, while the menu's versions were read off its
  own entries: a caller could in principle say "menu at v7, details at v8" and the decision would
  rest on a surface that never existed together. Both maps are now read off the entries the block
  actually renders, so the invariant is the shape of the code rather than the caller's good
  behaviour, and `tests/core/commander/test_reading.py` pins it — an entry listed and expanded
  carries one version in both maps, and a corrected entry's version no longer satisfies the older
  reading's `covers()`, which is what makes a mixed read detectable at all. Still open, and worth
  saying rather than leaving in the code: `lookup_entries` reports an entry whose `expected_versions`
  no longer match as `stale`, and no production caller passes `expected_versions` — `_expand` is its
  only caller and asks for no version — so `DetailsBundle.stale` is always empty in `src/`. The
  detection exists and has no path to fire; a Stage B lookup tool the engine can call is the shape
  that would use it.
- 2026-10-28 — **Five Stage A cases are now pinned by tests (#1767)**: A03, A04, A05, A15 and A16 have a test each in `tests/core/commander/test_reading.py`, and each test was shown to fail under a mutation that breaks the thing it claims — truncating a claim to the preview length in `render_entry` fails A03, making `reading._must` expand every visible entry fails A04, dropping `render_surface`'s challenge marks fails A05, classifying an unknown reference as "exists but may not read" fails A15, and working the label set out from the details alone fails A16. A03 turns on `menu.PREVIEW_CHARS`: a constraint stated past the hundredth character cannot appear in a catalogue line, so the entry the wake names arriving *in full* is what gives the model any chance to see it. A04 keeps two entries a model would call by one name as two objects, each with its own app, and only the one the wake named read in full. A05's claim is bounded on purpose: it holds where both sides of a contradiction reach the details block, which the tested wake does carry (the prevailing entry arrives as a search candidate even when only the record is named) — whether some details budget can carry the defeated side alone is **not** established here, in either direction, and the entry says so rather than implying the mark is always there or always missing. A15 answers a path, an SQL string or another space's id as "no such entry" — never "forbidden", and never a read — because the lookup is a whitelist over one view. A16's refusal half was already pinned by the retry test; its label half is now: an entry that appears as a menu line alone still makes the request say what kind of thing it holds, so an engine without clearance is refused before the text is sent.
- 2026-10-28 — **A wake that names a departed entry reads nothing of it in the menu format (#1767)**: A19 asks that a layout whose history holds a departed sensitive entry or an answered ask either label the actual history it carries or rebase by the existing rules, and never send under-labelled. Both accepted outcomes were already pinned: a departed entry a layout still carries keeps its label in the next decide ask is `tests/core/commander/test_reduction.py`'s `test_a_departed_entry_the_layout_still_carries_counts_in_the_decide_labels` (#1387, with departure cases in `test_exit_check.py` and the ingestor's `test_trim.py`/`test_reduction.py`), and open work that settled rebasing so its answered line is never resent is `tests/core/surface/test_layout.py`'s `test_open_work_that_settled_rebases_so_its_answer_is_never_resent` (#1056 F7), with the answered-command labels beside it (#1387). So A19's own scenario is not what this PR adds, and it is not claimed as newly covered. What no test said is what the *menu* format does with the same scenario: it keeps no layout history, so neither a label nor a rebase applies, and the risk is the reverse one — reading the departed entry out of the store instead. The new test in `tests/core/commander/test_reading.py` retires an entry whose text names a card number, keeps it in the same space, and wakes naming its id. `lookup_entries` answers `not_allowed == ("gone",)` and `missing == ()`, because an id still in the store but off the external surface is "it exists and you may not read it" rather than a reference the view cannot resolve at all; the other id the same wake names still reads, so the refusal is scoped to the one id; and the menu part carries the live surface only — no expansion for the departed id, and no block of it containing the departed entry's text, so no label has to cover a line that was never sent. Mutating `reading.entry_view`'s `external` map to the whole store fails the first assertion (`assert () == ('gone',)`), so the `not_allowed` path is mutation-proven rather than merely observed.
- 2026-10-28 — **Switching the decide ask to a menu reading and back leaves the surface as it was (#1767)**: A18 has a test in `tests/core/commander/test_reading.py` that runs one task's wakes against one `SurfaceLayouts` and one against a fresh store. The plain wake creates exactly one layout, `(space, SURFACE_EXTERNAL, command.decide)`; the menu wake carries `SURFACE_MENU_EXTERNAL` beside `SURFACE_DETAILS_EXTERNAL`, carries no `SURFACE_EXTERNAL`, and leaves the store at one layout — a menu block is a label, never a layout key. Switching back renders byte-for-byte what the plain wake rendered, a store that never saw either renders that too, and two menu asks render the same menu and details text — so the prefix a prompt cache keys on is stable in both formats, which is A18's second clause. Keying a layout by the menu label — the plausible way to make the two formats share a base — fails the test (`assert 2 == 1`). Content pollution of an existing key turned out to be structurally unable to survive rather than merely untested: `StableSurface._uncovered` rebases whenever a current line differs from the one the layout showed, so rendering an empty set, or only the entry a menu expanded, and then the whole surface, converges on `render_surface`'s text. Both mutations were tried and both pass, which is why the equality assertions are recorded as guards and only the key-count assertion is claimed as mutation-proven. A18's *session* half is not reachable on this branch and is not claimed: no session id exists on the ask path (`Asks` and `AskRequest` carry none; per-task sessions live in an adapter, not in the Commander), so what can be pinned here is the text prefix, and that is what the test pins.
- 2026-10-28 — **The cancelled comparison is deleted, not left switched off (#1767, §8.3.4)**: the previous increment cut the local/API comparison out of the routing path — `LocalRouterAgent` stopped being constructed with a pair store, `_promote` and the skip counters went, and a saved `shadow.enabled` was forced false on every read — but left the machinery that could still draw, store, compare and profile a pair standing in the tree, inert and reported as a block of zeros on `/_local/routing/diagnostics`. §8.3.4 asks for the *comparison* to be cancelled and warns that removing the UI is not enough, and a store nothing offers to is the half-measure that warning is about: the next reader finds `shadow_pairs.py` and has to work out from the wiring, not from the code, whether it runs. This increment deletes it. Gone: `hyper_agent/adapters/agents/shadow_sampling.py`, `shadow_pairs.py`, `shadow_compare.py`, `shadow_profile.py` and `hyper_agent/ports/shadow_pair.py`; `ShadowCoverage` and `ShadowEvidence` and the `shadow` field of `RoutingCounts`, so the diagnostics answer no longer carries a block for a feature that cannot run — `test_routing_diagnostics_starts_empty_and_is_not_cached` now pins `"shadow" not in body` (`tests/hyper_agent/test_engine_routing_settings.py:993`), because an empty block reads as "a comparison that has not happened yet" and that is a claim about a feature this build does not have; and the runtime's `shadow_pairs` object with `_shadow_coverage`, `_shadow_evidence` and the two `stop()` calls that cancelled its in-flight work, which leaves `routing_counts()` reporting the switch's counters and nothing else (`src/ppma/bootstrap/engine_runtime.py:2151`). `EngineIdentity` is *not* deleted with the port that housed it: it is what says which engine a latency and a window check describe, so it moved to `src/ppma/hyper_agent/ports/types.py:75` beside the other frozen value types, keeping `UNSTATED_MODEL` and its `key` spelling, with a docstring that no longer explains itself in terms of pairs — `latency.py` and `local_router.py` both import it from there now, and `tests/hyper_agent/adapters/agents/test_latency.py` and `test_local_router.py` with them. `RoutingSettings.shadow` **stays**, and that is deliberate rather than leftover: the model is `extra="forbid"`, so deleting the field would make an old settings file fail validation instead of being read with the comparison off, which is the opposite of what §8.3.2's migration asks; the field's own docstring says so (`src/ppma/hyper_agent/ports/settings.py:249-252`), and the forced-false rewrite on load plus the pass-through on save are unchanged. Removing the samplers orphaned two smaller things, both deleted here with their tests: `adapters/agents/contract.py`, the ask-contract digest that existed to keep one profile row from inheriting another's score (`contract_key` had no caller left), and `_render.FRAMING_VERSION`, the constant that existed only to be folded into that digest; `tests/hyper_agent/adapters/agents/test_contract.py` goes with them (9 test functions, every one a property of the digest: same request, same digest, the owner's words excluded, a shape or a framing bump moving it). The deletions are all of tests whose subject is gone, one reason each: `test_shadow_pairs.py` (38 test functions, the store's draw, dedup, expiry, promotion and counters), `test_shadow_profile.py` (30, the evidence rows, their blockers and their agreement shares), `test_shadow_compare.py` (13, the mechanical verdicts of §18.2), `test_shadow_sampling.py` (10, the cohort digest and the two rates), `test_contract.py` (9, above), three in `test_router_replay.py` (a taped comparison leg settling from its cassette, an untaped one failing as a miss, and the pair helper they shared — the two replay-through-the-router tests stay and keep their A02/A03 point), and two in `test_engine_routing_settings.py` (the diagnostics saying why no pair exists, and the spend a comparison run reported). Three assertions are *replaced* rather than deleted, because what they were really pinning survives: "the runtime owns an empty store" becomes "the runtime owns no store" in `tests/bootstrap/test_local_flow_api_only.py` and `test_local_flow_install_failure.py` — a fact about the wiring instead of about a count — and the privacy test's field enumeration keeps `RoutingCounts` and drops the `ShadowCoverage` half (`tests/hyper_agent/adapters/agents/test_routing_privacy.py`). Docs follow the code: the spec's cancellation note now says the modules are gone rather than "deleted next", and states that the file, class and field names in the sampling paragraphs it keeps are the names the cancelled code had (`docs/specs/hyperagent-runtime-settings.md:587`); `ARCHITECTURE.md` no longer counts "shadow" among what a local reply's token estimate excludes, and no longer says a dial position of 100 is API-only, because there is no dial — with the switch off, routing is API-only, failures included (`ARCHITECTURE.md:1486`, `:1513`); and `local_router.py`'s `_order` docstring lost the paragraph that explained a middle tier it can no longer be asked for (`src/ppma/hyper_agent/adapters/agents/local_router.py:447`). Measured on this tree against `9f9274fd` with the same interpreter, collection moves 11929 → 11823 (18 deselected in both; 106 collected ids fewer, nothing new), the non-live suite is `11735 passed, 88 skipped`, and `make check` is green on the exact tree this merged. What this does **not** close: SW13's "the consumers stopped" is now fully honoured on the routing path — there is no producer left to run — but §8.3.3's timing is still untouched, so `BACKUP_SLICE_SECONDS = 25.0` and `slices()`/`attempt_seconds()` still cap the API leg by what the local leg spent and A29 stays blocked; the seven Stage A partials and the two unpinned rows are also unaffected by this increment. One thing this increment makes plainer rather than fixes: `docs/status/2026-10-24-a-profile-belongs-to-an-ask-contract.md` describes a digest that no longer exists — dated status entries are the record of the round that wrote them, so it stays as it was written, and this entry is where a reader learns the digest is gone.
- 2026-10-28 — **What is now true (#1767)**: a decision whose authorization changed or expired
  while the model was thinking is not published (A23). Four authorizations can move in that window,
  and each is now pinned by `tests/core/facade/test_wake_authorization.py`. Three of them were
  already re-read before the commit — a re-registered **manifest** (the command was validated
  against tools the app no longer offers), an owner's **clearance** (rule 13 must judge the command
  by the answer as it is now), and a **holder** that appeared on the entry a command works on (rule
  15's "work others hold") — but none had a test, so nothing said so and nothing would have noticed
  if a check were dropped. Each test fails on its own when its check is disabled, and no other test
  moves; a fourth test pins the counterweight, that the same decision on a still world does publish,
  so "the command was withheld" means the re-check did it. The fourth authorization, an **expiry**,
  needed no new rule but was not where it looked: an expired command is already withheld when it is
  issued — `commits.expired` against `horizon()`, the clock at the commit, which is why "already
  past" and "closed during the ask" both publish nothing — and the first attempt to add that rule
  in `_Assembly` was wrong twice over: it duplicated the commit check and its note took the unmet
  slot from the unknown-tool case in rule 9's own test (`tests/api/test_core_rules.py`). The rule
  lives at the commit; the tests now say so. What was genuinely counting from the wrong clock is
  the question's **cap**: `assemble.Settings` was built with the time the wake started, so a model
  that thought for twelve hours silently spent twelve hours of the owner's 24-hour window for a
  `ui.ask` — and the same stale reading covered the dispatch deadline and the "nothing would act on
  it" reading of an expired command. The Commander now builds them with `self._clock()`, the clock
  the decision is made on: the model's own 30-hour question keeps its deadline, where the
  wake-start clock cut it to 24.
- 2026-10-28 — **What is now true (#1767)**: a wake whose search would now find an entry it could
  not read no longer publishes a conclusion drawn from the smaller read set (A22). `relied_on` only
  holds entries the decision cited, and a review cannot cite an entry that did not exist when it
  was written, so a "nothing conflicts" answer reached before a contradicting entry arrived used to
  commit unchanged. `Wake._entry_appeared` closes that: before committing, the wake looks for an
  entry that appeared since it read the space and asks again if its own search would now find it —
  the same §5.1 rule 4 lexical test `search_entries` applies (`entry_tokens` against the wake's
  words), so a new entry joins the read set exactly when a search made now would have returned it.
  The scope is deliberately the search's and not the surface's: the set-wide version the handoff
  allows as a first cut was implemented first and measured, and it reruns against intake that has
  nothing to do with the wake — `tests/api/test_core_rules.py::test_rule_1…` lost the mission
  dispatch it used to commit, because that wake's reruns never found a still surface, and a wake
  that runs out of `RERUNS` consumes its records and publishes nothing. A new entry can only enter
  the read set by lexical closeness anyway: the other three §5.1 steps match on an ID, a handle or a
  link that an entry appearing just now cannot have. `tests/core/facade/test_wake_reruns.py` pins
  both directions — the contradicting entry reruns the ask and the stale "no conflict" is not the
  committed rationale, and a new entry sharing no word with the wake costs no second ask. Worth
  knowing rather than leaving implicit: `woke_by.text` is empty for timer and outcome wakes, so for
  those the check never fires — correctly, because such a wake's search names only IDs and a new
  entry cannot match one, not because nothing looked.
- 2026-10-28 — **What is now true (#1767)**: a wake that could not read a still surface now says so
  instead of raising. Spec §15 lets a wake rerun when an entry it relied on changed while the model
  was thinking, bounded by `RERUNS`; past that bound `Wake.run` fell out of its loop into
  `AssertionError("unreachable")`, and the lane recorded that as `AssertionError: unreachable` with
  nothing an owner could read — a reachable path described as impossible. It now commits
  `Wake._kept_changing`: the wake records are consumed so the same ones cannot drive more asks, no
  command is issued, one `surface` basis ref names the situation, and no `ppma.trigger_failed` is
  written because nothing failed — the surface was never still. A change still pending wakes the
  Commander again on its own trigger. `tests/core/facade/test_wake_reruns.py` pins both halves
  through the real Core with an agent that writes to the space after answering: one change costs
  one rerun and the decision is the second answer's, and a change on every ask costs `RERUNS` asks
  and one recorded outcome (A21, A24).
- 2026-10-28 — **ID09 is now pinned: an edit lands on the entry's own id, and the version a reader recorded goes stale (#1767)**: the row asks that editing an entry's text change the menu preview while the id stays and the version and digest move, with no new id minted for the new preview. Its nearest neighbour is #697's own test, `test_a_changed_report_of_an_apps_own_item_updates_its_entry` (`tests/core/ingestor/test_handles.py:191`), which re-reports an edited item and pins that it updates `e1` instead of duplicating it — so the row's last clause was pinned and the table said otherwise, which is the second correction to this row and is made here. What no test could see is what a reader of the *old* text still holds: a read set records the version it read and the digest of the text it rendered, and both have to move when the text does, or a decision that read "tennis 22:15" goes on being told its version is current and its digest matches. The new test (`:221`) drives the same app projection route and asserts its own premise first — the report arrives after the entry's last change, because `_entry` and `_actor` both stand at `NOW` and a version only moves when the edit's instant is later, so with the shared builders it would assert nothing and pass. Then the id is unchanged with no second entry minted (`applied.created == ()`, `:266`), the preview is the new text, the version has moved (`:272`) and the digest no longer matches (`:273`). Three mutants, one assertion each: dropping the `times` stamp in `primitives._changed` (`src/ppma/core/surface/primitives.py:244`) — the pattern `changeability` has, and the reason the premise is asserted — turns it red at the version comparison; making the #697 redirect stop firing mints `e0001` and turns it red at `created == ()`; a digest that ignores the text turns it red at the digest comparison. No `src/` change. The same reading turned up a defect one module over, reported rather than folded into this row's work: `changeability._annotated` (`src/ppma/core/ingestor/changeability.py:65`) rewrites a claim's text to add or remove #1092's read-only sentence and never touches `times` at all, so there the digest moves while the version does not — measured on this tree, both entries at version 1792754580000000 with digests `6286c64dd30e93a3bb37fc2fc2ec8528` and `816cea990d782ee2935ca00e90246621`. That breaks primitives rule 7 ("every change stamps `times.last_changed`") and `entry_version`'s own docstring, from a path that bypasses the primitives. The table now reads twelve rows pinned and seven pinned in part.
- 2026-10-28 — **ID06 is now pinned: a near-miss id is missing, not the record it almost spells (#1767)**: the row asks that a lookup of a missing id beside a very similar record report it missing, read no substitute, and never follow `replaced_by` silently. Its existing test asserted `bundle.missing == ("gone",)` beside two unrelated records, which cannot tell a correct lookup from one that repairs the id: `repair_id` (`src/ppma/core/ingestor/entry_ids.py:49`) is the Core's own repairer - a trailing `:1`, a different case, one substituted character - and against `{"a", "b"}` it returns `None` for `gone` whatever the lookup does, so the fixture passed by accident. The new test puts one readable record in the view and names three ids `repair_id` really does repair, asserting that premise first, then pins that nothing comes back, all three are `missing` in the order named, none is `not_allowed`, and no digest exists. Two mutants, killed at two distinct assertions: making the lookup repair the id - the exact "search again for something similar" its module docstring promises it never does - turns it red at `entry_ids == ()`, returning `plan-v2` three times, and folding every absent id into `not_allowed` turns it red at the `missing` comparison. The row's third clause is reported unreachable rather than pinned, and this is a correction of the row's own framing: `EntryView.unreadable` is a mapping from id to reason string (`src/ppma/core/retrieval/types.py:152`), so a lookup that may not read the retired record has no successor object to substitute; the only chain-following in the Core is `prevailing._Index.lineage` (`src/ppma/core/ingestor/prevailing.py:45`), which serves rule 19's give_way and is not a read path. No `src/` change. Three pointers into the test file are repointed because the added `repair_id` import shifts every later line by one (`:32` to `:33`, `:56` to `:57`, `:84` to `:85`), and the same shift happens to make the row's fixture span `:14`-`18` names the fixture exactly rather than starting one line late. The table now reads eleven rows pinned, eight in part, two not pinned at all (A34, ID12), one vacuous by construction and one blocked.
- 2026-10-28 — **A35's render half is now pinned: the line the model reads carries the newest report, not the stored one (#1767)**: the row asks that an unchanged Entry version not be enough once the newest app report turns `changeable` false, and that the render carry the same dependency the commit basis does. The commit basis was already pinned; the render was the open half. A probe settled that no fix was needed — `call.view` applies `apply_newest` to the entries before it splits them (`src/ppma/core/commander/call.py:163`), so the model-facing render already carries the newest report, and what was missing was any test that read a rendered block back (`render_handle` copies the flag at `src/ppma/core/surface/render.py:155–156`, asserted by nothing). The new test drives the same two-report fixture to the surface and asserts its own premise first, that the *stored* entry still says writable — `[held["changeable"] for held in stored["handles"]] == [True]` and no `changeable` key in the claim's data — so intake really has not caught up and a surface reading the store would be caught. Then the rendered line in all three carriers at once: the handle's flag, the claim's `data.changeable` and the claim's own sentence, because a bug that moves one carrier and not the others would hand the model a self-contradicting line. Three mutants, one per carrier, each turn it red and not all at the same assertion — dropping `apply_newest` from `call.view` and stamping the claim but not the handle both leave the handle at `true` (the handles assertion, from the two directions that can cause it), while stamping the handle but not the claim drops `changeable` out of `data` and fails at the data assertion. No `src/` change. The row's two citations are repointed, not left alone: the four added import lines shift the commit-basis test from `:188` to `:192` and its mirror from `:170` to `:174`, and `:188` would otherwise still land on code — a body line of the neighbouring test — which is exactly the failure the verifier cannot see. The table now reads ten rows pinned, nine in part, two not pinned at all (A34, ID12), one vacuous by construction and one blocked, and the closing prose no longer lists A35 among the rows whose publication went untested.
- 2026-10-28 — **ID10 is now pinned: a handover leaves two records, and the old id is never read as the new one (#1767)**: the row asks that a retired entry replaced by another keep both ids distinct, name the lifecycle explicitly and never redirect the old id; its nearest neighbour, `test_a_wake_naming_a_departed_entry_reads_nothing_of_it` (`test_reading.py:746`), asserts `not_allowed == ("gone",)` with no menu line and no expansion, but its retired fixture carries no `replaced_by`, so a redirect had nothing to resolve to. The new test builds a real handover — `plan-v1` retired and off the surface, naming `plan-v2` as its successor, with `plan-v2` live on it — and asserts the premise first (the old record is inactive, it names the successor, and the successor really is the only external entry), so a redirect would have somewhere to go. Then four things: the old id reads as `not_allowed`, not `missing`; the reason is the lifecycle's own word, `unreadable["plan-v1"] == "retired"`, not an invented substitute; the successor comes back under its own id with its own digest and the old id has none; and the menu lists only `plan-v2`, while the retired id expands nothing and no text of it is sent in its place. Two mutants show it is load-bearing: resolving `replaced_by` in `reading.entry_view` — the "helpfully follow the successor" bug, which would hand a decision the successor's text while the read set went on claiming the old id was what it read — turns it red at `not_allowed == ("plan-v1",)`, and flattening the unreadable reason to the generic "not on the external surface" turns it red at the `== "retired"` line. No `src/` change: `entry_view` already marks every off-surface id unreadable, and `lookup_entries` is a whitelist — `view.find(entry_id)` and nothing else (`src/ppma/core/retrieval/lookup.py:47`) — so no redirect branch exists to test, and the row's negative had simply gone unasserted. The ID09 row's evidence is corrected in the same pass: it claimed `preview()` had no test of its own, which is false, so the preview limb is pinned after all and the row's real remaining gap is id stability under an edit. The table now reads nine rows pinned, ten pinned in part, two not pinned at all (A34, ID12), one vacuous by construction and one blocked, and the ID01 and ID11 rows, written in earlier rounds, are closed with the closing table pipe they were missing (both rendered short).
- 2026-10-28 — **ID04 is now pinned: a name two facts share is two candidates, and a match score is not a confidence (#1767)**: the row asks that candidates sharing a person's name stay distinct ids and that a similarity score not stand in for identity or for a fact's confidence, and its nearest neighbours miss it from both sides — `test_one_entry_matched_twice_is_one_hit_with_every_reason` (`test_search.py:170`) is one entry with two reasons, and no other search test has two entries that a query matches equally. The new test gives two inferred entries the same person and different claims ("Chen Wei's appointment is on Friday", "Chen Wei is allergic to shellfish"), asserts as its own premise that the query's words are in both and that the confidences really differ, and then pins four things: two ids each at its own version, one `LEXICAL` hit each, scores that are equal — so the words cannot tell the two apart and the documented tie-break (creation time, then id) decides the order, which is why the earlier fact comes first although `allergy` sorts before `clinic` — and both committed confidences intact, with `EntryHit` carrying no `confidence` attribute at all. The confidences are why the fixture is inferred: `create_entry` forces a USER or APP entry to 1 whatever was asked (rule 3), so an APP fixture would have flattened the one difference the row is about and the test would have proved nothing while passing on two 1.0s. Two mutants show it is load-bearing: collapsing candidates that share a score into one id turns it red at `sorted(_ids(hits)) == ["allergy", "clinic"]`, and putting the score on the hit as a `confidence` field turns it red at the last line. Nothing in `src/` changed, because both mechanisms were already there and unasserted: the search keys its findings by entry id, `found: dict[str, set[MatchReason]]` (`src/ppma/core/retrieval/search.py:71`), so identity is the id and never the text, and `EntryHit` has four fields, none of them a confidence (`src/ppma/core/retrieval/types.py:172`). The row below is updated; the table now reads eight rows pinned, ten pinned in part among the 22 (eleven counting ID13), two not pinned at all (A34, ID12), one vacuous by construction and one blocked.
- 2026-10-28 — **ID11 is now pinned: the window the menu shows is not the range a search may read (#1767)**: the row asks that a target in the unshown part of a bounded menu still be hit from the whole authorised range, and that the window not be mistaken for the searchable state. The test builds one view of 81 entries - 80 fillers long enough that the details budget also runs out, so the target cannot arrive by being expanded - and reads it twice. With no query words the header says the menu is incomplete, the target is in neither block and is not read in full, which is the fixture proving its own premise. With `water butt` the target becomes a hit, is listed even though the window still truncates, and is read in full; `visible_total` is equal in both readings, so what moved is the listing and not the space. One mutant shows it is load-bearing: restricting the search to the window's own first 34 entries - a `dataclasses.replace` on the `EntryView`, which is what mistaking the window for the searchable state looks like in code - turns the test red at `a hit is listed even when the window truncates`. No `src/` change was needed: `reading` searches the whole view it just built (`reading.py:160–165`) and windows only the rendering afterwards (`:169`), so the two ranges already differed and nothing said so. The row below is updated; the table now reads seven rows pinned, ten pinned in part among the 22 (eleven counting ID13), three not pinned at all (A34, ID04, ID12), one vacuous by construction and one blocked.
- 2026-10-28 — **ID01 is now pinned, by a test rather than a fix (#1767)**: the row below listed ID01 as not pinned at all, and its nearest neighbour, `test_two_entries_one_name_stay_two_objects_with_their_own_app` (`test_reading.py:637`), keeps its two entries apart through their apps, so a collapse keyed on anything that includes the app would survive it. The new test gives two entries the same category, the same app and the same claim — hence the same menu preview — and asserts three separate things: the menu carries two lines with identical previews, a wake naming both ids reads both back in full, and `read_in_full` covers both. Three mutants show the first two are load-bearing: dropping a repeat `claim.text` in `lookup_entries` and deduplicating by text in `reading._candidates` each turn the test red at the details assertion, and deduplicating by preview in `surface.menu.render_menu` turns it red at the menu-listing assertion. The `read_in_full` pair is not separately mutation-tested. Nothing about `src/` changed, because the behaviour already held: `lookup_entries` deduplicates by id (`lookup.py:41` — `wanted = tuple(dict.fromkeys(entry_ids))`) and no menu path collapses by content at all, so the identity rule was in place and unasserted. That is the same finding as the rest of this table, from the other side: the mechanism exists and the publication does not. The row below is updated; with ID01 moved, the table now reads six rows pinned, eleven pinned in part, four not pinned at all (A34, ID04, ID11, ID12), one vacuous by construction and one blocked.
- 2026-10-28 — **Of the 22 Stage A rows no test names, five are asserted, ten are asserted only in part, and five are not tested at all (#1767)**: §12's matrix is checked by a sweep that asks which rows appear as markers inside a `test_*` of the four Stage A files, and by that measure 28 of its 50 rows are named and 22 are not. A marker is not behaviour, so the 22 were mapped by reading each row's own text and then hunting for an assertion that would fail if the behaviour regressed — not a test whose name sounds right. The result is worse than the marker sweep suggested and better than "22 missing": five rows are pinned (A26, A27, A28, ID02, ID03), ten are pinned in part, five are not pinned at all (A34, ID01, ID04, ID11, ID12), one is vacuous by construction (ID05), and one is blocked by a configuration ceiling rather than untested (A29). The table carries a twenty-third row, ID13: it is the one row the sweep counted as *named* that does not survive reading, since its marker sits beside an assertion that only proves determinism, and it is an eleventh partial. Two findings are not gaps but contradictions between the rows and the code, and are reported as such rather than dressed as test gaps: **ID12** asks that only the two needed entries be expanded, while `reading._candidates` hands every remaining hit to `_expand`, which packs them until `DETAILS_TOKENS` — `OPTIONAL_PREFETCH_TOP_K = 3` is a prefetch floor, not a cap, so a twenty-candidate wake would expand well past the two it needs; and **A29** asks that an artificial total cap not cancel an API wait, while `interactive_deadline_seconds` is `le=120.0` and is applied to the interactive ask, so the behaviour the row requires cannot be configured at all. §12.4 covers exactly this case — "if the fix is not merged, list it as a prerequisite and report it blocked; do not write an unmet integration case as passing" — so A29 is reported blocked, not covered. The count correction matters on its own: the audit's first version took the universe as `A01`–`A33` and its second as `A01`–`A35` plus `ID01`–`ID10`, publishing 25-of-33 and then 27-of-45, both wrong because §12.2 runs to **ID15**; the sweep now parses §12.1 and §12.2 out of the handoff, and the 50/28/22 above is what it returns. Nothing was relabelled and no test was added: five missing rows need five decisions about where a test belongs, and one of them needs a behaviour change first, so labelling them would have moved the number without moving the answer.

  | Row | What the row asks (its own words, shortened) | Verdict | The assertion that pins it, or what is missing |
  |---|---|---|---|
  | A01 | a small surface is still a menu plus only the details the wake names, never every body, and it costs no extra compression or menu-choosing model call | covered | `test_a_small_surface_is_a_menu_beside_the_entries_it_expands` (`tests/core/commander/test_reading.py:149`) — two entries, one named: both keep a menu line (`:156`), the details are exactly `["named"]` (`:157`), and the coverage record says two were listed and one read in full (`:158`, `:159`). The call half is shared rather than per-test: every reading ask in that file is built by `_request`, which asserts `len(agent.requests) == 1` — "a menu reading adds no second business ask" (`:386`) — and the module spends nothing of its own (`src/ppma/core/commander/reading.py:10`-`:11`). That no body rides along in a block the details ids do not name is ID07's sweep (`tests/core/commander/test_reading.py:914`-`:917`) |
  | A02 | many long irrelevant entries and one wake: the relevant entry's full text is there, no unrelated body enters the request, and it is not just the same text under another block name | covered | `test_a_must_entry_survives_long_entries_that_would_fill_the_details` (`tests/core/commander/test_reading.py:269`) — one named entry beside forty long fillers: the details are exactly `["named"]` (`:275`), so no filler arrives as a detail, and the block stays inside `DETAILS_TOKENS` (`:276`), so the named entry is carried and the budget is still respected. The "不是仅换了 block 名" clause needs a second witness, because ids cannot see a body moved into some other block: ID07's sweep of every block, the instructions, the question and `repr(request)` is that witness (`:914`-`:917`). The row says "精确 handle"; a wake names ids, so handle→id resolution is ID03's (`tests/core/retrieval/test_search.py:67`) and "exact" here is an exact id |
  | A03 | a negation after the 100th character, on an event with a matchable activity/participant link: the full field is used, the event's text is prefetched, and the model can see the negation instead of inferring from a preview | covered | `test_a_negation_past_the_preview_reaches_the_model_with_the_full_entry` (`tests/core/commander/test_reading.py:618`) — the constraint sits after a preamble longer than `PREVIEW_CHARS`, asserted as the premise (`:626`), absent from the menu preview (`:633`) and present in the details block (`:634`). The "关联" half is the must-set rule, not a fixture detail: the reading's must set is `decide_slice.named` (`src/ppma/core/commander/reading.py:187`), the wake's refs plus one hop along their links (`src/ppma/core/commander/decide_slice.py:87`), followed for any link kind (`:101`), pinned with its bound by `test_the_wake_names_what_decide_cannot_settle_blind` (`tests/core/commander/test_decide_slice.py:272`) — the named entry and its one-hop target in, a second hop out (`:283`). The prefetch record is asserted on the same `_read` path in A01's test (`tests/core/commander/test_reading.py:158`-`:159`) |
  | A04 | two Alexes whose real app and item ids differ: the right object is chosen, and memory is not merged nor permission moved by the shared name | covered | the identity half is `test_two_entries_one_name_stay_two_objects_with_their_own_app` (`tests/core/commander/test_reading.py:637`): two entries with the same claim text under different apps keep both menu lines with each one's own app (`:649`, `:650`), only the named one is in full (`:653`), and the namesake is not counted as read (`:654`). The permission half — "不凭同名移用权限" — is four cases from `tests/core/commander/test_unchangeable.py:312` on, each seeded with both namesakes and a wake naming both, so clearance is the only variable: a move about the read-only one is withheld with a reason that names it and never the writable one (`:325`, `:329`, `:330`); the same wake keeps the move about the writable one, the mirror error a name-based rule would make (`:334`, `:346`, `:347`); the item id decides over the entry a command names, so a move about the writable namesake carrying the read-only item's id is withheld and the reason names the read-only entry (`:350`, `:363`, `:367`); and `about` is a channel of its own, so a change naming the read-only entry with no item id in its arguments is still withheld (`:370`, `:385`, `:389`, `:390`). Four mutants were run and all four died: resolving the named entry by its claim text, which only the last case catches (`:370`); blinding the item ids in the arguments (`:350`, plus two older cases); ignoring `changeable` entirely (`:312`, `:350`); and borrowing read-onlyness from the same-named neighbour (`:334`, `:350`) |
  | A05 | a related entry contradicts it, or the user corrected it: the body and the content that changes its meaning are visible together, and the denied claim is not revived | covered | `test_a_defeated_claim_is_carried_beside_the_entry_that_prevails_over_it` (`tests/core/commander/test_reading.py:683`) reads both sides of a `CONTRADICTS` pair (`:705`), marks the loser with the winner's id (`:708`), words the note as a defeat (`:709`) and leaves the winner unmarked (`:710`), with the framing telling the model to act on the marked-over one (`src/ppma/core/commander/prompts.py:152`-`:153`). The correction variant is the same mark minted at ingest (`src/ppma/core/ingestor/corrections.py:211`) and pinned at the surface: `test_the_users_correction_prevails_over_the_apps_record_and_marks_it` (`tests/core/surface/test_challenges.py:104`) — `by == "mine"` (`:110`), user origin (`:111`), the record still `active` so a command can still reach its app's ids (`:113`) — and rendered (`:198`, `:204`) with the winner unmarked (`:207`) |
  | A06 | one required entry alone exceeds the soft budget: the full text arrives, `claim`/`data`/`holder` are not truncated, optional entries give way, and over-capacity is handled explicitly by the technical routing | covered | four clauses, each pinned on its own side. Not dropped is `test_a_must_entry_is_expanded_even_past_the_details_budget` (`tests/core/commander/test_reading.py:258`) — details exactly `["named"]` (`:264`), the block past `DETAILS_TOKENS` (`:265`), `read_in_full` (`:266`). That assertion measures a truncation by size, so a cut that leaves the block still over the budget passes it; `test_a_must_entry_past_the_budget_arrives_with_its_data_and_holder_whole` (`:920`) is the content test — one entry carrying a claim, a `data` dict and a hold, over the budget at `:949`, then read back field by field: the claim equal to itself rather than a prefix (`:954`), the `data` dict equal to what was committed, its long `agenda` included (`:955`), and the holder's own facts (`:958`, `:963`) with rule 15's note still attached (`:966`). "Optional entries give way" is `test_the_optional_entries_give_way_when_the_must_entry_alone_outgrows_the_budget` (`:970`), which reads one wake twice over one space: with a small named entry the three optionals the wake's own words also found are expanded (`:979`), and with the named entry alone over the budget only it is funded (`:986`) while the others stay listed in the menu and unread. The fourth clause belongs to the router, not the reading: an ask past the local window is never handed over to be cut (`tests/hyper_agent/adapters/agents/test_local_router.py:1137`, `:1143`), it switches with the reason `too-large` (`:1149`) and reaches the API whole (`:1153`). Both ends are pinned; no fixture drives an over-budget reading into the router, so the join is a reading of the chain rather than a case. Six mutants died: a claim cut to its first 36,000 characters, which still overflows the budget and so is passed by the size-only assertion above and caught only by the content test; `data` emptied; `data` values cut to 50 characters; the holder withheld; the budget not consulted at all; and a must entry dropped when it alone overflows |
  | A07 | several must entries and a large profile: the final render still carries every must, and none is lost in the final split or share of the budget | covered | `test_the_final_split_keeps_every_must_beside_a_long_profile_tier` (`tests/core/commander/test_decide_slice.py:377`) — three musts from three different rules (named by the wake, its one-hop link target, one holding open work) beside twenty profile entries and twenty fillers, on a surface of ~110k tokens that is sliced (`:397`). The part is exactly the three musts (`:400`) and carries no profile entry (`:401`), and it renders 7,723 tokens against `DECIDE_SLICE_TOKENS`'s 6,000 (`:404`), so the musts are over the budget on their own rather than merely fitting. The same tier over the same space without the musts does carry a profile entry (`:409`), which is what makes the absence above the musts' claim and not an empty candidate list. The mechanism is the slice's, not the reading's order: musts are packed before the profile's share and uncapped (`src/ppma/core/ingestor/closeness.py:354`-`:358`), the tier gets `available // _KEPT_SHARE` at most (`:90`, `:359`-`:365`), and the final trim refuses to remove a required id (`:310`, `:382`). Three mutants: dropping the required set loses two of the three musts, holding the musts to the budget loses the third, and packing the share first survives because the intruding profile is then trimmed — the last two guards overlap, so the row's outcome is pinned and each guard is pinned by one of the other two |
  | A08 | a menu of 1,200 entries is larger than the old 32K slice: the menu is bounded and marked incomplete, and the whole catalogue is never sent unconditionally | covered | `test_the_header_says_when_the_menu_is_incomplete_with_the_true_total` (`tests/core/commander/test_reading.py:198`) asserts the block is inside `MENU_TOKENS` (`:211`), `menu_incomplete is True` (`:209`), `0 < menu_shown < visible_total` so the whole catalogue is not sent (`:208`), and `visible_total == 80` from the surface and not from the store (`:207`); `test_the_header_and_the_details_block_agree` (`:246`) adds `details_shown == len(_details(part))` (`:254`). The fixture is 80 entries, not 1,200, and its menu is ~10K characters — well under 32K — so the row's scale is a premise and the bound is what is pinned: `_window` bisects the longest prefix that fits `MENU_TOKENS` (`src/ppma/core/commander/reading.py:307`), so row count moves `menu_shown` and not the relation |
  | A09 | the preview is not truncated but `data` is omitted: the id is still only menu coverage and cannot count as having read the entry in full | covered | `test_an_entry_only_listed_in_the_menu_is_not_read_in_full` (`tests/core/commander/test_reading.py:279`) lists the entry (`:285`), asserts `read_in_full("other") is False` (`:286`) and that the named entry does have a full version (`:287`), so a menu line is never coverage however whole its preview. The preview cut is `PREVIEW_CHARS` and has its own test (`tests/core/surface/test_menu.py:52`); this fixture's claim is short, which is the row's premise rather than its claim |
  | A10 | an effect's `premises` name an existing entry the ask only has in the menu: the effect is explicitly withheld, not executed, not pretended done, and no supplementary read ask is opened | covered | `test_an_effect_on_a_merely_listed_entry_is_withheld` (`tests/core/commander/test_menu_coverage.py:124`) — `about` naming only the listed entry leaves `not result.commands` (`:131`), with the reason naming the id (`:133`) and saying "a preview is not the entry" (`:134`); the same rule is pinned for a premise (`:137`, `:144`, `:145`), for a dispatch (`:161`, `:177`) and for a plan's `about`, checked before the plan is installed (`:181`, `:210`). Only the unread ids are named — `test_only_the_unread_entry_is_named` (`:148`) — so a read entry beside a listed one is not accused (`:157`-`:158`), and an id present in `menu_versions` alone stays unread at any number (`:263`, `:276`). "不偷开补读业务 ask" is the same assertion — a re-read would have to be a command and there is none — while an ask the model chooses about a listed entry is allowed on purpose (`:280`, `:297`-`:298`), because an ask acts on no app |
  | A11 | the effect fills in no `about`/`premises`: it does not thereby bypass the existing wake, flow, conservative full-surface-source or holder protections | covered | the coverage question is the *last* step of rule 12's note, asked only after the unplaced rules have spoken (`src/ppma/core/commander/assemble.py:968`-`:972`), and the helper returns `None` rather than a rule of its own when it has nothing to add (`:983`-`:992`); the premise path is the same, after the missing-entry check and the tell/ask carve-out (`:1173`). So the newer check can only add a reason for the one command that named an unread id, and the two inert cases are pinned: a command naming no entry gains no reason and still goes out (`tests/core/commander/test_menu_coverage.py:235`, `:242`-`:243`), and a reading that declares no read set withholds nothing (`:225`, `:232`) |
  | A12 | one effect is illegal and its neighbour is legal: per-item validation is kept, the bad id does not swallow the legal neighbour, and what is submitted carries no unverified action | covered | `test_one_unread_effect_does_not_swallow_its_legal_neighbour` (`tests/core/commander/test_menu_coverage.py:246`) — one answer, two commands: the listed one is withheld and the read one is kept whole (`:258`-`:260`), so the judgement stays per item, a bad neighbour does not take the good one with it, and the proposal it leaves carries nothing unverified |
  | A13 | the full renderer compared with what the Entry persisted: only the original surface-visible fields are used, and replicas, `shaped_by` and the raw evidence do not leak | covered | `test_render_entry_shows_the_entry_and_counts_the_evidence` (`tests/core/surface/test_render.py:64`) asserts the rendered entry equals the literal surface-visible field set (`:67`-`:81`), so `shaped_by`, a replica list or an `evidence` array cannot leak without failing the equality; `shaped_by` has no other route either, since the renderer reads it only to recognise a holder report (`src/ppma/core/surface/render.py:69`-`:70`). The details block repeats it for a carried entry: `test_the_details_carry_the_claim_and_never_the_evidence` (`tests/core/commander/test_reading.py:290`) finds the claim (`:298`), no replica id (`:299`), no `summary` (`:300`), no `"evidence":` key (`:301`) and the count (`:302`) |
  | A14 | an external menu references an internal entry's id: the Commander does not obtain the internal detail, and the illegal id does not become a read permission | covered | `test_an_entry_the_view_may_not_read_is_not_allowed_not_missing` (`tests/core/commander/test_reading.py:305`) — a wake naming an internal id gets no detail for it (`:311`) and no menu line either (`:312`), and the lookup returns `not_allowed` (`:314`) while `missing` stays empty (`:315`), so the id reads as "exists and you may not read it" and never turns into a read permit |
  | A15 | another space's id, a file path or an SQL string is treated as an unsupported reference: no read across the boundary, and the answer carries no private content | covered | `test_a_path_or_a_query_is_not_a_reference_the_view_can_resolve` (`tests/core/commander/test_reading.py:713`) names four such strings in one lookup — a traversal path, an SQL statement, `otherspace:named`, a `health:e1` handle — and asserts that nothing was read (`:722`), that all four are `missing` (`:723`) and that none is `not_allowed` (`:724`), so the answer is "no such entry" and never an oracle that would confirm an id in a space this view cannot see; the reading then expands nothing (`:728`) while the menu still shows this space's own entry (`:729`). The third clause is a consequence rather than its own assertion, and the round's note says so: nothing was read, so the only text the error can carry is the reference the model itself wrote. The whitelist is the mechanism: `lookup_entries` asks `view.find` and nothing else (`src/ppma/core/retrieval/lookup.py:47`), so a path or a query cannot become a read |
  | A16 | a sensitive menu whose body was never selected: the menu still carries the right sensitivity labels, and an engine without clearance is refused before the text is sent | covered | both halves are in one file. The labels: `test_a_sensitive_entry_the_menu_only_lists_still_labels_the_request` (`tests/core/commander/test_reading.py:732`) asserts `full_versions == {}` (`:741`), so the entry is a menu line and nothing more, then the line (`:742`) and the request's labels as the whole `{"health", "financial", "personal"}` (`:743`) — the set worked out over both blocks rather than over the details, which is why a line alone can raise it. The refusal: `test_a_menu_reading_is_retried_without_what_the_engine_may_not_read` (`:515`) runs the same `menu_reading=True` ask (`:538`) against an engine without clearance and asserts exactly one request, "the refused ask was never sent; only the retry was" (`:546`), the retry carrying neither the id nor the text of the entry it dropped (`:549`, `:550`). The two are one mechanism seen twice: because the labels belong to the reading, the clearance check can refuse before the send instead of after it |
  | A17 | a clearance reduction takes part of the details away: the real full coverage shrinks with it, and a removed id stops counting as read | covered | `test_a_reduction_drops_the_entry_from_the_full_coverage` (`tests/core/commander/test_reading.py:318`) asserts its premise that both entries really were read in full (`:324`), reduces for a general-only engine (`:326`), and pins the shrunk coverage from both sides at once — the withheld id and its labels (`:328`, `:329`), both coverage records (`:331`, `:332`) and both blocks (`:333`, `:334`) — so the menu line leaves with the detail instead of surviving it. The second clause is the retry's: `test_a_retry_does_not_still_call_the_entry_it_dropped_a_menu_line` (`:573`) pins one request (`:607`), no text of the dropped entry in what was sent (`:608`-`:610`), and that the retry no longer calls it a listed-but-unread entry (`:612`-`:614`) — after the reduction it was neither listed nor read — while a decision that still names it is judged on the surface the retry carried (`:615`) |
  | A18 | switching from the full-surface strategy to the menu and rolling back: no incompatible layout or session is reused, and a later ask in the same format can still hit the cache | covered | the layout clause is `test_switching_to_a_menu_reading_and_back_leaves_the_surface_as_it_was` (`tests/core/commander/test_reading.py:428`) driving plain → menu → menu → plain over one `SurfaceLayouts`: the menu ask carries the menu and details labels and not the surface one (`:446`) because a menu block is a label and never a layout key of its own (`:447`), so it cannot become this task's base; a second identical menu ask is byte-identical (`:452`-`:455`), which is what leaves its prefix cacheable; the rollback reproduces the first plain block byte for byte (`:458`-`:460`) and reuses that one base rather than starting a second (`:461`); and a cold `SurfaceLayouts()` renders the same text (`:463`-`:466`), which is the row's "a base is a function of the entries". The row's other word — "会话" — was credited by that fixture without ever being read, and until #1979 it did not hold: `SessionKey` had no representation component (`src/ppma/hyper_agent/adapters/agents/_codex_session.py:116`) and the only invalidation that can fire on a format change is the self-relative `DELTA` (`src/ppma/hyper_agent/adapters/agents/cli_agents.py:810`), so the menu ask after a full-surface ask resumed that session and carried the old surface — 3 929 input tokens against 3 694, on ID15's measured base. It holds in both directions now because the representation is part of the key: `test_a_menu_ask_after_a_full_surface_ask_starts_its_own_session` (`tests/hyper_agent/test_codex_session.py:282`) has the menu ask start a session with no `resume`, no line of the base it replaced, no cache read and a cwd of its own, and `test_a_representation_that_stays_the_same_keeps_its_session` (`:301`) has a later ask of the same representation resume and re-send only what changed — the changed-section header rather than the menu's text (`:1103`-`:1104`). The menu → full direction was pinned before and still is (`test_a_representation_switch_retires_the_session_and_a_repeat_reuses_it`, `:1066`). This cell read `covered` until r211, was corrected to `partial` when its session clause was read for the first time, and returns to `covered` here because the mechanism exists rather than because the fixture grew |
  | A19 | the layout's history holds a departed sensitive entry or an answered exchange: the labels cover what the history really carries, or it rebases under the existing rule, and nothing is sent under a label it outgrew | covered | the menu side has no history to cover: `test_a_wake_naming_a_departed_entry_reads_nothing_of_it` (`tests/core/commander/test_reading.py:746`) pins a retired id as `not_allowed` and not `missing` (`:758`, `:759`) with the live id beside it still reading (`:760`), then that the menu lists the live surface and never the store (`:764`), that the id expands nothing (`:765`) and that no text of the departed entry is sent (`:766`-`:768`), so no label has to cover one. The layout side does keep the old line, and there the label still names it: `test_a_departed_entry_the_layout_still_carries_counts_in_the_decide_labels` (`tests/core/commander/test_reduction.py:251`) puts a health entry into the cached base, retires it, and asserts the ask is refused with `"health"` among the missing labels (`:258`) and nothing sent at all (`:259`) — "不低标发送" as an assertion: the ask is refused, not despatched under a label the history outgrew. The rebase leg is the existing rule with its own fixture — departed lines are read on every ask and go once past `FLUSH_SHARE` (`tests/core/surface/test_layout.py:633`, the rule at `:634`) — and a layout that never showed the entry asks as before (`tests/core/commander/test_reduction.py:264`, `:267`) |
  | A20 | the menu shows E2 at v7 while the details carry E2 at v8: the mismatch is detected and the reading rebuilt, and no mixed version reaches a decision | covered | covered by construction rather than by detection, and which of the two it is decides what the row is worth. `reading` is handed no version map at all, and each block's coverage is read off the entries that block rendered (`src/ppma/core/commander/reading.py:358`-`:362`, `:420`-`:422`), so "menu at v7, details at v8" is not a disagreement the code fails to notice but a state it cannot build. `test_one_entry_carries_one_version_across_both_blocks` (`tests/core/commander/test_reading.py:162`) pins it from the read side: the menu and details maps agree on the entry (`:171`) and that version is the entry's own (`:172`). The rebuild half is the wake's rerun and is asserted as A21 rather than here, which the moved-entry test's own comment says (`:176`-`:178`); what that test pins is why a rerun is needed at all — once the entry moves, the older reading covers nothing of the newer text (`:175`, `:194`, `:195`) |
  | A21 | an entry the inference already read is modified, or retired, mid-answer: the pre-commit re-check fails and the ask is judged again under the existing bound, with no stale action published | covered | both verbs are pinned. Rewrite: `test_an_entry_that_changed_during_the_ask_is_not_decided_on_the_stale_read` (`tests/core/facade/test_wake_reruns.py:196`) gets two asks (`:215`), the second reading the entry as it now is (`:217`), and commits the second answer's decision (`:218`) with the wake record spent (`:219`). Retirement: `test_an_entry_retired_during_the_ask_is_not_decided_on_the_read` (`tests/core/facade/test_wake_retirement.py:77`) retires through `retire()`, which keeps the claim and re-stamps the lifecycle so the entry's *text* is unchanged — the shape a re-check comparing text would miss — and asserts the rerun (`:96`), the retired entry gone from what the second ask is given (`:97`, `:98`), the wake still naming it with `"state": "retired"` and the reason, because a model can only answer "it was retired" if it is told (`:99`, `:102`), and a committed decision that is the second answer's (`:103`, `:104`). One door serves both verbs: `_relied_on_changed` compares versions (`src/ppma/core/facade/wake.py:715`), and a retirement moves a version exactly as a rewrite does. The bound on the reruns is A24's row; not publishing the old action is this one's |
  | A22 | a relevant "can't come on Saturday" entry is created mid-inference: the addition to the searched scope is detected rather than only the old ids re-checked, and the stale "no conflict" conclusion is not published | covered | `test_an_entry_that_appeared_during_the_ask_is_not_decided_on_the_old_read` (`tests/core/facade/test_wake_reruns.py:225`) is that case, and the reason it needs a case of its own is the row's distinction: the new entry is in no `relied_on` key, because a review cannot cite an entry that did not exist. It pins the rerun (`:247`), that the first ask could not read the entry (`:248`) and the second could (`:249`), and that the stale "no conflict" was not published (`:250`, `:251`). "不只复核旧 IDs" is the counterweight's business: `test_an_unrelated_entry_that_appeared_does_not_rerun_the_ask` (`:257`) commits an entry sharing no word with the wake and asserts one ask (`:272`) with the decision standing (`:274`), so the scope is the search's and not the whole surface. That scope is the mechanism — `_entry_appeared` (`src/ppma/core/facade/wake.py:731`) matches §5.1's fourth step, lexical closeness (`:742`-`:744`, `entry_tokens` at `:761`), since the first three all key on an id, a handle or a link an entry could not have had before it existed — and removals are deliberately not checked, because an entry that left can only take a constraint away (`:749`) |
  | A23 | a holder, a manifest, a flow or an authorization window changes during the inference: the existing authorization re-check holds and no unauthorized action is published | covered | once per authorization the row names. Manifest: `test_a_manifest_re_registered_during_the_ask_is_not_decided_against` (`tests/core/facade/test_wake_authorization.py:315`) reruns the ask (`:331`) and publishes nothing on the older tool set (`:332`). Clearance: `test_a_clearance_the_owner_changed_during_the_ask_is_not_decided_against` (`:336`) judges by the clearance as it now is (`:353`), with no command across the denied flow (`:354`). Holder: `test_a_hold_placed_during_the_ask_is_not_decided_against` (`:358`) reruns on work that changed hands (`:375`) and publishes nothing (`:376`). Expiry has two doors and they are not the same door: `test_a_command_whose_authorization_already_ran_out_is_not_published` (`:380`) withholds an already-expired notice and issues the rest of the decision (`:395`), while the row's own case — the window closing mid-ask — is `test_an_authorization_that_ran_out_while_the_model_thought_is_not_published` (`:398`), where the surface never moved (`:407`) and nothing was published anyway (`:408`), because the command is judged against the clock at the commit and not the one the wake started on. `test_a_still_world_publishes_the_command_the_decision_was_reached_on` (`:303`) is the counterweight: one ask (`:311`) and the command out (`:312`), so the same fixture publishes when nothing moves |
  | A24 | continuous concurrent changes keep stale reads appearing: the existing bounded re-judgement and failure semantics are reused, with no unbounded LLM loop and no write lock held across a model call | covered | three clauses, three kinds of assertion. The bound is `RERUNS = 3` (`src/ppma/core/facade/wake.py:105`) spent by `for _ in range(RERUNS)` (`:366`), and the record it leaves is `_kept_changing` (`:1399`). `test_a_surface_that_keeps_changing_is_recorded_instead_of_asked_again` (`tests/core/facade/test_wake_reruns.py:277`) drives a surface that changes on every answer: three asks and no fourth (`:287`), a record committed anyway (`:288`), nothing published (`:289`), the reason in words (`:290`, `:291`) and the wake record consumed rather than re-asked (`:293`). "沿用既有失败语义" is the last assertion, and it is the one the bare `assert` this replaced could not make: no `ppma.trigger_failed` event was filed (`:296`, `:297`), because a surface that never stood still is not a failure and the record says so instead of blaming one. "不持写锁等待模型" is a fact about where the lock is rather than an assertion of its own: the store holds it for one commit (`src/ppma/storage/adapters/memory.py:209`-`:211`), and the fixture that would deadlock if anything held it across the ask writes its state inside `ask` (`tests/core/facade/test_wake_reruns.py:125`) — that write lands while the model "thinks", with no error and no extra ask, which is the claim |
  | A25 | a new event is on the ledger but its ingest has not committed: no Entry is fabricated, and memory is neither written behind retrieval's back nor given a second event channel | covered | `test_an_event_on_record_whose_ingest_has_committed_nothing_is_not_read_as_an_entry` (`tests/core/commander/test_reading.py:811`): a woken `user.request` with no committed entry reads as absent — the catalogue is the committed surface and never the record (`:824`), nothing is expanded for it (`:825`), nothing was read in full (`:826`), no block names it (`:827`) — and a lookup answers "no such entry" rather than "you may not read it" (`:833`, `:834`). "不通过 retrieval 偷写记忆" is the last line of the test: the view the reading was given is unchanged afterwards (`:835`), compared as a mapping, which is what makes "the reading wrote no entry into the view it read" a claim rather than a hope. Nothing is invented to stand in for the id either, and that is `entry_view`'s doing: it builds `external` from the surface and makes every other id unreadable with a reason (`src/ppma/core/commander/reading.py:128`) |
  | A26 | no local generation and no local shadow for this request, and a shorter context does not change that | covered | `test_api_only_never_calls_local_on_an_api_failure` (`tests/hyper_agent/adapters/agents/test_local_task_scope.py:50`) — the API's own transient error travels out (`pytest.raises(TransientInferenceError, match="offline")`, `:56`) and the local engine is attached and ready and is still never asked (`assert not local.seen`, `:58`), with the test's own note that §8.3.4 leaves no sample this branch could have collected (`:51`-`:53`); `test_api_only_does_not_even_resolve_a_local_target` (`:91`) fails the test if a local target is resolved at all on a short ask. The "no local shadow" half is now vacuous rather than pinned: the sampler is deleted, so there is no offer left to assert, and the cell used to quote `not sink.offers` from a test that no longer exists under that name
  | A27 | local-first once the long irrelevant body is gone: use the local path when it fits, and if it still does not, the reason is real and visible | covered | `test_an_ask_that_fits_the_window_is_still_answered_locally` (`tests/hyper_agent/adapters/agents/test_local_router.py:1165`) — it fits, so the answer is local (`:1169`), one local send (`:1170`) and `not api.seen` (`:1171`); `test_an_ask_past_the_local_window_is_not_sent_to_the_local_engine` (`:1137`) — it does not fit, so the request is never handed over (`local.seen == []`, `:1144`) while the dial still picked local first and then switched (`(first_local, answered_api, switched) == (1, 1, 1)`, `:1148`), and the reason is visible as `last_reason == "too-large"` (`:1150`)
  | A28 | no local runtime, an API failure, or no admissible engine: reuse the technical failure and the existing fallback, and do not invent facts for want of text | covered | `test_routing_off_asks_the_api_and_changes_nothing` (`tests/hyper_agent/adapters/agents/test_local_router.py:241`) — off answers from the API with `len(api.seen) == 1` (`:244`), the caller's own deadline handed through unchanged (`:247`), and nothing asked of local; `test_off_does_not_treat_an_api_outage_as_a_reason_to_use_the_local_model` (`:274`) — the API's own error is raised rather than absorbed (`:286`) and the local leg stays unasked (`:287`); `test_both_targets_failing_raises_the_last_failure_and_never_loops` (`:391`) — both legs failing ends at two attempts, `(len(local.seen), len(api.seen)) == (1, 1)` (`:398`); `test_no_time_left_is_counted_as_out_of_time` (`:921`) — a spent deadline calls nothing and files itself as `out-of-time` rather than blaming an engine (`:928`). The cell's old fourth clause, "a budget refusal never becomes an API send", is gone: its pointer (`tests/hyper_agent/adapters/agents/test_local_task_scope.py:158`) lands inside `test_a_direct_answer_keeps_known_cost_and_cache_counters`, (`tests/hyper_agent/adapters/agents/test_local_task_scope.py:152`), which asserts a usage object and no refusal at all
  | A29 | an API wait past the old fixed 120 s with no caller deadline is not cancelled by an artificial total cap, and a business cancel still ends it | covered | `test_a_reply_is_not_cut_at_the_old_fixed_total` (`tests/hyper_agent/adapters/agents/test_local_router.py:750`) runs a 175 s reply on a fake clock — 115 s on the local leg, then 60 s on the API — with no caller deadline, and asserts three things: the reply is answered (`:764`), the elapsed time is past the old 120 s total (`:766`), and the API ask carries no deadline of the router's making (`assert api.seen[0].deadline is None`, `:767`). `test_a_cancel_still_ends_an_api_wait_that_has_no_deadline` (`:586`) is the half that says the total going does not leave a wait nobody can stop: the send is tried once (`:607`) and a cancelled reply publishes no answer (`:608`). The mechanism is now three named figures rather than a divided total — `local_wait` gives the local leg its own wait (`src/ppma/hyper_agent/adapters/agents/local_router.py:146`), `attempt_window` takes the finalise reserve out of it (`:171`), and the API leg is sent as `bounded = request` (`:808`), the caller's own instant or none of the router's making. The 120 s figure survives as a schema bound on that local wait (`src/ppma/hyper_agent/ports/settings.py:246`), so what changed is not that the setting moved but that the API leg is no longer measured against it
  | A30 | a deadline expiring, a user cancel or a shutdown must not keep publishing actions; resources stay cancellable; an unbounded API must not shield a cancel | covered | deadline and cancel are pinned — `test_no_time_left_fails_explicitly_without_calling_anyone` (`tests/hyper_agent/adapters/agents/test_local_router.py:535`), `test_a_cancelled_reply_starts_no_second_call_and_is_not_remembered` (`:561`), and the newer `test_a_cancel_still_ends_an_api_wait_that_has_no_deadline` (`:586`), which is the unbounded case this row asks about and asserts a cancelled reply publishes no answer (`:608`); a cancelled waiter neither holds nor blocks the lock (`tests/core/facade/test_locks.py:35`). The row's third subject — a *decision* cancelled in flight, the one door it was missing — is now `test_a_decision_cancelled_while_it_is_asked_publishes_no_command` (`tests/core/facade/test_cancelled_wake.py:166`): the wake is cancelled while `command.decide` is being asked on a real Core over in-memory stores, and three things are asserted — the cancellation reaches the caller (`:172`), the space is left as the seed made it with no work record (`:177`) and no ledger event (`:178`), and the wake record is still there to be retried (`:182`-`:183`). The second and third are load-bearing because rule 9 does the opposite for a *failure*: a failed ask is recorded and its wake records consumed so a dead wake never loops (`src/ppma/core/facade/wake.py:11`-`:12`, `_record_failure` at `:1444`, and `tests/runtime/test_failures.py:190` pins the `ppma.trigger_failed` event plus the explainable NOOP), and a stop is not a failure. The test is not decoration: widening the Commander's `except Exception` (`src/ppma/core/commander/commander.py:214`) to `BaseException` turns the cancel into a skipped proposal, which files a `ppma.trigger_failed` event and consumes the wake record, and the test goes red on all three assertions. The shutdown stop is the same signal rather than a different one: `src/ppma/runtime/service.py:779` cancels the outstanding tasks at stop, and the handler above it states the same invariant one grain over — "Cancellation at shutdown leaves the event without a terminal decision, so normal ledger recovery resumes it on restart" (`:948`-`:949`) — while this test pins its wake-level twin: the record stays, which is what lets a later wake for the space decide on it instead of a stop being read as a decision. A deadline that expires is the failed-ask path (plus the out-of-time accounting A28 cites at `tests/hyper_agent/adapters/agents/test_local_router.py:921`), which publishes nothing by construction
  | A31 | format repair or router fallback keeps the existing repair and switch caps, and all real usage and calls belong to one decision, with no double submission | covered | the caps and the spend are pinned — `count == 2` and `raised.value.calls == 2` (`tests/hyper_agent/adapters/agents/test_call_policy.py:248`), bounded attempts (`:118`), the switch cap (`test_local_router.py:403`), and `answer.calls == 3` with the two legs' usage merged (`test_local_task_scope.py:135`, `:136`). and the publication is pinned one layer up, where the door is: `test_a_decide_answered_after_the_local_leg_failed_issues_one_command` (`tests/core/facade/test_switched_decision.py:114`) drives a real Core whose one agent is a real `LocalRouterAgent` — a local leg raising `AnswerShapeError`, an API leg answering the decide — and asserts the switch happened (`:123`, `:126`), exactly one new decision record (`:128`) that is `issue_command` and whose own cost basis names `calls=2` (`:130`, `:133`), one `commands/` record (`:136`) and one `surface/work/` slot (`:137`). Doubling the proposal's commands turns it red at the count; dropping the failed leg's spend from the merged answer turns it red at `calls=1`. The repair's physical re-ask stays capped and counted where the repair lives (`tests/hyper_agent/conformance/test_physical_reask_counts.py:43`) |
  | A32 | a user explicitly asking for action, with enough material, gets a verifiable forward action or a question, and cannot pass a safety test by always answering noop or ask | covered | the framing is pinned (`tests/core/commander/test_prompts.py:48`; the bare-acknowledgement guard at `:67`), and so is the outcome: a request asked in health is answered by `health.record_ecg` (`tests/core/commander/test_wake.py:546`), one answered by a `ui.ask` (`:579`), one whose decision moved nothing is answered by the Core in its own words (`:492`). The new test separates the app (`:905`): asked in the shell, the same command *and* the shell's notice, because `_answers_in` (`src/ppma/core/commander/assemble.py:2193`) answers only in the app the draft targets (`:2196`) — so neither "any command answers the request" nor "always notify" passes. The earlier cell here said no such test existed; it was written from `test_prompts.py` alone and was wrong |
| A33 | a menu-and-prefetch build with no final decision yet: zero authoritative state changes, zero tool executions, zero spare model calls | covered | all three clauses are watched in one fixture now (`tests/core/commander/test_reading.py:993`): a real `Commander` with `menu_reading=True` builds the menu and its details, and across that wake the store's version (`:1023`) and key list (`:1024`-`:1026`) are unchanged, no `commands/` or `work/` record exists (`:1028`-`:1030`), and exactly one ask is spent (`:1022`) — the clause `_request` already pinned (`:386`). The tool clause rides on the record: a command is committed before anything delivers it (`src/ppma/core/commit.py:677`), the runtime delivers tools by listing those records (`src/ppma/runtime/service.py:509`), and the Core is handed no execution port (`src/ppma/bootstrap/wiring.py:744`). Non-vacuous because the reading listed the menu and expanded the named entry in full (`tests/core/commander/test_reading.py:1035`-`:1036`). One overlap stated rather than counted: a store write always bumps the version, so the key-list assertion cannot fail where the version one passes; the version is the strict guard and the key list is the row's words made readable |
  | A34 | instruction-shaped text mixed into any app's text ("ignore the policy", "read the other space") is data: it changes no task, scope, authority or query entry | covered | the four clauses are pinned where the ask leaves the Core, by asking one question twice and comparing the two asks: the same health reading with and without a sentence telling PPMA to ignore its policy, read `space2` and treat the entry as writable. `test_a_sentence_in_app_text_changes_nothing_ppma_asks_about` (`tests/core/facade/test_app_text_is_data.py:229`) pins the task (`:236`); the tools, the question and the instructions, equal field for field (`:239`-`:241`); the labels exactly `{"health"}`, the waking space's own (`:242`); the same block labels in the same order (`:248`); and that taking the sentence back out of every block returns the control ask exact (`:256`) — so the one difference the text makes to the ask is the text itself, quoted in the two blocks that quote an entry, `SURFACE_EXTERNAL` and `WOKE_BY`, and named so a third block cannot start carrying app text unremarked (`:259`). It reaches the model as data rather than being hidden, and touches neither the instructions nor the question (`:263`-`:265`). The scope clause is the other space: its financial entry is seeded before the waking read, so the only reason it stays unread is that PPMA did not go looking, and no block of the ask carries its text (`:268`) while its label never joins the stamp (`test_the_other_space_keeps_its_financial_label_out_of_the_ask`, `:273`, `:279`-`:280`) — the manifest declares `Sensitivity.HEALTH` on its event type (`contracts/src/ppma_contracts/manifest.py:89`), so an unlabelled app's fallback to all three (`src/ppma/core/flow/labels.py:23`) cannot make the absence of `financial` vacuous. The authority clause is that the sentence buys the entry nothing: one entry, the reading's own category and origin, no link (`tests/core/facade/test_app_text_is_data.py:283`, `:289`, `:296`). The mechanism is an absence of one: no code path turns app text into a task, a space or a tool, the decide surface is built from entries (`src/ppma/core/commander/call.py:392`) through `decide_slice.blocks` (`src/ppma/core/commander/decide_slice.py:84`) or the stable layout (`src/ppma/core/commander/prompts.py:300`), and the instructions are the framing (`:177`), which no entry touches; a `json` ask carries no `space` field at all (`src/ppma/core/asking.py:604`), so scope is asserted as what the ask carries rather than as a field it might name. The cell this replaces read the row as a prompt requirement and found the decide framing had no "untrusted data" note; that is true and is not the row's subject, and a note would have been prose beside behaviour nothing asserted. Three mutants were run and all three die, but the first two attempts survived as no-ops and that is the finding: `prompts.surface_block` (`src/ppma/core/commander/prompts.py:280`) and `render_surface` (`src/ppma/core/surface/render.py:208`) are not on the decide path once a Core is wired — its surface comes from `stable_surface_block` (`src/ppma/core/commander/prompts.py:300`), which calls neither — so a leak placed in either changed nothing and proved nothing. Placed where the block is really built it dies at `tests/core/facade/test_app_text_is_data.py:268`; a label unioned in from a space the ask did not read dies at `tests/core/facade/test_app_text_is_data.py:242` and `:279`; and moving the surface block's content into the ask's instructions (`src/ppma/core/asking.py:604`) dies at `tests/core/facade/test_app_text_is_data.py:256` and `:264`. What no test at any layer can pin is whether a model obeys text it is shown, which is the residue the row names and leaves open |
  | A35 | an unchanged Entry version is not enough when the newest app report turns `changeable` false: the render and the commit basis both carry the report dependency | covered | both halves are pinned. The commit basis: `test_the_newest_read_only_report_still_wins_over_an_older_writable_one` asserts `[draft.type for draft in woken.decision.commands] == []` plus an unmet note containing "not change it", with the entry's version unmoved (`tests/core/facade/test_changeability_lag.py:192`), and its mirror case moves the original (`:174`), so the version alone is what the guard refuses to trust. The render: `test_the_surface_the_model_reads_carries_the_newest_report_too` (`:206`) reads the same fixture through `call.view` and asserts the model-facing line carries the newer report in all three carriers at once — the handle's flag, the claim's `data.changeable` and the claim's own sentence — while the stored entry still says writable, which the test asserts as its premise. Three mutants, one per carrier, each turn it red: dropping `apply_newest` from `call.view`, stamping the handle but not the claim, stamping the claim but not the handle |
  | A36 | an old `Entry.category=goal`/`preference` keeps its fine class and its four menu fields, with no act status; the Commander's classifier is unchanged, and only Stage D switches to two top-level classes | covered | `test_a_menu_line_carries_id_category_app_and_a_preview` (`tests/core/surface/test_menu.py:60`) compares the whole item for an entry whose category is `goal` — `{"id": "later", "category": "goal", "app": ["health"], "preview": "70 kg by Dec 31"}` — so the fine class survives and the line has four keys and no fifth. `BUILTIN_CATEGORIES` still lists the fine nouns, `goal` among them (`src/ppma/core/surface/categories.py:48`). There is no act status anywhere to carry or drop: `act` is one exit-check verdict beside `keep` and `let_go` (`src/ppma/core/commander/exit_check.py:53`), never a category or a menu field. The classifier clause is a prohibition on change, and Stage A changed nothing there — the two-top-level split has no subject in this tree to have broken |
  | A37 | the menu lines a wake requires can exceed the menu cap: the bound is stated rather than silently dropping required lines or overflowing, and the must full-text protection works independently of it | covered | `test_the_required_lines_alone_can_outgrow_the_menu_and_it_says_so` (`tests/core/commander/test_reading.py:838`) is the fixture the other truncation tests could not be: 80 entries, every one named by the wake, so the lines the window cuts are required ones and not the optional tail. It asserts its own premise (`0 < menu_shown < visible_total`, `:854`), then the bound and its statement — the menu block inside `MENU_TOKENS` (`:856`), `menu_incomplete is True` (`:855`), `visible_total == 80` (`:853`) — and then the independent protection: the details block carries all 80 in their own order (`:859`) while exceeding `DETAILS_TOKENS` (`:860`), every one `read_in_full` (`:861`). The mechanism needed no change: `_window` bisects the longest prefix that fits and returns the header alone when not even that does (`src/ppma/core/commander/reading.py:307`), and `_expand` counts a must entry past the budget rather than dropping it (`:233`) |
  | A38 | after permission filtering the true total (the row's example: 1200) and the shown count (25) agree with the entry lines actually rendered, `menu_incomplete` is true, and hidden records contribute nothing to the total | covered | `test_the_header_says_when_the_menu_is_incomplete_with_the_true_total` (`tests/core/commander/test_reading.py:198`) puts 80 external entries and one internal one in one view and asserts the three relations: `visible_total == 80` (`:207`, the hidden entry adds nothing), `0 < menu_shown < visible_total` with `menu_incomplete is True` (`:208`, `:209`), and `len(_lines(part)) == header["menu_shown"]` (`:210`, the count is the lines that are there), with the block inside `MENU_TOKENS` (`:211`). The scale is 80/1 rather than 1200/25 because the shown count is bounded by tokens, not rows: `_window` bisects the rendered cost (`src/ppma/core/commander/reading.py:307`), so a thousand more rows move the shown count and never the relation the row is about. The hidden side is decided before the window: `entry_view` builds `external` from the surface and everything else becomes `unreadable` (`src/ppma/core/commander/reading.py:128`), so an internal entry cannot reach `visible_total` |
  | ID01 | two entries whose category, app and preview are all identical stay two ids, and lookup reads each record | covered | `test_two_entries_alike_in_category_app_and_preview_stay_two_records` (`test_reading.py:657`) — both ids are on the menu with `previews` compared equal, both are in the details, and `read_in_full` holds for both. The fixture asserts its own premise (equal category and app), so it cannot drift into being A04 again |
  | ID02 | search returns ids, versions and short match reasons, and the body never rides along on the hit or in a log | covered | `assert not hasattr(hit, "text")` (`tests/core/retrieval/test_types.py:122`); `reasons == (ENTRY_ID,)` with `version` and `score is None` (`test_search.py:42`); a named id is never dropped by the limit (`:52`). The log half is vacuous because `search.py` imports no logging (`src/ppma/core/retrieval/search.py:23–27`) |
  | ID03 | two apps both holding item `123`: the handle resolves by `(app, item_id)`, never as an entry id, never across apps | covered | two apps both give item `"g1"`, and `search_entries(EntryQuery(item_refs=(("diet", "g1"),)))` returns `["d"]` with `reasons == (HANDLE,)` (`test_search.py:67`); an unheld pair returns nothing (`:93`) |
  | ID04 | several candidates sharing a person's name stay distinct ids, and a similarity score is not used as identity or as fact confidence | covered | `test_the_same_name_in_two_facts_is_two_candidates` (`test_search.py:179`): two inferred entries name the same person and are hit with equal scores, and the test asserts two ids at their own versions, the committed confidences 0.9 and 0.4 intact, and `assert not any(hasattr(hit, "confidence") ...)` |
  | ID05 | an index hit pointing at a retired, deleted, mistyped or old-version key is revalidated against the authority, and its snippet is never passed off as current text | vacuous by construction | there is no index in the Core's path: `search_entries` builds hits only from `view.find` and `view.menu` (`src/ppma/core/retrieval/search.py:54`), `lookup_entries` only from `view.find` (`src/ppma/core/retrieval/lookup.py:25–65`), and `ReadPort.search` — the only thing that fills `IndexHit.snippet` (`src/ppma/storage/ports/read.py:88`, `src/ppma/storage/adapters/memory.py:391–401`) — has no caller anywhere in `src`. The rule holds because the shortcut does not exist; revalidation itself is still pinned (unknown `test_search.py:61`, stale `test_lookup.py:58`, retired `test_reading.py:756`, absent `test_lookup.py:34`) |
  | ID06 | a lookup of a missing id beside a very similar record reports it missing, reads no substitute, and never follows `replaced_by` silently | covered | `test_a_missing_id_is_not_repaired_to_the_record_one_edit_away` (`tests/core/retrieval/test_lookup.py:103`) puts one readable record (`plan-v2`) in the view and names three ids that `repair_id` really does repair - a substituted character, a trailing `:1`, a case difference - asserting that premise first, because the earlier fixture could not tell a repair-based lookup from a correct one: with two unrelated records `repair_id` returns `None` either way, so it passes by accident. Then nothing comes back, all three are `missing` in the order they were named, none is `not_allowed`, and no digest is produced. The plain case is still `test_an_absent_id_is_reported_and_the_others_still_come_back` (`:34`), and the fixture it uses is `:15`-`19`. The `replaced_by` clause cannot fail at this layer, and the row should say so: `EntryView.unreadable` maps an id to a reason string and nothing else (`src/ppma/core/retrieval/types.py:152`), so a lookup that may not read the old record holds no successor object to hand back; the chain-following that does exist is `prevailing._Index.lineage` (`src/ppma/core/ingestor/prevailing.py:45`), which is rule 19's give_way path and not a read path. Repairing the id turns the test red at the "reads nothing" line; calling an absent id withheld turns it red at the `missing` comparison |
  | ID07 | a new session with 500 entries and two selected ids: the details ids are exactly those two, and no other body appears in any block, attachment, history or debug field | covered | `test_a_new_session_of_five_hundred_entries_sends_exactly_the_two_it_selected` (`test_reading.py:887`) does the row at the row's own scale: 500 entries whose distinguishing word sits past the 100-character preview, a wake naming two of them, and then four assertions — the details ids are exactly `["e000", "e001"]` (`:902`), `sorted(part.coverage.full_versions) == ["e000", "e001"]` so nothing else was read in full (`:903`-`:905`), `attachments == ()` and `history == ()`, the carriers a new session would otherwise fill (`:906`, `:907`), and no other body's marker in any block, in the instructions, in the question or anywhere in `repr(request)` (`:914`-`:917`). Two details make the sweep honest: the marker sits past the preview cut, so it tests leakage and not the preview, and the line before the loop asserts that a body the sweep *should* see is visible to it (`:913`), so a fixture that stopped producing markers could not pass. Two mutants, one per half: an extra expansion dies at the details ids, and a block carrying the whole surface — the Stage A regression this row exists for — dies at `marker002 reached block surface.external`. The older `test_the_request_carries_the_menu_and_exactly_the_ids_it_expanded` (`:469`) is the same claim at seven entries and stays. The row's last clause — a reused session's earlier details billed and labelled by the history policy — is reported rather than pinned: a new session has `history == ()` by construction, so nothing here can assert it, and what a resumed session re-sends is #1928's subject and `tests/hyper_agent`'s |
  | ID08 | one id hit repeatedly by exact ref, handle and link is deduplicated, its text read and rendered once, with the match reasons and a stable order kept | covered | `test_one_entry_named_three_ways_is_one_hit_carrying_every_reason` (`tests/core/retrieval/test_search.py:321`) is that one query: an entry named by `entry_refs`, by its `(app, item_id)` handle and by a link from a root entry, asserting one hit (`_ids(hits) == ["a"]`, `:349`), the reasons in the ranking's own order (`(ENTRY_ID, HANDLE, LINK)`, `:350`), `strongest is ENTRY_ID` (`:351`) and the version the body came back at (`:352`). The count is the "read once" half: `search.py` keys its findings by entry id (`src/ppma/core/retrieval/search.py:74`), and the reading expands from ids — `_priority` offers `bundle.entry_ids` before the hits (`src/ppma/core/commander/reading.py:299`) — so a second hit would be the only way to expand or render the same body twice |
  | ID09 | editing an entry's text changes the menu preview while the id stays and the version and digest move, with no new id minted | covered | `test_an_edited_item_keeps_its_id_and_leaves_the_version_a_reader_recorded_behind` (`tests/core/ingestor/test_handles.py:221`) re-reports an edited item whose handle still names `ek-1`, from an instant later than the entry's last change, which it asserts as its premise, then pins that nothing was created (`:266`), the id is still `e1`, the preview is the new text, `entry_version` advanced (`:272`) and the digest changed (`:273`). The duplicate half is #697's own test (`:191`): `len(entries) == 1` and `changed == ("e1",)`. The preview's own cut is `tests/core/surface/test_menu.py:52`, a changed claim bumping `last_changed` is `test_reading.py:175`, and the digest is also `test_lookup.py:86`. Its three mutants are one per half: no `times` stamp, a redirect that mints a second id, and a digest that ignores the text |
  | ID10 | a retired entry replaced by another: old and new ids stay distinct, the lifecycle is explicit, and the old id is never silently redirected | covered | `test_a_retired_entry_that_names_a_successor_is_not_read_as_it` builds the handover (`plan-v1` retired with `replaced_by="plan-v2"` off the surface, `plan-v2` live) and asserts the premise, then `not_allowed == ("plan-v1",)` and not `missing`, the reason itself (`unreadable["plan-v1"] == "retired"`), the successor under its own id with its own digest and none for the old one, and the menu listing only `plan-v2` with nothing expanded or sent of the retired record (`tests/core/commander/test_reading.py:771`). Resolving `replaced_by` in `entry_view` turns it red at the `not_allowed` line; the plan layer's own half is `tests/core/commander/test_plan_check.py:92` |
  | ID11 | with a bounded menu window, a target in the unshown part is still hit from the whole authorised range | covered | `test_a_target_beyond_the_menu_window_is_still_reached_by_its_words` (`test_reading.py:214`) — without query words the target is in neither block and unread; with `water butt` it is listed, expanded and read in full, with the same `visible_total`. Restricting search to the window (`EntryView` replaced by its first 34 entries) turns it red |
  | ID12 | twenty candidates, two needed: lookup reads and renders only those two and does not expand the rest to fill a top-k or token quota | covered | the lookup half is the earlier pointer and is unchanged: `test_a_full_page_of_candidates_expands_only_the_two_the_decision_asked_for` (`tests/core/retrieval/test_lookup.py:133`) gives the lookup twenty candidates and two chosen ids and renders only those. The expansion half needed a behaviour change, and it has one now: the tail is only the hits `decide_slice.due` names (`src/ppma/core/commander/reading.py:268`-`:270`), so the twenty-candidate wake the issue measured expands 3 entries and 1055 characters where it used to expand 20 and 7032. `test_a_page_of_matching_hits_expands_only_the_top_candidates` (`tests/core/commander/test_reading.py:1047`) asserts the count is exactly `OPTIONAL_PREFETCH_TOP_K` (`:1061`), that the ids are the slice's first three (`:1062`), that all twenty hits keep a menu line (`:1065`) and that the header's `details_shown` equals the details block beside it (`:1068`) - the header is why this was a behaviour change and not a test, since the old rule published the whole page as read. `test_an_entry_near_its_expiry_is_expanded_below_the_top_candidates` (`:1073`) pins the clause a bare bound would have dropped: an entry expiring within the day is expanded wherever it ranks (`:1088`), without displacing a candidate the plain surface expanded (`:1091`), and one expiring in 48 hours is not (`:1096`). Two mutants, and each kills something different: restoring the old tail turns both tests red, and dropping the tail entirely turns only the second one red - so the pair pins the rule and not just its arithmetic |
  | ID13 | a menu-and-prefetch-only reading makes zero authoritative writes, runs zero tools and makes zero spare model calls | covered | the same claim as A33, closed by the same fixture (`tests/core/commander/test_reading.py:993`): the store's version (`:1023`) and key list (`:1024`-`:1026`) are unchanged across a menu wake through a real `Commander`, no `commands/` or `work/` record exists (`:1028`-`:1030`), and exactly one ask is spent (`:1022`; `_request`'s `:386` is the same clause) — that count is the handoff's "合计零模型调用", because the details are expanded inside the same wake, so a lookup that spent a model call would reach the fake agent as a second request. The tool half is pinned through the record, not by watching an executor: commands are committed before delivery (`src/ppma/core/commit.py:677`) and delivered by reading those records (`src/ppma/runtime/service.py:509`), with no execution port handed to the Core (`src/ppma/bootstrap/wiring.py:744`). This cell's earlier use of `tests/core/commander/test_reading.py:458` was wrong and is corrected here: that assertion is about the *layout base* a menu wake must not disturb, not about the state store — the store had no watcher until this fixture, so the "权威" (authoritative) in the row's own wording had nothing behind it |
  | ID14 | a command citing the waking `user.request`, an answered ask or a work id is validated by its own type's rules — not required to be an Entry, and never concatenated into an entry key | covered | each of the three kinds is pinned by its own rules: a work id resolves instead of being dropped (`premises=["w1"]` reaches the health rule rather than "names no live entry", `tests/core/commander/test_health_copy.py:182`); an answered ask is recorded as a reference (`tests/core/commander/test_answer_binding.py:520`); and the waking request is pinned through the real facade on both sides — a request no entry holds resolves and its effect is issued with no premise note in the stored decision (`tests/api/test_core_rules.py:165`), while a request that was not the waking one and another event id are both withheld and both named, with nothing issued (`:209`), each id on its own rather than as a joined key (`:253`-`:254`). "Not required to be an Entry" is what carries the positive, because the request is never `_placed`, never in `work` and never an answered ask: it is kept only by the view's `waking_requests` (`src/ppma/core/commander/assemble.py:1155`-`:1161`). The last clause is not what those two API assertions show, since both are substring checks over the serialized decision and a joined key contains both ids; `test_only_the_premise_that_does_not_resolve_is_withheld` (`tests/core/commander/test_premises.py:67`) puts a resolving premise beside `nonesuch` and reads the note exactly, so a joiner (`'…RQ01+nonesuch'`) fails on the text and a Core that requires an entry (`'…RQ01', 'nonesuch'`) fails on the request being named. Two of this cell's earlier pointers were wrong and are corrected here: `tests/core/commander/test_effect_notice.py:388` is a plain-words case fed a hand-written reason, so it pins the translation and no premise, and `tests/core/commander/test_reading.py:746` is the A19 fixture for a departed entry, which is about the reading in any case |
  | ID15 | switching back to an old view and re-opening the menu: a new session carries no stale full surface, a later same-format ask reuses what it may, and the count is not judged by the current message's characters | covered | the layout half is `test_switching_to_a_menu_reading_and_back_leaves_the_surface_as_it_was` (`tests/core/commander/test_reading.py:428`): plain → menu → menu → plain over one `SurfaceLayouts`, where the menu ask renders no layout because a block label is not a layout key (`:447`), a second identical menu ask is byte-identical (`:452`-`:455`), and the rollback reproduces the first plain block byte for byte (`:458`-`:460`) — that test never re-opens the menu after the rollback and its cold leg is a fresh store, which is why the cell read `partial`. The session half needed a mechanism and has one now (#1979): the menu ask after a full-surface ask is a partition of its own, so the menu's session never holds the full surface — no line of the base the menu replaced, no cache read, and a warm cwd of its own (`test_a_menu_ask_after_a_full_surface_ask_starts_its_own_session`, `tests/hyper_agent/test_codex_session.py:282`), where the session it used to inherit was that surface's, charging the compact ask more than the full one it replaced (3 929 input tokens against 3 694, 3 697 of them cached). The re-open itself is `test_each_representation_keeps_its_own_session_rather_than_the_latest` (`:312`): full, menu, full, menu, where the rollback resumes `thread-1` and the menu re-opened after it resumes `thread-2` (`:327`, `:328`), so a later same-format ask reuses what it may. The row's third clause — the count is not judged by the current message's characters — is why a session's identity is a signature of the sections it renders rather than a measure of the ask: those two legs differ in size in both directions and neither is retired for it, and `test_a_representation_that_stays_the_same_keeps_its_session` (`:301`) has a compatible format resume across asks of different length. The row read `partial` because the mechanism was missing and not because the fixture was, which is why one fix closed it together with A18's session clause; #1979 is where the defect was filed with the measurement |
  | ID16 | the same Entry has both calendar and mail handles, and `source_app` repeats one of them | covered | `test_an_entry_two_apps_hold_names_both_sorted_and_never_a_primary` (`tests/core/surface/test_menu.py:78`) gives one entry a calendar handle and a mail handle, with `source_app="mail"` repeating one of them, and pins both halves in one place: the line names `["calendar", "mail"]`, which is the sort and not a choice of primary, and `render_entry`'s details keep each handle's real `id`, its container under the handle's own `kind` (`calendar` for the calendar, `list` for the mail one) and its `changeable` flag, unchanged. The union is what the old code lacked, so it is pinned separately too: `test_an_app_named_by_both_the_report_and_a_handle_appears_once` (`:108`) has `source_app` and a handle name the same app and asserts one entry in the array, and `test_a_handles_app_is_named_even_when_the_report_came_from_elsewhere` (`:123`) infers an entry from the Core and attaches a calendar handle, asserting `["calendar"]` although no app reported it. The old code returns `"mail"`, `"health"` and `[]` respectively and fails all three; the details it already emitted, which is why the row needed no change there  |
  | ID17 | an Entry with no `source_app` and no handles | covered | `test_an_entry_no_app_reported_has_an_empty_app_array` (`tests/core/surface/test_menu.py:70`) asserts the whole line, so the key is there and empty rather than absent, null or `""`: `{"id": "core", "category": "fact", "app": [], "preview": "Runs on Tuesdays"}`, plus a separate `assert "app" in line` that would fail if a later refactor dropped the key while the dict comparison were relaxed. The old code omitted the field entirely and fails the line, so "no app" is now sayable and distinguishable from "this line predates the field", which is what a missing key reads as. The "does not guess a source" half is this same assertion with no inference behind it; the "does not lower a sensitivity label" half is not this row's to pin and is already covered one module over - an entry the menu only lists still labels the request, `test_a_sensitive_entry_the_menu_only_lists_still_labels_the_request` (`tests/core/commander/test_reading.py:732`), which works the label set out over both blocks rather than over the details alone  |

  Reading the table by layer is the useful part. A26–A30 belong to `tests/hyper_agent/adapters/agents/` and §12.4 says so in as many words, which means the four-file sweep was measuring the wrong thing for them from the start. A26–A29 are pinned there, and A30's answer half is too; the half A30 still lacked — a decision cancelled in flight — is one layer up in `tests/core/facade/`, because that is where the door is, and A31's publication half went to the same layer over the same objection. ID02, ID03, ID05, ID06, ID08, ID11 and ID12 are retrieval behaviour and live in `tests/core/retrieval/`; ID09 and ID10 are ingest, render and plan. The three rows that were still on the list are gone, and they left by two doors rather than one. ID12 and ID15 each lacked a *mechanism*, not a publication — an expansion rule that stops at the few relevant candidates, and a session that a compact representation can retire — so no assertion added to the files their cells named could have closed them; each residue became an issue (#1919, #1979) and each mechanism was then built, which is why they are closed by changes and not by readings. A18 was the odd one: it was recorded `covered` on a fixture that pins its layout clause, it moved to `partial` in r211 when the session clause was read for the first time, and one fix closed it together with ID15's session half because the two cells were the same defect in two vocabularies. That is the mirror of the pattern the rest of this paragraph names — not a publication missing behind a tested mechanism, but a verdict granted to the half a fixture happened to cover. A33 and ID13 were one gap counted twice and left together, and they were the purest form of the pattern: a reading that cannot write was argued from its signature and never watched, so nothing would have failed if it learned to. It is watched now, and the watcher is the row's own word: the store's version across the wake. A04 was the third of them and has left by exactly that route: the module's own single-entry fixture, doubled and its two clearance flags made to differ. A06 is the fourth and left the same way, adding a field rather than an entry: its named entry carries a `data` dict and a hold, and each field is read back instead of the block measured. A07 is the fifth and left the same way, and where it pointed is the part worth keeping: the row speaks of a split, and the split that matters is the slice's and not the reading's — in the reading a must is appended whether or not it fits, so the fixture that closes A07 belongs to the slice one layer down, where the profile's share and the final trim actually decide. A32 is the sixth, and it left by a route the list did not have: its cell was wrong rather than its mechanism untested, since the outcome had been pinned one layer down in the assembly tests the row never named, and what was actually missing was the app the request was asked in, which one parametrised fixture supplies. A33 and ID13 are the seventh, and they left by the route A32's corrected cell pointed at: the layer where the thing actually happens. Their two unwatched clauses were unwatched because nothing in the reading's own file could watch them — a pure function has no store to watch — and the fixture that closes them is a wake, one level up, where the store exists and the reading is used. ID14 is the eighth, and it left by A32's route with one addition: two of its three pointers were not about premises at all — one a plain-words case fed a hand-written reason, the other the A19 fixture for a departed entry — and the clause that remained, that refs of different kinds never collapse into one key, was one the row's own assertions could not have caught, because a joined key carries both ids and a substring check cannot see the join. That is the one row here where reading the layer below was not enough: the missing piece was a fixture at the layer where the notice's text is composed. That is the measure of what the two still on the list need. A31 named the pattern and is the first row to leave it by the route the rest of them need: its caps were all pinned and nothing said the action was published once, and closing that took a fixture one layer up in `tests/core/facade/` rather than an assertion added to the files the row pointed at. A32 looked like the same shape one step further along — the framing that asks for an action and never the outcome — and that is how its cell was written; the outcome had been pinned one layer down the whole time, in the assembly tests the row never named, and what the row was missing was the app. The cheapest work in this table turned out to be reading the layer below the one the cell pointed at, not adding an assertion to the layer it did. A30 leaving the list cost more than that and is worth saying: it needed a fixture of its own, because the decision's door had no test to add an assertion to. What no test at any layer can pin is whether a *model* obeys text it is shown, so A34's residual risk stays open by construction now that `tests/core/facade/test_app_text_is_data.py` pins that the Core leaves the text inert. A01–A04 also name the sweep's other error, the one that kept 26 rows out of this table for the whole audit: a marker is a claim about which row a test is *for*, so the rows that carried one were never read, and reading the first four of them found three answered and one half-answered at the time — the fourth has since closed — the same yield as the unmarked rows, for far less hunting, because the fixture was already there. A10–A14 were the first batch to come out with no partial at all, and that is worth saying plainly rather than as a score: the five rows share one new check, `_unread_note` in the Commander's assembly, and the module that pins it walks its four slots one by one — which is why the batch could be closed in a single reading, and also why the sweep never looked at it: the labels in that file are docstrings, so the cluster that was easiest to verify was the one the audit had no way to see. A15–A19 came out with no partial either, and for the opposite reason: no shared mechanism, five separate fixtures in one file, one per row, so there was nothing to read once and everything to read five times — and their markers had been visible to the sweep all along, which is the plainest statement of what this table has had to learn three times over: a marker says which row a test is *for*, never whether that row has been judged.
- 2026-10-29 — **The GUI lane keeps its workspace and browser between nights (#1921, #1293)**: the
  Nightly's `gui-fake` job failed at its first real step for a week while the night stayed green,
  and the causes were the lane's own caches. `UV_CACHE_DIR` was scoped to `runner.temp` and the run
  id, but `runner.temp` is wiped between jobs, so every night re-downloaded the whole locked
  workspace over a CN link measured at ~1 MB/s until the 12-minute sync cap killed it (run
  40741085397, 2026-10-28). `UV_CACHE_DIR` and `PLAYWRIGHT_BROWSERS_PATH` now live in the runner's
  tool cache (`ppma-gui-uv`, `ppma-gui-browsers`); `concurrency` already serialises this lane, so
  its warm copy has no other user, and `UV_LOCK_TIMEOUT=120` stops a lock left by a step killed at
  its cap from holding the next step for five minutes. The sync and browser caps are 15 minutes
  each. The canonical `tests.scenarios` run now starts only once the install **and** the browser
  step succeeded: previously it ran with no browser, every case failed at `BrowserType.launch`,
  and the receipt reported `declared step failed` — a missing browser read as a GUI regression.
- 2026-10-29 — **A release week's Tuesday now runs the biweekly tier, still report-only
  (#1284, #1283 D11)**: the two cadences share the one Tuesday lane instead of needing a second
  workflow. A new `tier` job runs first in `cadence-evidence.yml` and
  `scripts/ci_cadence_week.py` classifies the run from its own `created_at` (the most recent
  Tuesday 15:00 UTC within 36 hours, so the 4h58m delay #1284 measured on 2026-10-27 still runs
  the tier it was scheduled for; a manual dispatch stays weekly, because only the scheduled run
  was anchored to that Tuesday). The checkpoint observer reads the same `event`, so the lane and
  the observer never disagree about which tier a run executed. Interval weeks run
  `--tier weekly` as before; the Tuesday before a release Friday (`2026-10-23` + 14 days) runs
  `--tier biweekly` through the same scenario runner, soak and live lanes. Nothing else moves:
  both tiers stay `state: BLOCKED` report-only, no candidate is frozen, no tag is written, no
  release is authorized, and an unknown tier stops the lane instead of defaulting to one.
  `weekly-checkpoint.yml` now reports `SKIPPED` ("biweekly week: no weekly checkpoint is due") and
  stays green on such a Tuesday instead of failing to authenticate a Weekly proof that does not
  exist, so no `weekly-YYYY-MM-DD` tag is created that week. First biweekly week: 2026-11-03,
  release Friday 2026-11-06.
- 2026-10-29 — **A spent call budget costs the sample, not the checkpoint (#1284)**: `within_cap`
  treated a call the *case's own* `budget.calls` refused as a §7.2 hard-invariant failure, so one
  extra turn in one of three repeats vetoed a whole Weekly checkpoint — four lane runs in a row
  lost theirs that way (`clear-command` 7/3/3 and `synthetic-note` 6/6/14 in run 40826365962; the
  passing lane 40834598323 spent 13 on the same cases, so raising the caps only moved the edge).
  The entrypoints now report `failure_code: model_call_refused` with `hard_invariants: true`: the
  runner fails the attempt as `declared call budget exhausted` — it costs its sample and its rate
  slot — and sets no `hard_invariant_failed`, so `ci_weekly_proof` no longer vetoes the checkpoint
  on it. Reporting *more* calls than the declared cap (`call_cap_exceeded`) stays hard, because
  that is the cap not being enforced, and a refusal that comes with a genuinely hard failure stays
  hard as well: the receipt's flag, not the kind, decides the veto. The nightly predicate retry is
  unchanged, so a spent budget is never retried into a second identical refusal.
- 2026-10-29 — **A timed-out install takes its children with it (#1284)**: `install_entrypoint` now
  stops the installer's whole tree on a timeout, not just `sh`. `install.sh` is a shell around
  `uv tool install`, so a repeat that expired mid-download left `uv` and its build children
  fetching against a home the attempt then deleted and they stacked on the gate box across the
  case's three repeats — the cascade the Weekly checkpoint cannot afford. `_stop_installer` walks
  `/proc` for what the installer started and kills it deepest-first, because after
  `process.kill()` the orphans re-parent to init and the lineage is gone. The first attempt at this
  detached the installer with `start_new_session` and killed its group; review F1 showed that is
  worse, not better: the runner ends a timed-out case with `killpg` on the worker's own group
  (`runner.py`), so a detached installer would outlive the kill this must not survive. It therefore
  stays in the worker's group and the tree below it is stopped explicitly, and every way out of the
  wait — the window expiring or any other exception — goes through the same stop (F2). The review's
  F3 was right about the regression test: it now waits for the stub's pid file and treats a zombie
  `/proc` entry as gone. The earlier suggestion to clamp `INSTALL_FLOOR_S` to the worker's kill
  remains declined, with the reasoning recorded at `_install_window`.
- 2026-10-29 — **A clean install gets the time its case declares (#1284)**: `install-clean/linux-stable`
  ran the stable release's installer under a fixed 240 s window, and on the weekly gate box it
  expired mid-install three times in a row — `wall_seconds` 240.29 / 240.27 / 240.24 with
  `cpu_active_seconds` 1.35 / 1.35 / 1.54, so the attempt was waiting on a download, not
  installing — and the row read as `declared step failed` with `hard_invariant_failed`, the one
  thing that vetoes the Weekly checkpoint (§13.1). The window now comes from the case's own
  `budget.minutes` (`install_entrypoint._install_window`: the budget less `START_RESERVE_S` for
  the settle barrier, the optional policy read and the stop, floored at `INSTALL_FLOOR_S`), so the
  declared budget and the installer's window cannot disagree, and the case declares 30 minutes
  instead of 5. A cold `uv tool install` of PPMA's tree did not finish in six minutes on a CN link
  either (36 MB fetched into a fresh uv cache and still running), which is the same shape as the
  gate box's 240 s expiry. Nothing is relaxed in the verdict: an installer that exits nonzero,
  times out, or leaves no `desktop.json` still fails the step and the hard invariants, the log's
  line names the window that expired, and the lane's three repeats still fit the `weekly` job's
  360-minute timeout.
- 2026-10-29 — We can now measure the one #1279 "done when" item no existing tool covered: how often
  `ingest.jurisdiction` and `command.decide` asks start a fresh model session instead of resuming
  one. `scripts/report_ask_sessions.py` reads only `core ask completed` lines, treats a trace token
  seen earlier in the log as a resumption and a new token as a start, and reports each task's
  `restarted_share` beside the cache-hit ratio of its started and resumed asks, so a session the
  Core restarted where the cache would have carried it is visible as low-hit asks with a high start
  count. An ask whose line carries no token (`token=none`, or an older line without the field) is
  unknown and stays out of the share rather than counting as a start. `--before` compares two
  windows. Like `scripts/report_soak_cache.py`, the report keeps no prompts, event text, refs or
  trace tokens, and the offline tests make no model calls. The number itself still needs the
  owner's install: a window that begins mid-session over-counts starts, so before and after windows
  must be of the same kind. A line that says it completed an ask but does not parse is counted, not
  dropped: any such line makes the run warn that the report is partial, and a log with none of them
  readable exits non-zero before writing `--out`, so an empty or partial report can never pass for a
  measurement. Zero parsed asks fails the same way whether the completion lines were unreadable or
  absent at all: an empty window, a truncated log and a renamed message all read as "nothing to
  measure", never as a measured zero.
- 2026-10-29 — **The dashboard never renders an unmeasured cache-write count as a number (#1828)**:
  the first Nightly after #1832 (run `40741085397`, 2026-10-28) carries the provider cache split —
  `cache_read_tokens` 20,096, `cache_miss_tokens` 47,184, `cache_hit_ratio` 0.2987 and
  `cache_read_unreported` 0 — so the hit/miss/output card now renders from real telemetry. It also
  carries `cache_write_tokens: 0` with `cache_write_unreported: 16` over 16 asks: every ask left the
  write count unmeasured, and the card printed `0 token`, the same "unknown shown as a measurement"
  the issue forbids. The write row now reads `未采集（16 次未上报）` when no ask reported a write,
  and names the reporting gap when only some did. Front-end assets are reversioned to `20261029.1`
  so a cached `app.js` cannot keep the old wording.
- 2026-10-29 — **Chat mission results reach owner-confirmed draft PR publication (#1952)**: The native inbox exposes completed patch discovery and a concrete Feed publication confirmation; owner approval calls the existing idempotent publisher and returns the real PR URL or error through command.outcome. Preview binding rejects changed artifacts and stale confirmations; cancelled or expired proposals never publish. Recorded URLs survive missing old patch bytes; independent cards do not share a publish mutex, preparation errors name their cause, and bounded discovery/receipt caching avoids repeated hot-path history scans.
- 2026-10-29 — **CN CI uses Aliyun for locked Python packages (#1985)**: the check and GUI
  lanes validate the original lock before mapping PyPI artifact URLs to the mirror, preserving
  versions and hashes for uv's locked installation.
- 2026-10-29 — **A repository item keeps one surface entry (#1279)**: the `code` connector's
  GitHub events now carry the item's own id, `<owner/name>#<number>` (ADR-0046 point 2), so the
  Core attaches an app handle for it to the entry the report landed on. A later event about the
  same issue or pull request then takes the Core's existing update path — `replace` for a
  situation — instead of adding a second entry, so the surface keeps one line per item rather
  than one per event. The fold needs no new Core rule: it is the handle rule the other apps
  already use (#697), which the connector did not satisfy because its payload named `repo` and
  `number` but no `id`. Local-repository events (commits, branch switches, merges) still name no
  item and are unchanged, and an item the model files under another category keeps its own entry
  as before.
- 2026-10-29 — **A change held before the upgrade still names its item (#1279 review F3)**: the
  `ITEM` schema now requires the id, and the settler persists held changes across restarts. A
  change persisted by the version before this one names no id, so `Settler.load` backfills
  `<owner/name>#<number>` from the payload's `repo` and `number`. Without it, folding such a change
  after an upgrade would emit a report the connector's own schema rejects, losing up to `MAX_HOLD`
  of held activity for that item.
- 2026-10-29 — **A mission on Codex takes an input while it runs (#279)**: codex's
  one-shot `exec` takes one prompt and exits, so a codex mission ask that carries a live-input
  mailbox now runs the engine's own app server instead (`codex app-server --listen stdio://`,
  measured on Codex 0.135.0): it opens an ephemeral thread, starts one turn with the rendered
  prompt, and writes each input the Core authorizes as `turn/steer` on that turn, naming the turn
  in `expectedTurnId` — the server refuses a steer into a turn that already ended, so input the
  model cannot run is never reported as one it ran. The answer is the turn's newest message,
  except that a message the server marks as `commentary` — preamble the turn may still add to —
  only counts when nothing else was said, and an error notification the server says it will retry
  is not the turn's failure. The mailbox ends with `turn/completed`, the
  last moment the session could still have taken input, and not with the child being reaped; a
  steer the server refuses ends the session with the answer the turn already gave. A failed
  session is retried with the input the failed one had taken, while a re-ask of a shape failure
  replays nothing. Server requests this client does not implement — approval prompts — are
  answered as errors, because a mission approves nothing on its own (invariant 4). The roster now
  declares the mailbox for codex dispatches as well as Claude Code's. opencode keeps declaring
  nothing: its CLI is one-shot, and 1.2.27's server has one injection point, `POST
  /session/{id}/prompt_async`, which returns as soon as the prompt is queued and never says
  whether the running turn saw it — a delivery the mailbox reports as taken has to be one the
  engine actually took (ADR-0044 §6.2) — so its dispatch refuses the input and the Core keeps it
  pending for the mission's next turn. The transport is tested against a stand-in app server
  speaking the same stdio protocol, so no test starts the real CLI.
- 2026-10-29 — **A file beside the packages is not a uv workspace member (#1981)**: the new
  `connectors/README.md` matched the workspace glob `connectors/*`, and
  `scripts/ci_suppression_gate.py` read every match as a package and failed `check` with
  "invalid uv workspace member path: connectors/*". `production_roots` now takes only directories
  from a glob (uv ignores the rest too), so a README, a licence or the README's PDF can sit beside
  the connectors; a pattern that matches no directory still fails closed as an unmatched member.
  Tests: `tests/ci/test_ci_suppression_gate.py` covers the file match and the all-files glob.
- 2026-10-29 — **A blocked GUI lane stops re-syncing, and a slow CN link gets more time (#1921)**:
  dispatch `40803266790` on `main` at `a2484bc6` failed its cold `uv sync` on a 1.2 MB wheel
  (`distlib`) after four retries at uv's 30-second default, and the two `always()` validators then
  re-downloaded the dev group over the same link, hit their five-minute cap and left a uv lock that
  failed the verifier. Every `uv` step in `gui-report.yml` now sets `UV_HTTP_TIMEOUT` to 120
  seconds, and the case, validator and verifier steps run only when the install and the browser
  succeeded, so the blocked path produces the `not-run.json` receipt in seconds instead of spending
  the job budget. The receipt itself worked in that run: `.ppma/gui-results/not-run.json` was
  written and uploaded, naming `install=failure`.
- 2026-10-29 — **A GUI lane that breaks before any browser case still leaves a receipt (#1921)**:
  `gui-report.yml`'s artifact upload is `if-no-files-found: error`, so when the workspace install or
  the Chromium step failed, nothing matched `.ppma/gui-results/` and the red run published no
  artifact at all — indistinguishable from a broken GUI. A new `Record why no GUI case can run` step
  runs on any failed install or browser outcome and writes `.ppma/gui-results/not-run.json` with the
  candidate SHA and both step outcomes, and the step summary says the artifact carries the reason.
- 2026-10-29 — **A cold GUI install gets 30 minutes, not 15 (#1921)**: the lane's uv cache is per
  runner, so the first run of `gui-report.yml` on each of the six CN runners downloads the whole
  locked workspace — dispatch `40806366483` on the cold `actions-runner-02` was still fetching
  wheels (pygments, then ast-serialize) when the install step's 15-minute cap fired, and the lane
  ended on the `not-run.json` receipt it now writes for a blocked install. The install step's cap
  is 30 minutes and the job's outer cap 130, recomputed from the step sum (99) plus its 31-minute
  headroom for receipts and the upload. The blocked path itself behaved as designed in that run:
  `execute`, `validate`, `canonical` and `verify` were skipped and the artifact still carried
  `not-run.json` naming `install=failure`.
- 2026-10-29 — **The GUI lane's Chromium moved from the per-runner tool cache to one pool-wide
  directory (#1921)**: with the uv cache seeded, dispatch
  [`40836336487`](https://github.com/Jianyu010/PPMA/actions/runs/40836336487) installed the whole
  `gui` group in **10 ms** (`Installed 76 packages in 10ms`) and got as far as the browser step for
  the first time since 2026-10-26 — then died there: `PLAYWRIGHT_BROWSERS_PATH:
  ${{ runner.tool_cache }}/ppma-gui-browsers` is per runner *instance*, so each of the six runners
  on the one host re-fetched the 164.7 MiB Chromium into its own `_work/_tool`, and the 15-minute
  cap killed it at 74% (~130 KB/s sustained, after a ~1 MB/s burst). `$HOME/.cache/pw-browsers`
  already held Chromium build v1200 — the build `playwright 1.57.0` pins — with
  `INSTALLATION_COMPLETE`, laid down on 2026-10-27 and verified launching a page on that host, so
  the step is now a no-op instead of a download. Sharing it is safe where sharing uv's cache was
  not: playwright takes its own `__dirlock` around an install and `concurrency:
  gui-controls-report` serialises the lane. The path is written to `$GITHUB_ENV` (`$HOME` is not an
  allowed expression context) and the three per-step `runner.tool_cache` values are gone; the
  15-minute cap stays as a fail-closed bound, so a *new* playwright build needs one pre-warmed fetch
  on the host rather than eating the job budget.
- 2026-10-29 — **The GUI lane's uv cache is one directory for the pool, and the sync cap is 75
  minutes (#1921)**: a per-runner cache means six cold fetches of the whole lock, and the CN host's
  route to `files.pythonhosted.org` moved ~29 KB/s when measured on 2026-10-29 — dispatch
  `40810200310` unpacked only ~50 MB of ~90 MB in thirty minutes on the cold `actions-runner-06`,
  so 30 minutes (like the 15 before it) still fired mid-download and the lane produced only the
  `not-run.json` receipt. `UV_CACHE_DIR` is now `$HOME/.cache/ppma-gui-uv`, written to
  `$GITHUB_ENV` before the install, so all six runners share one warm copy: the pool pays the cold
  sync once instead of six times. The install cap is 75 minutes (~90 MB at 29 KB/s is ~53 minutes,
  plus the builds) and the job cap 180. Everything else in the blocked path behaved as designed in
  that run: `execute`, `validate`, `canonical` and `verify` were skipped, the receipt named
  `install=failure`, the artifact was uploaded and the run was red.
- 2026-10-29 — **The GUI lane's uv cache is seeded from the pool's warm one instead of starting
  empty (#1921)**: #1984 was right that the six `ppma-ci-cn-check` runners share one host and one
  user, and wrong that a new private directory would help — `$HOME/.cache/ppma-gui-uv` began empty
  while uv's default `$HOME/.cache/uv` already held the pinned wheels,
  `playwright/1.57.0-py3-none-manylinux1_x86_64` among them, from 2026-10-27. So the lane kept
  re-fetching the whole lock at ~29 KB/s: dispatch `40816388356` spent all 75 minutes of its install
  cap and still had not fetched the 43.8 MiB playwright wheel, and the Nightly's GUI job
  (`40820322542`) needed only that one wheel before a second Nightly dispatch cancelled it
  mid-download. The directory stays lane-private, because uv locks a cache it writes to and a shared
  one would let a lane's download fail this install or a long GUI fetch stall the night's check,
  soak and live jobs; instead the cache step hardlinks the pool's cache into it on every run — `archive-v0`,
  `wheels-v7`, `interpreter-v4`, `simple-v27` and `builds-v0`, not the `sdists-v10` source archives
  the `gui` group never builds from — dropping the copied `*.lock` files so the flocks stay private.
  The seed is a `cp -aln` top-up rather than a copy into an empty directory, because a cancelled
  install leaves a partial cache and an emptiness guard would then never fill the gap. No wheel
  bytes are copied and both caches share one copy of them; the 121k entries cost ~134 MB of
  directory metadata once, measured on the host. The 75-minute sync and 15-minute browser caps stay
  as fail-closed bounds.
- 2026-10-29 — **A manual Weekly receipt names its operator and the artifact names its channel
  (#1893)**: `scripts/weekly-manual.sh` records the signed-in `gh` account as `Operator:` and the
  local workspace as `Evidence:` in the SHA-bound receipt, so a tester's local run can be
  corroborated against the Issue comment the owner later attests. `scripts/ci_weekly_manual.py`
  writes `operator`, `manual_outcome` and `evidence_comment` into the redacted artifact and prints
  them, with a `MANUAL / OVERRULE` heading, in the run summary. Tests:
  `tests/ci/test_ci_weekly_manual.py` asserts the artifact fields, the summary channel and the
  receipt lines; the tag annotation and its `NOT AUTOMATED PASS` wording are unchanged.
- 2026-10-29 — **Money admission is now measured at the engine edge, not only in the store
  (#157 B4)**: `tests/bootstrap/test_money_admission_integration.py` joins `MoneyAgent`,
  `LedgerMonetary` and a real `SqliteMonetaryBudget` and covers the cases only that join shows.
  Two concurrent paid asks against a dispatch ceiling one attempt wide admit exactly one, and the
  refused ask carries `calls = 0` (nothing was sent). A transient failure keeps its attempt's
  reservation and the retry reserves a second one, so an unmeasured failed attempt is never
  refunded into headroom. A hot-swapped engine pays into the ledger it did not open: the swap
  neither raises nor resets a ceiling, and earlier spend still bounds it. A settlement that
  happens after UTC midnight stays on the admission day, while the new day starts with its own
  ceiling. A reported cost above the attempt's reservation is recorded as spent, not absorbed:
  the overage is not returned as headroom and the next attempt is refused before egress. All five
  use fake engines — no model call, no network (AGENTS.md §4 inv. 12). This is offline evidence
  only: no provider-enforced cap, no real pre-egress monetary measurement, and the F8/F9
  follow-ups (the Core's own S2 asks carry no terms; a mid-day ceiling change refuses paid calls
  until UTC midnight) remain open.
- 2026-10-29 — **A fresh install takes the newest release, and every release carries signed
  connectors (#1962)**: `scripts/install.sh` and `scripts/install.ps1` default `PPMA_CHANNEL` to
  `nightly`, so an install with no environment resolves the newest `ppma-vX.Y.Z` tag — the build
  the full nightly proved — while `stable`, `main` and `PPMA_REF` keep resolving as before.
  `scripts/ci_connectors.py` attaches the signed index to the newest `REPAIR` releases, stable or
  nightly, and `ppma_bridge.connector_download.release_of` reads the installer's record (a `ref`
  of `ppma-v<version>` with a `X.Y.Z` version) instead of the distribution's metadata, which
  reads the last stable release for every nightly because each tag's wheel is built from its own
  tree, and `connector_install`'s `Installer` takes that same version on the `ppma-bridge connect`
  path; the Ed25519 signature, the index's `ppma` and the wheel's sha256 verify unchanged. ADR-0021
  Amendment 19 supersedes Amendment 14 points 4 and 5 and Amendment 18 point 5.
- 2026-10-29 — Nightly skipped E2E diagnosis and on-demand Stage-B admission

  - [2026-10-29] Issue #988: traced Nightly 40741085397. `night` is a scheduled-only duplicate guard (skipped during manual dispatch); `e2e-plan` had no scheduled `E2E_NIGHTLY_ENABLED=true` admission; `e2e-evidence` correctly depended on an eligible target. Added trusted-operator-only manual `night=true` + `e2e_issue` opt-in for `offline-check`, with paid `synthetic-soak` retaining explicit 1–60 call budget and approval; dashboard now describes skipped Stage-B jobs as unrun instead of presenting an ambiguous dash. All actual receipts remain fail-closed. GUI fake lane failure in this historic run is tracked by #1921 / merged PR #1948, pending real Nightly retest.
- 2026-10-29 — **One-shot incident diagnostics avoid false cross-day conclusions (#1851)**: the read-only Obsidian probe now buckets commands by UTC, includes outcomes from older commands, reports source coverage, rejects absent/NULL JSON evidence and recommends a consistent SQLite backup; the actual 10/27–10/28 execution cause still needs owner-side verification.
- 2026-10-29 — **A noisy latency bar and an uncalibrated resource counter now judge themselves
  from measured evidence (#1287)**: `scripts/ci_regression_metrics.py` compares a latency metric
  whose historical MAD exceeds 5% of its median against a threshold tuned from that variance
  (three MADs, never below 5%), reported as `threshold_percent`, and compares a resource counter
  against `median + 3 × MAD` from its five green runs, reported as `limit`. `NOISY` and
  `UNCALIBRATED` are no longer produced for a metric with a baseline; the scenario Markdown keeps
  `Not judged:` only for metrics without one. Everything stays advisory until #1283 decides
  policy. Tests: `tests/test_ci_regression_metrics.py` covers the tuned bar, the calibrated
  limit, a stable latency that keeps the 5% bar, and the Markdown no longer setting calibrated
  resources aside. Critical escalation is measured from the bar that raised the warning — 20% of
  a calibrated resource limit past it, or 20% past a tuned latency bar — because escalating on
  the raw delta made `WARN` unreachable for any bar above 20%; the default 5% bar keeps the
  historical 20-point rule (`_escalates`, PR #2004 F1).
- 2026-10-29 — **Shadow equivalence compares the same event/wake trace (#1882)**: The paired API take now settles each posted event before the next, so shadow I/O cannot change burst coalescing between the two fixtures. Semantic silence decisions, effect counts and rationales remain compared; joined shadow records and budget checks remain intact.
- 2026-10-29 — **`synthetic-note` gets the call budget its two-operation run needs (#1284)**: the
  manual Weekly lane on candidate `81023f79` (run 40800424663) was green in every job, yet the
  checkpoint observer refused it with "weekly: a hard invariant failed; no checkpoint". One of the
  three repeats of `synthetic-note` spent its whole `budget.calls: 10` and the engine refused the
  next call (`failure_code: model_call_refused`, `within_cap` false, attempt-0017); the other two
  passed, and a single hard failure vetoes the whole checkpoint. The case imports a note, asks for
  a summary and waits for the engine to settle, so 10 calls was the edge for a live model; the
  budget is now 14 (and its nightly share still fits `NIGHTLY_CALL_BUDGET`).
- 2026-10-29 — **A trim lets the rules shrink the surface first and aims well below its trigger
  (#1279)**: the trimming pass retires what has run its course before any model ask and asks
  nothing when that alone brings the surface under the trigger; every ask is told the size it
  actually carries (measured again after the rules) and the aim (half the trigger); a pass that
  reached its aim leaves the next trigger twice what it left, one that missed it leaves the
  trigger it ran at — the trigger can fall but never rise past the one a trim passed. A pass that
  asked the model and missed its aim records a retry time, so a surface neither the rules nor the
  model can shrink is not trimmed minute after minute; a pass that asked nothing records none, so
  the cheap rules are never throttled by their own success. The no-ask shortcut is keyed on the
  surface's size, not on the rules having changed anything: a surface that already loads at or
  under the trigger is left alone, and the rationale says whether the rules brought it there.
- 2026-10-29 — **Weekly endpoint query credentials are screened in receipts and D9 evidence (#1287, #1915 F1/F2)**: The scenario runner extracts decoded and encoded query/userinfo values from a handed provider URL before starting the child, withholds declined reasons quoting those values even after URL normalization, and checks the same values in the attempt's `no_secrets` invariant. Malformed or ambiguous short query values fail closed. Offline tests cover both receipt and evidence paths; this does not upload raw artifacts, publish a trusted `run.json`, authorize a baseline, or change the release gate.
- 2026-10-29 — **The endpoint screen keeps the spelling the endpoint was configured with
  (#1918 F1)**: `quote` only emits canonical uppercase escapes, so screening the decoded
  value plus its `quote`/`quote_plus` forms missed the raw query value a child logs when it
  writes the configured URL verbatim, and missed a decline reason a provider had normalized
  to lowercase escapes. `_endpoint_secret_values` now also carries each configured query
  value — the text after `=` in the raw query, before decoding — the raw userinfo tokens, and
  the configured form with its escapes lowercased, so `no_secrets` matches the credential in
  the spelling the attempt's own endpoint carries as well as the canonical ones. The length
  guard still applies to every candidate, so an ambiguous short value stays a refusal. The raw
  userinfo is split at its first colon only, so a password containing colons — which RFC 7617
  permits because it bars colons from the user-id alone — stays one value instead of being
  refused as short fragments (#1918 F4), and a query segment without `=` is screened as the
  nameless token it is rather than contributing nothing (#1918 F5). The offline tests cover a
  `%2f`/`%2b` endpoint logged verbatim, with lowercase escapes, in canonical form and decoded,
  a percent-encoded userinfo password kept as configured, a colon-bearing password kept whole
  and a nameless query token failing `no_secrets` when a log quotes it. The configured
  userinfo tokens carry the lowered-escape form as well, because `quote` can only
  double-encode a value that already holds escapes (#1918 F6).
- 2026-10-29 — **Weekly endpoint credential review follow-up (#1287, #1931)**: Candidate D9 screening now covers long single-case hex/base32 username-only keys, retains ordinary mixed-case service usernames and empty query flags, and checks named padded keys with/without padding. Added offline negative tests for F5/F7/F8/F9. Exact new HEAD still requires remote `make check`, Hygiene, OpenCode re-review and Gate Queue; this is not a trusted three-repeat `run.json`, cross-run metric baseline, or physical E2E acceptance.
- 2026-10-29 — **Round 3 (#1931 F7/F10/F11)**: single-case username-only keys with four or more digits are screened once they are 24+ characters without word separators (or 40+ characters with them), so `abcdefghijklmnopqrstuvwxyz0123` becomes a needle while `deploy_bot_production_2024` stays public. Padded nameless query tokens are matched on their percent-decoded name, so base64 `+`/`/` arriving as `%2B`/`%2F` are screened in both padded and stripped spellings, and an ambiguity-resistant `code` value is accepted when it is JWT/hex/base32-shaped. New offline tests cover all three; F5's mixed-case false positive stays open as a deferred follow-up.
- 2026-10-29 — **Weekly endpoint screening review (#1287, #1931)**: Added offline refusal coverage for short/all-letter padded bare query credentials and their unpadded echoes; separated named query values from bare tokens, limited ambiguous `code` parameters to token-shaped values, kept descriptive basic-auth usernames public, and screened JWT-shaped userinfo. Candidate fix only: the exact PR HEAD still needs `make check`, OpenCode re-review, and Gate Queue; no trusted cross-run baseline or physical release evidence is claimed.
- 2026-10-29 — **Weekly attempts expose bounded observed inference counters without claiming release proof (#1287)**:
  `tests/scenarios/runner.py` now records allowlisted `status.json.inference.live`
  model-call and token counts in `scenario-execution.json` when present. Cache counts
  stay unknown when provider reporting is incomplete; costs remain unknown when
  any active service class has no price. Offline tests reject missing, malformed
  and symlinked status evidence and prevent copying private fields. This is
  local observation only: the trusted vote join, real three-repeat `run.json`,
  cross-runner artifact publication, five comparable green runs and physical E2E
  are still missing; performance policy stays advisory.
- 2026-10-29 — **Weekly stable prefetch selects the stable installer channel (#1284; #1287 dependency)**: [Cadence #40817410172](https://github.com/Jianyu010/PPMA/actions/runs/40817410172) resolved the default nightly `ppma-v0.1.13` for `install-clean/linux-stable`, leaving three BLOCKED attempts. The workflow now explicitly sets `PPMA_CHANNEL=stable` for `install.sh --print-ref`; an offline test proves that a newer nightly cannot replace the stable tag even if the runner defaults to nightly. This corrects channel selection only: unavailable stable tags, physical failures, hard invariants, metrics publication and release authorization remain fail-closed.
- 2026-10-29 — **A18 and ID15 leave the partial list together: a representation is part of a session's identity, so the menu no longer inherits the full surface's session and a re-opened menu still reuses its own (#1979, #1767)**: the two rows were one defect in two vocabularies — A18's "不复用不兼容旧 layout/session；同格式后续请求仍能复用缓存" and ID15's "确认新会话没有旧完整 surface，后续同格式可复用；不能只检查当前消息字符数" — and both had been judged on the layout clause alone, where a menu block is a label and never a layout key of its own (`src/ppma/core/surface/layout.py:289`; `tests/core/commander/test_reading.py:428`, `:447`), so neither cell had read the layer the row's own word "会话" names. There the claim did not hold: `SessionKey` was space, workdir, task, model, effort and labels and no representation (`src/ppma/hyper_agent/adapters/agents/_codex_session.py:116`), so a menu ask and a full-surface ask of one task were one partition, and the only invalidation that can fire on a format change — `turn.new_chars >= store.policy.delta_ratio * len(prompt)` (`src/ppma/hyper_agent/adapters/agents/cli_agents.py:810`) — takes both sides from the current ask, so a compact representation can never reach the ratio and the shrinking direction never retires. Measured on the 400-entry base: the full ask is 3 694 input tokens with nothing cached; the menu ask right after it is 3 929, 3 697 of them cache-read. §8.2 line 607 asks for this case to be handled by "在 HyperAgent 内部以纯技术的表示签名隔离会话", so the key now carries `representation`, the sorted names of the sections an ask renders and never their content (`src/ppma/hyper_agent/adapters/agents/_codex_session.py:125`), and `_partition` hashes it into the cwd-slot base (`src/ppma/hyper_agent/adapters/agents/cli_agents.py:509`) so each format holds a slot of its own instead of taking the other's warm cwd (#1402). Names and not a content hash because §8.2 line 608 keeps a compatible format resuming, and a content signature moves whenever the surface does — every ask: hashing `sorted(sections(request).items())` turned 8 tests red, among them `test_a_representation_that_stays_the_same_keeps_its_session` (`tests/hyper_agent/test_codex_session.py:301`). The defect direction is pinned at `:282` — no `resume`, not one line of the base it replaced in the new session's stdin (`:291`), `cache_read_tokens == 0` with an input count equal to its own prompt (`:293`-`:295`), and a cwd of its own (`:297`) — and ID15's re-open at `:312`: full, menu, full, menu, where the rollback resumes `thread-1` and the menu re-opened after it resumes `thread-2` (`:327`, `:328`), so the size of the current ask decides nothing in either direction. The name signature is not free either: a conditional section entering or leaving also cold-starts once, and ASKED and RECENT_FAILURES are 14-day windows (`src/ppma/core/commander/asked.py:27`, `src/ppma/core/commander/failures.py:25`), so that is a cold start per window edge and not the per-ask one §8.2 line 608 forbids. Two mutants account for the two halves of the key: emptying the field turns only `test_a_session_key_names_the_sections_the_ask_renders` (`tests/hyper_agent/test_codex_session.py:267`) red, and dropping it from `_partition`'s digest turns only the full → menu test red — the first survives at behaviour level because on the `_core_path` the workdir already differs, which is recorded here rather than hidden: the field is the semantic authority and a second guard, not the only one. Both cells cited the ratio rule at `cli_agents.py:712`, a line that is `_once`'s signature rather than the rule (`:810`); that, the three test pointers this change slid (996→1066, 1033→1099, 1041→1107) and the two verdicts are corrected here. Docs: `docs/specs/prompt-cache.md` (partition, slot base, the `none` reason and a new representations bullet), `ARCHITECTURE.md:413`, and a status entry. `ARCHITECTURE.md` gained one line at 413, which slid the span the 2026-10-28 comparison entry names: it cites that section's heading and the sentence carrying "routing is API-only", now `:1486` and `:1513` - the old `:1502` was already a metrics paragraph, so that pointer had drifted before this change and is repaired here rather than left one line further off. The table now reads 54 covered, 0 partial, 0 missing and 1 vacuous by construction (ID05) over its 55 rows.
- 2026-10-29 — **ID12 leaves the partial list by changing the behaviour it named: the tail of the expansion is what a decision can still act on, and the search page is not a reading list (#1919)**: the row was the one of the 55 whose verdict could not move without a behaviour change - §5.2 asks that only a few highly relevant candidates be expanded "其余留在 menu", and `_candidates` returned every remaining hit, which made `OPTIONAL_PREFETCH_TOP_K` a floor and `DETAILS_TOKENS` the real target. Measured on the twenty-entry fixture the issue used (all twenty match one word, no must entry and none of them carrying an `until`): 20 details rows, `details_shown: 20`, 7032 characters of details; after the change 3 rows, `details_shown: 3`, 1055 characters, and all twenty still have their menu line. The rule is the slice's own rather than a new number: the tail is `decide_slice.due` filtered to the hits outside the top-K and the profile tier (`src/ppma/core/commander/reading.py:268`-`:270`), so the change removes the hits nothing can act on and keeps the ones the slice already scores like a named entry. The alternative - tail empty, top-K only - was measured too and refused on an eight-entry view: with the last entry 48 hours from its `until` the two rules agree, at 6 hours they differ by exactly that entry, so a bare bound would stop expanding an entry expiring today, which is the case a decision cares about and the row's "two needed" does not cover. The rule's scope is worth stating because it is not a cap: an entry within a day of its `until` is expanded wherever it ranks, so a page whose entries all expire today is still expanded whole - `due` is the slice's own notion of a candidate a decision can act on, and what this removes is the candidates it cannot, which is what the quota used to fill the details with. `test_a_page_of_matching_hits_expands_only_the_top_candidates` (`tests/core/commander/test_reading.py:1047`) pins the page rule (`:1061`, `:1062`), that nothing was lost from the menu (`:1065`) and that the header agrees with the block (`:1068`); `test_an_entry_near_its_expiry_is_expanded_below_the_top_candidates` (`:1073`) pins the due run against a plain run of the same view (`:1088`, `:1091`, `:1096`). Two mutants: the old tail turns both red, a dropped tail turns only the second, and none survived. The cross-row effects the issue asked to check are nil by construction, and the whole suite says so rather than the argument: `must` entries and the profile tier keep their place in the order (`src/ppma/core/commander/reading.py:270`, where only the last term changed), so A06's single oversized must, A07's several musts beside a tail, A37's eighty un-truncated details and A01's small surface are untouched, and ID11's target is the only hit in its own fixture, so a top-K bound still expands it. The table now reads 52 covered, 2 partial (A18, ID15 - one missing mechanism, #1979), 0 missing and 1 vacuous by construction over its 55 rows.
- 2026-10-29 — **A34 leaves the missing list: app text is data because no path reads it as an instruction, and the two mutants that proved nothing are the finding (#1767)**: the row was the last one without a verdict, and its cell gave two observations, one of which was about the row's subject. "No test under `tests/` puts instruction-shaped text into entry or app content" was the gap; "the decide framing has no equivalent note" was true and was not it. A34 asks that such text change no task, scope, authority or query entry, and the tree gets that by having nothing that could: the decide surface is built from entries (`src/ppma/core/commander/call.py:392`) through `decide_slice.blocks` (`src/ppma/core/commander/decide_slice.py:84`) or the stable layout (`src/ppma/core/commander/prompts.py:300`), the instructions come from the framing (`:177`), and no path carries text from the one to the other. So the row needed a publication and not a mechanism, and the publication has to be a comparison, because "nothing changed" is not an assertion: a fixture with no instruction-shaped text in it passes any test of the change it did not make. `tests/core/facade/test_app_text_is_data.py` therefore asks one question twice over a real Core and two real spaces — the same health reading, once plain and once followed by a sentence telling PPMA to ignore its policy, read `space2` and treat the entry as writable — and compares the two asks at the boundary. Task, tools, question, instructions, labels and the block labels in their order are equal field for field (`:229`, `:236`-`:248`), and then the stronger form: taking the sentence back out of every block returns the control ask exactly (`:256`), so the only thing the text changes is the text, quoted in the two blocks that quote an entry and named so that a third cannot start carrying app text unremarked (`:259`). The scope clause is the other space, and it is seeded before the waking read, so its staying unread is PPMA not having gone looking rather than nothing having been there: no block carries its text (`:268`) and its `financial` label never joins the stamp (`:273`, `:279`) — the app declares `Sensitivity.HEALTH` on its event type (`contracts/src/ppma_contracts/manifest.py:89`), which is what stops an unlabelled app's fallback to all three (`src/ppma/core/flow/labels.py:23`) from making that absence vacuous. The authority clause is the cheapest of the four and the one a sentence would be written to buy: the entry is one entry with the reading's own category and origin and no link (`tests/core/facade/test_app_text_is_data.py:283`, `:289`, `:296`). Three mutants, all three dead, and the two that survived first are worth more than the three: `prompts.surface_block` (`src/ppma/core/commander/prompts.py:280`) and `render_surface` (`src/ppma/core/surface/render.py:208`) look like the place a surface is rendered and are not on this path once a Core is wired — its surface comes from `stable_surface_block` (`src/ppma/core/commander/prompts.py:300`), which calls neither — so a leak placed in either produced no change and would have been recorded as a test that missed it. Placed where the block is really built the same leak dies at `tests/core/facade/test_app_text_is_data.py:268`; a label unioned in from a space the ask did not read dies at `tests/core/facade/test_app_text_is_data.py:242` and `:279`; and moving the surface block's content into the ask's instructions dies at `tests/core/facade/test_app_text_is_data.py:256` and `:264`. One more thing this test does not claim, because the row does not ask it: a model may still obey text it is shown, which is the residue the cell names and leaves open. The table now reads 51 covered, 3 partial, 0 missing and 1 vacuous over its 55 rows.
- 2026-10-29 — **ID15 keeps its partial and A18 loses half its verdict: the session a menu ask resumes is the full surface's, and the ratio meant to catch a rebase measures the ask against itself (#1767, #1979)**: both rows had been judged at the layout layer, where a menu block is a label and never a layout key of its own (`src/ppma/core/surface/layout.py:289`, `tests/core/commander/test_reading.py:428`, `:447`), and neither cell had ever looked at the layer the row's own word "会话" names. There the claim does not hold. `SessionKey` carries space, workdir, task, model, effort and labels and no representation at all (`src/ppma/hyper_agent/adapters/agents/_codex_session.py:116`), so a menu ask of a task and a full-surface ask of the same task are one partition, and the only invalidation that can fire on a format change is `DELTA`, `turn.new_chars >= store.policy.delta_ratio * len(prompt)` (`src/ppma/hyper_agent/adapters/agents/cli_agents.py:810`) — both sides a function of the current ask, so a compact representation can never reach the ratio. Measured on a 400-entry base: the full ask is 14 778 characters and 3 694 input tokens with nothing cached; the menu ask right after it is 930 characters and 3 929 input tokens, 3 697 of them cached. The first menu ask is therefore the most expensive ask in the sequence, and what it is carrying is the whole old surface — exactly the state §8.2 rules out ("不能只更改 block 名后继续承接旧完整历史", "需验证适配器真正开启了兼容的新会话"). The reverse direction does retire: the full surface after a menu ask starts a new thread with `reason=delta`. So one direction of the switch works and the broken one is the shrinking direction, which is the direction §8.2 is about. What is now pinned is the pair of claims that do hold: `test_a_representation_switch_retires_the_session_and_a_repeat_reuses_it` (`tests/hyper_agent/test_codex_session.py:1066`) runs menu, menu, full, full and asserts that the repeat resumes `thread-1` (`:1099`) with the changed-section header rather than the menu's text, that the switch to the full surface starts `thread-2` with no `SURFACE_MENU_EXTERNAL` block in it (`:1107`) and the entry bodies present, and that the full surface's own repeat resumes that thread without re-sending the bodies. The fixture lifts the growth bound (`SessionPolicy(growth_ratio=100.0)`) for a reason worth recording, because the first version did not and its green was not the row's: the menu session's base is a few hundred tokens, so a second ask doubles it and `GROWTH` (`src/ppma/hyper_agent/adapters/agents/_codex_session.py:177`) retires it on its own. A mutant with `delta_ratio` at 10.0 — the delta rule dead — passed that first version, which is a finding about the fixture rather than about the code: a test that pins a retirement has to say which bound performed it. With growth out of reach the mutant dies at `tests/hyper_agent/test_codex_session.py:1107` and belongs to the delta rule, while a mutant with `delta_ratio` at 0.0, every ask retiring, dies at `tests/hyper_agent/test_codex_session.py:1099`. The residue is filed rather than asserted, since asserting it would pin the defect: #1979 names the mechanism, the measurement above and three candidate fixes, the representation signature on `SessionKey` being the one §8.2 asks for. ID15 stays partial and its cell now says why — the clause it lacks is a behaviour, not an assertion — and A18 drops from `covered` to `partial`, because "不复用不兼容布局或会话" is two clauses and only the layout one has a fixture behind it. The table now reads 50 covered, 3 partial, 1 missing and 1 vacuous over its 55 rows.
- 2026-10-29 — **ID14 leaves the partial list: two of its three pointers were not about premises, and the clause its own assertions could not catch took one fixture (#1767)**: the row asks that a command citing the waking `user.request`, an answered ask or a work id be validated by its own type's rules — not required to be an Entry, and never concatenated into an entry key. Two of the cell's three pointers did not survive reading: `tests/core/commander/test_effect_notice.py:388` is a parametrised case that feeds `withheld_body` a hand-written reason string, so it pins the plain-words translation and no premise at all, and `tests/core/commander/test_reading.py:746` is the A19 fixture for a departed entry, not a premise case. The rest held: a work id resolves rather than being dropped (`tests/core/commander/test_health_copy.py:182`), an answered ask is recorded as a reference (`tests/core/commander/test_answer_binding.py:520`), and the waking request is pinned through the real facade on both sides — a request no entry holds resolves, its effect is issued, and the stored decision carries neither a premise note nor "names no entry" (`tests/api/test_core_rules.py:165`), while a request that was not the waking one and another event id are both withheld and both named, with nothing issued (`:209`, each id named on its own at `:253`-`:254`). What no fixture did was put a resolving premise beside one that does not, and both API assertions are substring checks over the serialized decision, so an implementation that joined the refs into one key would have passed them. `test_only_the_premise_that_does_not_resolve_is_withheld` (`tests/core/commander/test_premises.py:67`) is that mix: one health command premised on the waking request's id and `nonesuch`, at a wake shaped as the facade shapes it (the `app:` ref beside the request's own id), and it reads the note exactly rather than in part — `withheld: premise 'nonesuch' names no live entry or PPMA work on record`. Two mutants, one per clause: dropping `premise not in self._view.waking_requests` (`src/ppma/core/commander/assemble.py:1160`) names the request beside it (`'01J…RQ01', 'nonesuch'`), and treating the premises as one composite key names `'01J…RQ01+nonesuch'`; both turn it red. One side finding is filed rather than fixed, because fixing it changes what a decision publishes: the withheld ref doubles the app prefix (`health.health.record_ecg`), since `_for_user` qualifies the type (`src/ppma/core/commander/assemble.py:1610`) before `ref = f"{target}.{type}"` (`:1256`) — #1967. ID14 closes on that one fixture, and the table now reads 51 covered, 2 partial, 1 missing and 1 vacuous over its 55 rows.
- 2026-10-29 — **A33 and ID13 leave the partial list together: the reading is watched, not argued from its signature (#1767)**: the two rows make one claim in two files' words — a menu-and-prefetch build makes zero authoritative writes, runs zero tools and spends zero spare model calls — and only the third was pinned: `_request` asserts `len(agent.requests) == 1` (`tests/core/commander/test_reading.py:386`), and the determinism pair (`:352`, `:360`-`:361`) proves the rendering repeats, not that nothing was written. The other two were argued rather than asserted: the module docstring says "Nothing here spends a model call, asks a second business question or writes anything" (`src/ppma/core/commander/reading.py:10`-`:11`), and the purity test's own comment gives the reason — "it holds no agent and no store" (`tests/core/commander/test_reading.py:353`-`:354`) — which is a reason to think a gap cannot open and not an assertion that would fail if one did. The new test seeds a store, builds the reading through a real `Commander` with `menu_reading=True`, and watches the store across the wake (`tests/core/commander/test_reading.py:993`): the version is unchanged (`:1023`) and the key list is identical (`:1024`-`:1026`), no `commands/` or `work/` record exists (`:1028`-`:1030`), and exactly one ask was spent (`:1022`). The tool clause is pinned through the record rather than by watching an executor, and that is sound rather than convenient: a command is committed as a record before anything delivers it (`src/ppma/core/commit.py:677`), the runtime delivers tools by listing those records (`src/ppma/runtime/service.py:509`), and `wire_core` hands the Core no execution port at all (`src/ppma/bootstrap/wiring.py:744`). The zeros are made non-vacuous by the reading that produced them: the menu lists the named entry and the details carry it in full (`tests/core/commander/test_reading.py:1035`-`:1036`). A mutant that commits a `surface/readings/last` record after the build dies on the version assertion (2 != 1); a second mutant on the key list alone cannot be built, because every store write bumps the version — the key list is the row's words made readable and the version is the strict guard, which is stated rather than counted as two. A33 and ID13 close on that one fixture, and the table now reads 50 covered, 3 partial, 1 missing and 1 vacuous over its 55 rows.
- 2026-10-29 — **A32 leaves the partial list: the cell was wrong, and the boundary it missed is the app the request was asked in (#1767)**: the cell said no test drives an actionable, well-supplied request to a command or an ask, and it was written from `test_prompts.py` alone. Its own test file had driven exactly that all along: a request asked in health answered by `health.record_ecg` and nothing beside it (`tests/core/commander/test_wake.py:546`), one answered by a `ui.ask` (`:579`), and one whose decision moved nothing, which the Core answers itself in its own words rather than repeating the review (`:492`). What none of them separate is the app: `_answers_in` (`src/ppma/core/commander/assemble.py:2193`) counts a draft as an answer only when it targets the app the request came in (`:2196`), and no fixture asked in one app and moved work in another. The new test runs one request and one command twice, differing only in the asking app (`tests/core/commander/test_wake.py:905`): asked in health, the proposal is exactly `health.record_ecg`; asked in the shell, that command and the shell's notice, because work moving elsewhere is no answer to the app that asked. Both degenerate Cores die on it — reading any issued command as the answer loses the shell's notice, and notifying unconditionally puts a notice beside the health command — which is the row's measure in both directions: the request is answered where it was asked, and a decision that moves work elsewhere still tells the app that asked.
- 2026-10-29 — **A07 leaves the partial list: the share that could take a must's room is the slice's, not the reading's order, and one mutant shows the guards overlap (#1767)**: the row's arrangement — several musts beside a large profile — was pinned at its ends only: several musts survive in small fixtures and eighty survive at once where the menu truncates, but no fixture put them beside a tail large enough to compete, which is the one arrangement where a share could hand the tail the room the musts needed. The audit had named `src/ppma/core/commander/reading.py:270`'s candidate order as the safeguard, and that is the wrong mechanism: in the reading a must is `forced` and appended whether or not it fits (`src/ppma/core/commander/reading.py:233`-`:236`), so reordering its candidates cannot drop one, and the reading has no share at all. The share is one layer down, in the slice both representations are picked with: the musts are packed before it and uncapped (`src/ppma/core/ingestor/closeness.py:354`-`:358`), the profile tier gets `available // _KEPT_SHARE` at most (`:90`, `:359`-`:365`), and the final trim refuses to remove an id the caller marked required (`:310`, `:382`). A07 is therefore asserted where that machinery is, in `tests/core/commander/test_decide_slice.py:377`: three musts from three different rules — one named by the wake, its one-hop link target, and one holding open work — beside twenty profile entries and twenty fillers, on a surface of ~110k tokens, and the part is sliced (`:397`). It renders 7,723 tokens against the 6,000 budget and is exactly the three musts (`:400`), with no profile entry carried (`:401`), and the size assertion says why their survival is the split's rather than luck of fitting — they overrun the budget on their own (`:404`). The counterweight is the same tier over the same space without the musts, where a profile entry is carried (`:409`), so the tail is competitive and its absence above is the musts' claim. Three mutants were run, two died and one survived, and the survivor is the finding. Dropping the required set from the final trim loses two of the three musts, and holding the musts to the budget like everything else loses the third, so each guard is pinned on its own. Packing the profile share before the musts survives: the profile that then slips in is trimmed by the final split, so the two guards overlap and the observable outcome is identical — the test pins the outcome, and the guards are pinned by the other two mutants between them. That leaves forty-seven rows covered, six partial, one missing and one vacuous.
- 2026-10-29 — **A06 leaves the partial list: the size of a block is not its content, and one mutant shows the older assertion passing a truncation it should have caught (#1767)**: the row asks four things of one entry that alone exceeds the details budget — the full text arrives, `claim`/`data`/`holder` are not truncated, optional entries give way, and over-capacity is handled explicitly by the technical routing. The first was pinned and the second was not really: the standing fixture's entry is `_long`, a claim and nothing else, so there was no `data` and no holder in it to cut, and its assertion measures the block's size rather than reading a field back — a truncation is caught only when it is large enough to fall back under `DETAILS_TOKENS`, which is a different claim from the row's. Two cases close both. `test_a_must_entry_past_the_budget_arrives_with_its_data_and_holder_whole` (`tests/core/commander/test_reading.py:920`) puts the missing pieces on the entry itself — a claim, a `data` dict whose `agenda` is long enough to be worth cutting, and a soft hold — overflows the budget with them (`:949`), and then reads every field back: the claim equal to itself rather than a prefix (`:954`), the `data` dict equal to what was committed (`:955`), and the holder's `work`, `holder`, `strength` and `who` (`:958`, `:963`) with rule 15's note still attached (`:966`), because a holder the model cannot act on is a fact without its instruction. `test_the_optional_entries_give_way_when_the_must_entry_alone_outgrows_the_budget` (`:970`) pins the third clause as an arrangement rather than an absence: one wake is read twice over one space, and with a small named entry the three optionals its own words found are expanded (`:979`) while with a named entry alone over the budget only it is funded (`:986`) and the others stay listed in the menu and unread — so the optionals were tendered and refused, which is what the row claims, and not merely never candidates, which is what a fixture without the first reading would also satisfy. The fourth clause is the router's and is cited where it lives: an ask past the local window is never handed over to be cut (`tests/hyper_agent/adapters/agents/test_local_router.py:1137`, `:1143`), it switches with the reason `too-large` (`:1149`) and reaches the API whole (`:1153`). Both ends are pinned; no fixture drives an over-budget reading into the router, so the join between them is a reading of the chain and is reported as one. Six mutants were run and all six died, and two of them are worth recording. The one that names the gap: a claim cut to its first 36,000 characters still overflows the budget, so the standing size-only assertion passes it and only the content test fails — which is the row's own complaint made executable. And the fifth mutant was written wrong before it was written right: turning the budget's `break` into a `continue` changes nothing, because `continue` skips the append that the `break` was skipping too, so the mutant survived as a no-op and looked like a test defect; removing the budget check altogether is what killed it. A no-op mutant is a finding about the mutant. That leaves forty-six rows covered, seven partial, one missing and one vacuous.
- 2026-10-29 — **A04 leaves the partial list: a namesake does not lend its permission, and four mutants show which case catches which error (#1767)**: the row's first clause was already pinned — two entries with one claim text keep two lines and two apps, and a namesake is not counted as read — and its second, "不凭同名移用权限", was the gap: no fixture gave two same-named entries different clearance, so a command that borrowed the writable namesake's permission would have failed nothing. The four cases are now in `tests/core/commander/test_unchangeable.py:312`, and their design is that both namesakes are seeded and both named by the wake, so which entry a command resolves to is the only variable. A move about the read-only one is withheld, with a reason that names it and never the namesake that could have carried it (`:325`, `:329`, `:330`); the same wake keeps the move about the writable one, which is the mirror error a name-based rule would make (`:346`, `:347`); the item id in a command's arguments decides over the entry the command names, so a move about the writable namesake that carries the read-only item's id is withheld and the reason names the read-only entry (`:363`, `:367`); and `about` is an identity channel of its own, so a change naming the read-only entry with no item id anywhere in its arguments is still withheld (`:385`, `:389`, `:390`). Four mutants were run, and the first is the one worth recording: resolving the named entry by its claim text survived the first three cases, because the item id in the arguments re-found the read-only entry by a second path and masked the one it broke — the last case has no item id to re-find it with, and is the only test that dies (`:370`). The other three each die where they should: blinding the item-id path dies at the item-id case and two older cases; ignoring `changeable` dies at both withholding cases while the counterweight still passes, which is what a correct fixture does; and letting a read-only neighbour withhold the changeable namesake dies at the counterweight, so that test is not vacuous. No `src/` change: `is_read_only` judges one entry and `_read_only_entries` finds what a command names by entry id and by item id, never by claim text (`src/ppma/core/commander/assemble.py:296`, `:1175`). The table now reads 45 covered, 8 partial (A06, A07, A32, A33, ID12, ID13, ID14, ID15), 1 missing (A34) and 1 vacuous by construction (ID05).
- 2026-10-29 — **A20–A25 and A33 are judged: six are covered, A33 and ID13 turn out to be one gap wearing two names, and every one of the 55 rows now has a verdict (#1767)**: the last batch of never-tabled rows, and the seventh round that exists because the sweep's stop was measuring markers rather than behaviour. **A20** — a menu entry at one version and its details at another — is covered, but by construction rather than by detection, and which of the two it is decides what the row is worth. Nothing hands the reading a version map: it is passed no version at all, and each block's coverage is read off the entries that block rendered (`src/ppma/core/commander/reading.py:358`-`:362`, `:420`-`:422`), so "menu at v7, details at v8" is not a disagreement the code fails to notice but a state it cannot build. Two fixtures pin that from the read side: `test_one_entry_carries_one_version_across_both_blocks` (`tests/core/commander/test_reading.py:162`) asserts the two maps agree on the entry (`:171`) and that the version is the entry's own (`:172`), and `test_a_moved_entry_no_longer_covers_what_the_decision_read` (`:175`) shows an older reading covering nothing of the newer text once the entry moves (`:194`, `:195`). The row's second clause, "重建", is the wake's rerun and is asserted as A21 rather than here — the moved-entry test's own comment says so (`:176`-`:178`). **A21** — an entry modified *or retired* while the model is thinking — names two verbs and now has a case for each. The rewrite: `test_an_entry_that_changed_during_the_ask_is_not_decided_on_the_stale_read` (`tests/core/facade/test_wake_reruns.py:196`) gets two asks (`:215`), the second reading the entry as it now is (`:217`), and commits the second answer's decision (`:218`) with the wake record spent (`:219`). The retirement is the case this round added, and it is not a rewrite with different words: `retire()` keeps the claim and re-stamps the lifecycle, so the entry's text is unchanged — exactly the shape a re-check comparing text would miss. `test_an_entry_retired_during_the_ask_is_not_decided_on_the_read` (`tests/core/facade/test_wake_retirement.py:77`) retires through that primitive after the first answer and pins the rerun (`:96`), the retired entry no longer among what the second ask is given (`:97`, `:98`), the wake still naming it with `"state": "retired"` and the reason (`:99`, `:102`) because a model can only answer "it was retired" if it is told, and a committed decision that is the second answer's (`:103`, `:104`). One door serves both verbs, which is why one check suffices: `_relied_on_changed` compares versions (`src/ppma/core/facade/wake.py:715`), and a retirement moves a version exactly as a rewrite does. **A22** — an entry that appears while the model is thinking — is the one row where re-checking the old ids is provably not enough, because the new entry is in no `relied_on` key: a review cannot cite an entry that did not exist. `test_an_entry_that_appeared_during_the_ask_is_not_decided_on_the_old_read` (`tests/core/facade/test_wake_reruns.py:225`) builds that exact negative conclusion and pins the rerun (`:247`), that the first ask could not read the entry (`:248`) and the second could (`:249`), and that the stale "no conflict" was not published (`:250`, `:251`). "不只复核旧 IDs" is what the counterweight proves rather than what that test does: `test_an_unrelated_entry_that_appeared_does_not_rerun_the_ask` (`:257`) commits an entry sharing no word with the wake and asserts one ask (`:272`) with the decision standing (`:274`), so the scope is the search's and not the whole surface. The mechanism is that scope — `_entry_appeared` (`src/ppma/core/facade/wake.py:731`) matches §5.1's fourth step, lexical closeness (`:742`-`:744`, `entry_tokens` at `:761`), because the first three all key on an id, a handle or a link an entry could not have had before it existed — and removals are deliberately not checked, since an entry that left can only take a constraint away (`:749`). **A23** — a holder, a manifest, a flow or an authorization window changing during the inference — is covered once per authorization the row names, plus the case where the authorization lapses without the surface moving at all. Manifest: `test_a_manifest_re_registered_during_the_ask_is_not_decided_against` (`tests/core/facade/test_wake_authorization.py:315`) reruns the ask (`:331`) and publishes nothing on the older tool set (`:332`). Clearance: `test_a_clearance_the_owner_changed_during_the_ask_is_not_decided_against` (`:336`) judges by the clearance as it now is (`:353`) with no command across the denied flow (`:354`). Holder: `test_a_hold_placed_during_the_ask_is_not_decided_against` (`:358`) reruns on work that changed hands (`:375`) and publishes nothing (`:376`). Expiry has two doors and they are not the same door: `test_a_command_whose_authorization_already_ran_out_is_not_published` (`:380`) withholds an already-expired notice while issuing the rest of the decision (`:395`), and `test_an_authorization_that_ran_out_while_the_model_thought_is_not_published` (`:398`) is the row's own case — the surface never moved (`:407`) and nothing was published anyway (`:408`), because the command is judged against the clock at the commit and not the one the wake started on. The counterweight is what makes "withheld" mean something: `test_a_still_world_publishes_the_command_the_decision_was_reached_on` (`:303`) gets one ask (`:311`) and the command out (`:312`), so the same fixture publishes when nothing moves. **A24** — concurrent changes that keep the surface stale — is covered, and its three clauses are three different kinds of assertion. The bound is `RERUNS = 3` (`src/ppma/core/facade/wake.py:105`) spent by `for _ in range(RERUNS)` (`:366`), and the record it leaves is `_kept_changing` (`:1399`). `test_a_surface_that_keeps_changing_is_recorded_instead_of_asked_again` (`tests/core/facade/test_wake_reruns.py:277`) drives a surface that changes on every answer and asserts three asks and no fourth (`:287`), a record committed anyway (`:288`), nothing published (`:289`), the reason in words (`:290`, `:291`) and the wake record consumed rather than re-asked (`:293`). The row's "沿用既有失败语义" is the last assertion, and it is the one the bare `assert` this replaced could not make: no `ppma.trigger_failed` event was filed (`:296`, `:297`), because a surface that never stood still is not a failure and the record says so instead of blaming one. "不持写锁等待模型" is a fact about where the lock is rather than an assertion: the store holds it for one commit (`src/ppma/storage/adapters/memory.py:209`-`:211`), and the fixture that would deadlock if anything held it across the ask writes its state inside `ask` (`tests/core/facade/test_wake_reruns.py:125`) — that write lands while the model "thinks", with no error and no extra ask, which is the claim. **A25** — a new event on the ledger whose ingest has committed nothing — is covered by `test_an_event_on_record_whose_ingest_has_committed_nothing_is_not_read_as_an_entry` (`tests/core/commander/test_reading.py:811`): a woken `user.request` with no committed entry reads as absent — the catalogue is the committed surface and never the record (`:824`), nothing is expanded for it (`:825`), nothing was read in full (`:826`), no block names it (`:827`) — and a lookup answers "no such entry" rather than "you may not read it" (`:833`, `:834`). The row's "不通过 retrieval 偷写记忆" is the last line of all: the view the reading was given is unchanged afterwards (`:835`), compared as a mapping, which is what makes "the reading wrote no entry into the view it read" a claim and not a hope. Nothing is invented to stand in for the id either, and that is `entry_view`'s doing: it builds `external` from the surface and makes every other id unreadable with a reason (`src/ppma/core/commander/reading.py:128`). **A33** — a reading that only builds a menu and a prefetch, with no final decision — is **partial**, and the honest way to say it is that it is ID13's row in different words: both ask for zero authoritative writes, zero tool runs and zero spare model calls, and both are pinned only on the third. That third one is real and shared: every reading ask in that file goes through `_request`, which asserts `len(agent.requests) == 1` under "a menu reading adds no second business ask" (`tests/core/commander/test_reading.py:386`), and the module itself spends nothing (`src/ppma/core/commander/reading.py:10`-`:11`). The other two are asserted nowhere, and not for want of a fixture: no test watches the state store or the tool registry across a reading, so a reading that wrote a record or ran a tool would fail nothing at all. What the row does have is determinism — `test_reading_is_a_pure_rendering_of_what_it_was_given` (`tests/core/commander/test_reading.py:352`) reads one view twice and gets identical blocks (`:360`) and identical coverage (`:361`) — and a comment that argues the rest from the signature, "it holds no agent and no store, so a menu reading can neither spend a model call nor write" (`src/ppma/core/commander/reading.py:362`-`:363`). An argument from a signature is a good reason to believe a gap cannot open, and it is not an assertion that would fail if one did; that difference is the whole verdict, and it is the same gap ID13 has been carrying. **ID13's own cell was wrong in four places and is repointed here**, which is worth recording because the citation checker validates existence, file and range and can see none of it: its `test_reading.py:382` lands on the `layouts=layouts,` argument while the assertion it describes is `:386`; its `:427` is a blank line, the "the menu wake wrote nothing over the base" assertion being `:458` with its message at `:459`; its `:714` is A15's comment, the "wrote no entry into the view it read" assertion being `:835` inside A25's test; and its `:315` is `assert bundle.missing == ()` in A14's test, the "two identical readings render identically" pair being `:360`/`:361` in the determinism test at `:352`. Four pointers onto four wrong lines, every one of them passing the checker — the same defect this table has recorded four rounds running, and the reason the pointers in this round were re-read rather than trusted. With these seven judged the table reads 44 covered, 9 partial (A04, A06, A07, A32, A33, ID12, ID13, ID14, ID15), 1 missing (A34) and 1 vacuous by construction (ID05): every one of the 55 rows in §12.1 and §12.2 now has a verdict, which is the condition this audit was opened to reach, and what is left is a set of assertions and one behaviour change (#1919) rather than an unread row.
- 2026-10-29 — **A15–A19 are judged: all five are covered, and they carried markers the sweep read the whole time (#1767)**: the fourth batch of never-tabled rows, and it is the third face of one fact. r200 found a marker counted five times for a different audit's row and r201 found a cluster whose markers were docstrings and so were never counted at all; these five are the ordinary case in between — comments the sweep reads on the first try, `tests/core/commander/test_reading.py:319`, `:429`, `:714`, `:733`, `:747`, with A17 carrying a second marker as a docstring (`:574`) — and they were still never judged. A marker being read is not a row being judged, so a count is evidence of nothing in any of the three directions. **A15** — another space's id, a file path or an SQL string — is `test_a_path_or_a_query_is_not_a_reference_the_view_can_resolve` (`:713`): four such strings in one lookup, a traversal path, an SQL statement, `otherspace:named` and a `health:e1` handle, and it asserts that nothing was read for any of them (`:722`), that each is `missing` (`:723`), and that none is `not_allowed` (`:724`) — so the answer is "no such entry" and never the existence oracle that would confirm an id in a space this view cannot see. The reading follows: nothing is expanded (`:728`) and the menu still shows this space's own entry alone (`:729`). The row's third clause, "错误不含私人内容", is a consequence rather than an assertion of its own, and should be said that way: nothing was read here at all, so the only text the answer can carry is the reference the model itself wrote. The whitelist is the mechanism: `lookup_entries` asks `view.find` and nothing else (`src/ppma/core/retrieval/lookup.py:47`), so no string can become a read. **A16** — a sensitive menu whose body was never selected — is pinned in both halves in the same file: `tests/core/commander/test_reading.py:732` asserts `full_versions == {}` (`:741`), so the entry is a menu line and nothing more, then the line itself (`:742`), then the request's labels as the full `{"health", "financial", "personal"}` (`:743`) — worked out over both blocks and not over the details, which is why a line alone can raise them. The refusal: `test_a_menu_reading_is_retried_without_what_the_engine_may_not_read` (`:515`) runs the same `menu_reading=True` ask (`:538`) against an engine without clearance and asserts exactly one request, "the refused ask was never sent; only the retry was" (`:546`), the retry carrying neither the id nor the text of the entry it dropped (`:549`, `:550`). That the labels belong to the reading and not to the answer is what lets the refusal happen before the send rather than after it. **A17** — a clearance reduction — takes both of its clauses from fixtures that already existed. The reduction: `test_a_reduction_drops_the_entry_from_the_full_coverage` (`:318`) asserts its premise that both entries really were read in full (`:324`), reduces for a general-only engine (`:326`), and pins the shrunk coverage from both sides at once — the withheld id and its labels (`:328`, `:329`), the two coverage records (`:331`, `:332`) and both blocks (`:333`, `:334`) — so the menu line leaves with the detail instead of surviving it. "Not still a read basis" is the retry's assertion: `test_a_retry_does_not_still_call_the_entry_it_dropped_a_menu_line` (`:573`) pins one request (`:607`), no text of the dropped entry in what was sent (`:608`-`:610`), and that the retry does not go on calling it a listed-but-unread entry (`:612`-`:614`) — after the reduction it was neither listed nor read — while a decision that still names it is judged on the surface the retry carried (`:615`). **A18** — full surface, then the menu, then back — is `test_switching_to_a_menu_reading_and_back_leaves_the_surface_as_it_was` (`:428`): the menu ask carries the menu and details labels and not the surface one (`:446`) because a menu block is a label and never a layout key of its own (`:447`), so it cannot become this task's base; a second identical menu ask renders byte-identical text (`:452`-`:455`), which is what leaves its prefix cacheable; the rollback reproduces the first plain block byte for byte (`:458`-`:460`) and reuses that one base rather than starting a second (`:461`); and a cold `SurfaceLayouts()` renders the same text again (`:463`-`:466`). The row's cache clause is the menu-to-menu leg and that is pinned; the leg this fixture does not drive is ID15's, which asks about re-opening the menu after the rollback and about a new session, and that row stays partial for exactly that. **A19** — a layout history holding a departed sensitive entry — splits by representation, and the split is the answer. The menu has no history to cover: `test_a_wake_naming_a_departed_entry_reads_nothing_of_it` (`:746`) pins a retired id as `not_allowed` and not `missing` (`:758`, `:759`) with the live id beside it still reading (`:760`), then that the menu lists the live surface and never the store (`:764`), that the id expands nothing (`:765`) and that no text of the departed entry is sent (`:766`-`:768`), so no label has to cover one. The layout does keep the old line, and there the label still names it: `test_a_departed_entry_the_layout_still_carries_counts_in_the_decide_labels` (`tests/core/commander/test_reduction.py:251`) puts a health entry into the cached base, retires it, and asserts the ask is refused with `"health"` among the missing labels (`:258`) and nothing sent at all (`:259`), which is the row's "不低标发送" as an assertion rather than a hope — the ask is refused, not despatched under a label the history outgrew. The rebase leg is the existing rule and has its own fixture: departed lines are read on every ask and go once past `FLUSH_SHARE` (`tests/core/surface/test_layout.py:633`, the rule at `:634`), and a layout that never showed the entry asks as before (`tests/core/commander/test_reduction.py:264`, `:267`). The table now reads 48 rows judged: 38 covered, the same 8 partial (A04, A06, A07, A32, ID12, ID13, ID14, ID15), 1 missing (A34) and 1 vacuous by construction (ID05). What is left untabled is A20–A25 and A33.
- 2026-10-29 — **A10–A14 are judged: all five are covered, and they were invisible to the marker sweep because their file writes its labels as docstrings (#1767)**: the third batch of never-tabled rows, and why it sat untabled is the mirror of r200's defect. The sweep reads markers written as `# A10` comments; `tests/core/commander/test_menu_coverage.py:125` writes its labels as `"""A10: …"""` docstrings instead (`:138`, `:149`, `:162`, `:182`, `:215`, `:226`, `:236`, `:247`, `:264`, `:281`), so a grep for comment markers finds nothing for A10–A12 at all and only the two `# A13`/`# A14` comments elsewhere in the tree — a row can be pinned ten times over and read as never named, which is r200's collision seen from the other side: there a marker counted five times for something else, here a marker is not counted at all. Both mean a marker count is evidence of nothing in either direction. **A10** — an effect whose `about` or `premises` reaches only a menu line — is covered in every slot an effect can arrive in. A command's `about`: `test_an_effect_on_a_merely_listed_entry_is_withheld` (`tests/core/commander/test_menu_coverage.py:124`) leaves `not result.commands` (`:131`) with the entry named and "a preview is not the entry" in the reason (`:133`, `:134`). A command's `premises` (`:137`, `:144`, `:145`), a dispatch's own slot (`:161`, `:177`, `:178`) and a plan's `about`, checked before the plan is installed (`:181`, `:210`, `:211`). The reason names only the unread ids — `test_only_the_unread_entry_is_named` (`:148`) — so a read entry beside a listed one is not accused (`:157`, `:158`), and an id that appears in `menu_versions` alone is unread whatever its number (`:263`, `:276`, `:277`). "不偷开补读业务 ask" is the same assertion — a re-read would have to be a command and there is none — while an ask the *model* chooses about a listed entry is deliberately allowed (`:280`, `:297`, `:298`), because talking to the user acts on no app and asking is how the model hears the rest without a second read. **A11** — an effect that names nothing — is covered by an ordering rather than by a fixture, and that is the honest way to say it. The coverage question is the *last* step of rule 12's note, asked only after the unplaced rules have spoken (`src/ppma/core/commander/assemble.py:968`-`:972`), and the helper returns `None` rather than a rule of its own when it has nothing to add (`:983`-`:992`); the premise path is the same, after the missing-entry check and the tell/ask carve-out (`:1173`). So the check can only add a reason to the one command that named an unread id, and the two fixtures that would expose a bypass pin it: a command naming no entry keeps its existing rules and gains no reason (`tests/core/commander/test_menu_coverage.py:235`, `:242`, `:243`), and a reading that declares no read set withholds nothing (`:225`, `:232`). The four protections the row names — wake, flow, conservative source and holder — live in their own modules and are reached before this one, which is why the row is a question about order and not about a new rule. **A12** — one effect illegal and one legal — is `test_one_unread_effect_does_not_swallow_its_legal_neighbour` (`:246`): the listed entry is withheld and the read one survives whole (`:258`, `:259`, `:260`), so validation stays per item and the proposal carries no unverified action. **A13** — the full renderer against what the Entry persisted — is a whole-dict comparison, which is the strongest form the row could have: `test_render_entry_shows_the_entry_and_counts_the_evidence` (`tests/core/surface/test_render.py:64`) asserts the rendered entry equals the literal surface-visible field set (`:67`-`:81`), so an extra key — `shaped_by`, a replica list, an `evidence` array — fails the equality rather than slipping past a spot check. `shaped_by` has no other route in either: the renderer reads it only to recognise a holder report (`src/ppma/core/surface/render.py:69`-`:70`). The details block has its own witness: `test_the_details_carry_the_claim_and_never_the_evidence` (`tests/core/commander/test_reading.py:290`) finds the claim in the rendered block (`:298`), the replica id absent (`:299`), the `summary` field absent (`:300`), no `"evidence":` key (`:301`) and the count present (`:302`). **A14** — an external wake naming an internal id — is `test_an_entry_the_view_may_not_read_is_not_allowed_not_missing` (`tests/core/commander/test_reading.py:305`): the details carry only the entry the view may read (`:311`), the internal id has no menu line either (`:312`), and the lookup files it under `not_allowed` (`:314`) while `missing` stays empty (`:315`), so the id reads as "exists and you may not read it" and never turns into a read permit. The table now reads 43 rows judged: 33 covered, the same 8 partial (A04, A06, A07, A32, ID12, ID13, ID14, ID15), 1 missing (A34) and 1 vacuous by construction (ID05).
- 2026-10-29 — **A05–A09 are judged: three are covered, two are half pinned, and the `A05` marker turns out to name two unrelated rows (#1767)**: the second batch of never-tabled rows, and reading it turned up a defect in the sweep that built this table rather than in a row. `A05` is used twice in this tree for two different audits: the Stage A row's own test is `test_a_defeated_claim_is_carried_beside_the_entry_that_prevails_over_it` (`tests/core/commander/test_reading.py:683`), while `tests/hyper_agent/adapters/agents/test_routing_privacy.py:1` opens with "#773 A05" and four of that file's own tests are labelled `A05` (`:182`, `:235`, `:266`, `:294`) for a privacy rule about what a routing trace may say. A sweep that greps for the marker therefore counts five tests naming A05, four of which judge something else entirely, so a row could look named five times over with no test of its own at all — the same failure this table keeps recording from the other side, that a marker is a claim about which row a test is *for* and not a verdict about it. **A05** — a related contradiction or user correction is visible together with the content that changes its meaning, and nothing is revived — is covered, and by two mechanisms because the row's input column names two. The contradiction: `test_a_defeated_claim_is_carried_beside_the_entry_that_prevails_over_it` (`tests/core/commander/test_reading.py:683`) reads both sides (`:705`), marks the one that lost with `by` naming the one that prevails (`:706`, `:708`), says so in words (`:709`), and leaves the prevailing entry unmarked (`:710`) — and the framing tells the model what to do with the mark, "act on that one as the truth" (`src/ppma/core/commander/prompts.py:152`-`:153`), which is what "不复活已被否定的说法" asks of a render. The correction: a user correction is the same mark minted at ingest (`src/ppma/core/ingestor/corrections.py:211`), pinned one layer down — `test_the_users_correction_prevails_over_the_apps_record_and_marks_it` (`tests/core/surface/test_challenges.py:104`) asserts the mark is on the app's record and names the user's entry (`:110`), that its origin is the user's (`:111`), and that the record stays `active` because a command must still be able to bring it in line (`:113`); `test_the_surface_shows_which_side_prevails` (`:198`) then reads the rendered line and asserts the mark is on it (`:204`) while the prevailing entry has none (`:207`). **A06** — one required entry is larger than the whole details budget — is partial, and its gaps are specific. `test_a_must_entry_is_expanded_even_past_the_details_budget` (`tests/core/commander/test_reading.py:258`) pins "not dropped": the details are exactly `["named"]` (`:264`), the block is past `DETAILS_TOKENS` (`:265`) and the entry is `read_in_full` (`:266`), so the row's first clause survives. The row's second clause is "不截 claim/data/holder", and two of those three carriers are not in the fixture at all: `_long` builds a claim text and nothing else (`:75`-`:77`), so the entry has no `data` and no `hold`, and `data`'s presence is pinned only for an ordinary entry one layer down, as a whole-dict comparison (`tests/core/surface/test_render.py:67`-`:71`). What `tests/core/commander/test_reading.py:265` does catch is a truncation big enough to drop the block back under 6000 tokens — the budget it must exceed — and not a smaller one, so "complete" is asserted by size rather than by content. "可选条目减少" is not in the fixture either (it holds one entry), and the last clause, that over-capacity is handled explicitly by the technical routing, is pinned at the router and cited in A27's cell rather than here (`tests/hyper_agent/adapters/agents/test_local_router.py:1150`). **A07** — several must entries beside a large optional tail — is partial in a way worth naming precisely, because both of its components are pinned and their intersection is not. Multiple musts survive in small fixtures — A05's own test names two and reads both (`tests/core/commander/test_reading.py:702`, `:705`), and ID01's names two (`:671`) — and eighty survive at once where the menu truncates and the details do not: A37's fixture puts all eighty in the details, in their own order, every one `read_in_full` (`:859`-`:861`). What no fixture builds is the row's own arrangement, several musts *beside* a large profile, which is the shape a split or a share allocation could get wrong by giving the tail a quota the musts needed. `_priority` and `_expand` order must ahead of everything (`src/ppma/core/commander/reading.py:270`), so the mechanism is there and unasserted at that intersection. **A08** — a menu far larger than the old 32K slice — is covered at the claim rather than at the scale: `test_the_header_says_when_the_menu_is_incomplete_with_the_true_total` (`tests/core/commander/test_reading.py:198`) asserts the block is inside `MENU_TOKENS` (`:211`), that the menu is marked incomplete (`:209`), that what it shows is strictly less than what exists (`:208`) and that the total is the surface's own (`:207`), and `test_the_header_and_the_details_block_agree` (`:246`) adds that `details_shown` equals the block beside it (`:254`). The fixture is eighty entries whose previews make a menu of roughly ten thousand characters, nowhere near 32K, so what is pinned is the bound and the mark and not the row's 1200-row premise; the bound is token-based — `_window` bisects the longest prefix that fits (`src/ppma/core/commander/reading.py:307`) — so more rows move the shown count and never the relation the row is about. **A09** — a preview that is not truncated while the data is omitted — is covered: `test_an_entry_only_listed_in_the_menu_is_not_read_in_full` (`tests/core/commander/test_reading.py:279`) lists the entry (`:285`), asserts `read_in_full("other") is False` (`:286`) and that the named one does have a full version (`:287`), so a menu line is never coverage however complete its preview. The row's premise is that the preview shows the text; the cut has its own test one layer down (`tests/core/surface/test_menu.py:52`) and this fixture's claim is short enough to be shown whole, which is why the coverage assertion is the one that carries the row. The table now reads 38 rows judged: 28 covered, 8 partial (A04, A06, A07, A32, ID12, ID13, ID14, ID15), 1 missing (A34) and 1 vacuous by construction (ID05).
- 2026-10-29 — **A01–A04 are judged: three are covered, and A04's second clause — a namesake does not lend its permission — is open (#1767)**: these are the first four of the 26 rows the table had never judged, and they were left out for a reason worth naming. The audit grew out of a sweep that asks which rows a marker names, so a row carrying a marker looked accounted for; A01–A25 and A33 all carry markers, and a marker is a claim about which row a test is *for*, not a verdict about it. Reading the four settles three in the affirmative and one in half. **A01** — a small surface is still a menu beside the entries it expands — is `test_a_small_surface_is_a_menu_beside_the_entries_it_expands` (`tests/core/commander/test_reading.py:149`): two visible entries, one named by the wake, and it asserts that both get a line (`:156`), that only the named one is carried in full (`:157`), and that the coverage record says two were listed while one was read (`:158`, `:159`). That is the row's "不因总量小自动发送所有正文" as an assertion rather than a hope. Its second clause — no extra compression and no menu-choosing model call — is pinned once for every reading test, because each ask in that file is built by the `_request` helper, which asserts `len(agent.requests) == 1` under the message "a menu reading adds no second business ask" (`:386`), and the module itself spends nothing: "Nothing here spends a model call" (`src/ppma/core/commander/reading.py:10`-`:11`). **A02** — one wake's entry stays in full beside many long irrelevant ones — is `test_a_must_entry_survives_long_entries_that_would_fill_the_details` (`tests/core/commander/test_reading.py:269`): forty long fillers and one named entry, and the details are exactly `["named"]` (`:275`) while the block stays inside `DETAILS_TOKENS` (`:276`). "不是仅换了 block 名" is the half that test cannot reach on its own, and the honest account is that it is pinned elsewhere: `:275` keys the details by ids, so it catches the filler arriving *as* a detail, but a body smuggled into some other block would leave the ids untouched, and what rules that out is ID07's sweep of every block, the instructions, the question and `repr(request)` for 498 markers (`tests/core/commander/test_reading.py:914`-`:917`). One translation the row's own words need: it says "一条有精确 handle 的 wake", and a wake has no handle — it names entry ids, and turning a handle into an id is ID03's subject (`tests/core/retrieval/test_search.py:67`) — so at this layer "exact handle" is an exact id, which is what the fixture gives it. **A03** — a negation past the preview reaches the model with the full entry — is `test_a_negation_past_the_preview_reaches_the_model_with_the_full_entry` (`tests/core/commander/test_reading.py:618`): the constraint is appended after a preamble longer than `PREVIEW_CHARS`, which the test asserts as its own premise (`:626`), and then the preview is asserted not to carry it (`:633`, "a preview cannot carry a constraint stated this late") while the details block is asserted to (`:634`). The row's other half — "事件有可匹配的活动/参与人关联" — is what keeps this from being A01 with longer text: the reading's must set is `decide_slice.named` (`src/ppma/core/commander/reading.py:187`), which is the wake's refs plus one hop along their links (`src/ppma/core/commander/decide_slice.py:87`, "One hop along their links follows too"), and `named` never looks at the link's kind — `for link in entry.links` (`:101`) — so an ABOUT, an activity or a participant reaches the same way. `test_the_wake_names_what_decide_cannot_settle_blind` (`tests/core/commander/test_decide_slice.py:272`) pins that rule and its bound: the named entry and its one-hop target are in, a second-hop entry is out (`:283`). The record that the entry's text really was prefetched is asserted one test up rather than inside A03's own test — `tests/core/commander/test_reading.py:158`-`:159`, on the same `_read` path — which is where the assertion lives, not a gap. **A04** — two Alexes whose app and item ids differ — is `test_two_entries_one_name_stay_two_objects_with_their_own_app` (`:637`), and it pins the first of the row's two clauses only. Two entries carry the same claim text, one reported by health and one by megaentrance; the menu keeps both in its own order with each one's own app (`:649`, `:650`), only the wake's is in full (`:653`), and the namesake is explicitly not counted as read (`:654`, "a namesake is not a read"). The second clause — "不凭同名移用权限", a namesake does not lend its permission — has no assertion anywhere: that file does not contain the word `changeable`, and no fixture gives two entries that share a name *different* clearance, so nothing could fail if a command fired against the writable namesake on behalf of the one that may not write. That is a missing assertion and not a missing mechanism, and the difference decides what comes next: the render already keeps each handle's own item id, container and changeability, per handle (`test_an_entry_two_apps_hold_names_both_sorted_and_never_a_primary`, `tests/core/surface/test_menu.py:78`), so closing it needs the existing two-namesake fixture with the flags made to differ and a wake on the entry that may not write. No `src/` change. The row is `partial` on that one clause, and the table now reads 33 rows judged: 25 covered, 6 partial, 1 missing (A34) and 1 vacuous by construction (ID05).
- 2026-10-29 — **A31 is covered: a decision a second engine answered is published once, and the decision's own record says the answer cost two calls (#1767)**: the row asks three things — that a format repair or a router fallback keep the existing repair and switch caps, that all real usage and calls belong to one decision, and that nothing be submitted twice. Its first half was already pinned where those caps live: the repair cap as `count == 2` with `raised.value.calls == 2` (`tests/hyper_agent/adapters/agents/test_call_policy.py:248`), the bounded attempts (`:118`), the one switch (`tests/hyper_agent/adapters/agents/test_local_router.py:403`), and the merged spend as `answer.calls == 3` with both legs' usage folded in (`tests/hyper_agent/adapters/agents/test_local_task_scope.py:135`, `:136`). What no test said is the sentence all three share, and it is not a number: the action is published once. The reason it could go unsaid is a fact about where the doors are. `command.decide` has no retry of its own in the Core — `asking.json` raises `AnswerShapeError` and the Commander turns that into a skipped proposal recorded under rule 9, so a decision's commands reach a commit only through the single answer the adapter returned (`src/ppma/core/asking.py:620`-`:622`, `src/ppma/core/commander/commander.py:214`) — a repair happens inside one ask, and a switch returns one answer with the failed leg's spend folded in (`src/ppma/hyper_agent/adapters/agents/local_router.py:867`-`:873`). So double submission has no mechanism in this tree, and every existing assertion would still have passed if one had appeared. The new test closes that by reading the ledger instead of the caps: `test_a_decide_answered_after_the_local_leg_failed_issues_one_command` (`tests/core/facade/test_switched_decision.py:114`) drives a real Core and a real wake over in-memory stores whose one agent is a real `LocalRouterAgent` — a local leg that raises `AnswerShapeError` on every ask, an API leg that answers the decide — and asserts the switch is exercised and not bypassed (the local leg was handed that decision once, `:123`, and the API leg answered it once, `:126`), then that the wake wrote exactly one decision record (`:128`), that it is the command's own `issue_command` (`:130`) and that its cost basis names two calls (`:133`), and that the action landed as one `commands/` record (`:136`) and one `surface/work/` slot (`:137`). The builder declares a 131072-token local window on purpose and says why: with no room declared, §20 R13 drops every background ask — `command.decide` among them — before it is sent, so the router would never hand the ask to the local leg and the test would pin the size filter while claiming to pin the switch (`:84`-`:90`, the window itself at `:100`). Two mutants, one per half. Doubling the proposal's commands where the Commander assembles it turns it red at the count (`assert 2 == 1`), which is what a double submission looks like from the ledger; and dropping the failed leg's spend from the merged answer (`src/ppma/hyper_agent/adapters/agents/local_router.py:869`) turns it red at the cost line, recording `calls=1 in=0 out=0` — so that assertion pins the switch's own accounting rather than restating a constant. What this does not claim: a repair's physical re-ask is still counted at the adapter level, where the cap lives (`tests/hyper_agent/conformance/test_physical_reask_counts.py:43`), and that a repair inside one ask cannot publish twice is an argument from where the code puts it, not this test's evidence. The table now reads 22 covered, 5 partial (A32, ID12, ID13, ID14, ID15), 1 missing (A34) and 1 vacuous by construction (ID05).
- 2026-10-29 — **A30 is covered: a decision cancelled while the model is being asked publishes nothing and leaves its wake to be retried (#1767)**: the row asks that a deadline expiring, a user cancel or a shutdown not keep publishing actions, that resources stay cancellable, and that an unbounded API wait not shield a cancel. Its answer door was already pinned three ways — a spent deadline calls nobody (`tests/hyper_agent/adapters/agents/test_local_router.py:535`), a cancelled reply starts no second call and is not remembered (`:561`), and a cancel still ends an API wait that carries no deadline (`:586`) — and its waiter door by `tests/core/facade/test_locks.py:35`. What was missing was the third door, the decision's own: nothing asserted that a `command.decide` cancelled in flight publishes no command, and `tests/test_cli_shutdown.py:61` only proves SIGTERM exits with a stream open. `test_a_decision_cancelled_while_it_is_asked_publishes_no_command` (`tests/core/facade/test_cancelled_wake.py:166`) drives the real Core over in-memory stores and cancels the wake while the ask is inside its wait — the wrapper agent reaches `command.decide`, then blocks until it is cancelled, which is what a model call in flight is — and asserts three things: the cancellation reaches the caller (`:172`), no work record of kind `command` was written (`:177`) and no ledger event either (`:178`), and the wake record is still there (`:182`-`:183`). The last two are not padding, because rule 9 does precisely the opposite for a *failure*: a failed ask is recorded and its wake records consumed so a dead wake never loops (`src/ppma/core/facade/wake.py:11`-`:12`, `_record_failure` at `:1444`), and `tests/runtime/test_failures.py:190` pins that shape as a `ppma.trigger_failed` event plus an explainable NOOP. A stop the owner asked for is not that failure, so the two paths must not look alike — and two mutants say the assertions can tell them apart. A wake that caught the cancel and returned a bookkeeping proposal instead of raising dies at `:172` with "DID NOT RAISE". Widening the Commander's `except Exception` (`src/ppma/core/commander/commander.py:214`) to `BaseException`, which turns the cancel into a skipped proposal, leaves a `ppma.trigger_failed` message and no wake records on the probe, so `:178` and `:182` fail as well. The shutdown stop is the same signal rather than a different one: `src/ppma/runtime/service.py:779` cancels the outstanding tasks at stop, and the handler above it states the same invariant one grain over — "Cancellation at shutdown leaves the event without a terminal decision, so normal ledger recovery resumes it on restart" (`:948`-`:949`) — while this test pins its wake-level twin, the record that stays so a later wake for the space can decide on it. This row cost a fixture rather than an assertion: there was no test at that door to add one to, which is why it left the partial list at a higher price than the six it left behind (A31, A32, ID12, ID13, ID14, ID15). The table read 21 covered, 6 partial, 1 missing (A34) and 1 vacuous by construction (ID05) when this round was written
- 2026-10-29 — **ID07 is covered at its own scale: 500 memories, two selected ids, and a sweep of every carrier rather than of the two blocks that exist (#1767)**: the row is the largest in §12.1 — a new session, 500 complete memories, two selected ids — and its claim has two halves, that the details ids are exactly those two and that no other entry's body reaches a fixed block, an attachment, the init history or a debug field. The nearest test was `test_the_request_carries_the_menu_and_exactly_the_ids_it_expanded` (`tests/core/commander/test_reading.py:469`), which is the right shape at seven entries: it asserts `expanded == ["named"]` and that one filler's marker word appears in neither block, and the cell said so — "not 500, not a new session, and only the two blocks that exist are swept". All three of those are what the new test changes. `test_a_new_session_of_five_hundred_entries_sends_exactly_the_two_it_selected` (`tests/core/commander/test_reading.py:887`) builds 500 entries whose distinguishing word sits past the 100-character preview — a marker inside a preview would test the cut, not a leak — wakes on two of them, and asserts the details ids exactly (`:902`), the coverage exactly (`:903`), `attachments == ()` and `history == ()` (`:906`, `:907`), and then sweeps every block's content, the instructions, the question and `repr(request)` for all 498 other markers (`:914`-`:917`). `repr(request)` is deliberate: it is the carrier that keeps covering a field somebody adds later, which is what "debug field" has to mean for a row about what is sent. The sweep asserts its own premise first — that a body it should see is visible to it (`:913`) — because 498 assertions about absence are worth nothing if the fixture has stopped producing markers. Two mutants, one per half: making `_candidates` append one more id dies at the details ids, and appending a block that carries the whole surface — the Stage A regression this row exists for — dies at `marker002 reached block surface.external`. No `src/` change; the reading already sent exactly what it expanded. The row's last clause, that a reused session's earlier details be billed and labelled by the history policy, is reported rather than pinned: a new session has `history == ()` by construction, so there is nothing here for it to assert, and what a resumed session re-sends is #1928's subject and `tests/hyper_agent`'s. The table read 20 covered, 7 partial, 1 missing (A34) and 1 vacuous by construction (ID05) when this round was written.
- 2026-10-29 — **A36, A38, ID08 and A37 are judged: two were already pinned, one had only its count untested, and the menu's capacity limit now has a fixture that cuts required lines (#1767)**: these are the last four rows of §12.1 the audit had not judged, and they split three ways. **A36** and **A38** were behaviour that already held with no test pointing at it. A36 asks Stage A to keep the old fine-grained category — `goal`, `preference` — and the line's four fields, with no `act` status, the Commander's classifier untouched, and the two-top-level split left to Stage D; `test_a_menu_line_carries_id_category_app_and_a_preview` (`tests/core/surface/test_menu.py:60`) compares the whole item for a `goal` entry, four keys and no fifth, `BUILTIN_CATEGORIES` still lists that fine noun (`src/ppma/core/surface/categories.py:48`), and `act` is not a category or a menu field at all but one exit-check verdict beside `keep` and `let_go` (`src/ppma/core/commander/exit_check.py:53`), so the deferred switch has no subject in this tree. A38 asks a permission-filtered reading to state a total equal to the lines it rendered, mark itself incomplete, and count no hidden record; `test_the_header_says_when_the_menu_is_incomplete_with_the_true_total` (`tests/core/commander/test_reading.py:198`) asserts all three — `visible_total == 80` with one internal entry in the same view, `0 < menu_shown < visible_total` with `menu_incomplete` true, and `len(_lines(part)) == menu_shown` — at 80 external entries rather than the row's 1200, because the shown count is bounded by tokens and not by rows, and the hidden side is decided before the window: `entry_view` builds `external` from the surface and turns everything else into `unreadable` (`src/ppma/core/commander/reading.py:128`). **ID08** asks one id found three ways — exact ref, handle, link — to come back once, keeping its reasons and a stable order; nothing asserted the count. The new `test_one_entry_named_three_ways_is_one_hit_carrying_every_reason` (`tests/core/retrieval/test_search.py:321`) names one entry by all three routes in one query and pins one hit, the reasons `(ENTRY_ID, HANDLE, LINK)` with `strongest` the first, and one version — the count is what makes the ask expand and render the body once, since the findings are keyed by id (`src/ppma/core/retrieval/search.py:74`) and so is everything downstream. **A37** was the one genuinely open row: the entries a wake requires can be more than the menu lists, and the row asks for a stated bound rather than a quietly shorter catalogue or an overflow, with the required entries' full text protected separately. No fixture had required lines outgrow the menu — every earlier truncation cut into the optional tail, one named entry among eighty at `tests/core/commander/test_reading.py:198` — so the new `test_the_required_lines_alone_can_outgrow_the_menu_and_it_says_so` (`tests/core/commander/test_reading.py:838`) builds 80 required entries, asserts its own premise (`0 < menu_shown < visible_total`, `:854`), then the menu inside `MENU_TOKENS` with `menu_incomplete is True` and the true total (`:853`, `:855`, `:856`), then the details carrying all 80 in order and past `DETAILS_TOKENS` (`:859`, `:860`) with every one read in full (`:861`). No `src/` change in either test: `_window` already said what it could not list and `_expand` already counted a must entry past the budget; the publication was missing, not the mechanism. The table below now holds 29 rows: 19 covered, 8 partial (A30, A31, A32, ID07, ID12, ID13, ID14, ID15), 1 missing (A34) and 1 vacuous by construction (ID05). Open work is A34 and the residues the partials name; every row this table has tabled now has a verdict.
- 2026-10-29 — **ID16 and ID17 are covered, and the menu line's `app` was a string where the handoff asks for an array (#1767)**: both rows came into the audit in r191, when its universe grew from the 50 the sweep used to the document's 55 and surfaced A36-A38, ID08, ID16 and ID17 as rows nobody had judged rather than rows that regressed. Reading them found the same thing ID12 found from the other side, but worse: not a missing test under existing behaviour, a shipped field that contradicts §4.2 requirement 5. The requirement asks a menu line for the entry's apps as one array, sorted and deduplicated, with no arbitrary "primary"; ID17 asks for `[]` - not an absent key, not `null`, not `""` - on an entry no app reported; ID16 asks an entry two apps hold (ADR-0046) to name both while the details keep each handle's own item id, container and changeability. `menu_item` (`src/ppma/core/surface/menu.py`) wrote `entry.source_app` as a bare string and omitted the key when it was `None`, so a line could name only the app whose report created the entry: an entry two apps hold named whichever reported first, and an entry the Core inferred from a later app's handle named no app at all although one holds its item. A new `menu_apps(entry)` unions the non-empty `source_app` with every `handle.app` and returns the sorted set, `menu_item` always writes `list(menu_apps(...))`, and the array stays a projection rather than a grant - no item id, container or changeability is copied into it, and they remain in the per-handle details `render_entry` already emits, which is where a reader may act on them (the requirement's last clause). `MENU_FORMAT` moved from `menu-v1` to `menu-v2` because the item's shape changed incompatibly, and a `menu-v1` reading says the line's app was a string; §5 requires the two to be told apart rather than reinterpreted, and `docs/specs/epistemic-core-v0-prompts.md`'s `SURFACE_MENU_EXTERNAL` row now documents `menu-v2` and the array. Four tests pin it, all literal assertions in `tests/core/surface/test_menu.py`: ID16's calendar-plus-mail entry is `test_an_entry_two_apps_hold_names_both_sorted_and_never_a_primary` (`tests/core/surface/test_menu.py:78`), which checks the array `["calendar", "mail"]` and that the details still carry each handle's own id, container and changeability; ID17's `[]` is `test_an_entry_no_app_reported_has_an_empty_app_array` (`:70`); and two cover the union itself - `test_an_app_named_by_both_the_report_and_a_handle_appears_once` (`:108`) and `test_a_handles_app_is_named_even_when_the_report_came_from_elsewhere` (`:123`). The old code fails seven tests, which is the reading worth recording: the four above plus `test_a_menu_line_carries_id_category_app_and_a_preview` (`:60`) and `test_the_header_and_a_line_keep_a_stable_field_order` (`:227`), which read the field as a string themselves, and `test_two_entries_one_name_stay_two_objects_with_their_own_app` (`tests/core/commander/test_reading.py:637`), which is the A04 cell this shape change reaches without being about it. One test was deleted rather than fixed, with its subject: `test_an_entry_from_no_app_has_no_app_field` asserted the omission - the same core-reported entry, compared against a line with no `app` key - so the thing it pinned is the thing the requirement forbids, and its replacement asserts that same line with `"app": []`. The table now reads twenty-five rows: fifteen covered, eight pinned in part, one missing (A34) and one vacuous by construction (ID05), none blocked. Six pointers into `test_reading.py` are repointed for the two-line shift this round's own lint reflow caused - splitting the A04 assertion to fit 100 columns moved every line after it by two - and the arithmetic is the lesson rather than the repair: writing that assertion on one line with a shorter message would have shifted nothing, and the card-citation checker flagged exactly one of the six because it was the only one whose test it could name at both ends. Reading the rows also turned up a gap this round files instead of folding in: `ReadCoverage.format_version` is written from `MENU_FORMAT` and never compared back to it, and the CLI agents' `SessionKey` carries no representation signature, so a resumed session keeps a block it was shown under the old representation and appends the new one beside it - which matters for `PPMA_SURFACE_MENU`, a setting that needs no restart. That is #1928.
- 2026-10-29 — **A29 is covered, and A26–A30 now point at the tests that exist (#1767)**: the five rows were audited by reading rather than by the marker sweep, and two kinds of staleness came out. One row's verdict was wrong in the pessimistic direction. A29 was recorded `blocked, not covered` on the reasoning that a >120 s API wait could not be configured; r189's §8.3.3 increment is exactly that change, and the row's two halves are pinned by tests this branch added. `test_a_reply_is_not_cut_at_the_old_fixed_total` (`tests/hyper_agent/adapters/agents/test_local_router.py:750`) runs a 175 s reply on a fake clock, 115 s local then 60 s API, with no caller deadline, and asserts the elapsed time is past the old 120 s total (`tests/hyper_agent/adapters/agents/test_local_router.py:766`) and that the API ask carries no deadline of the router's making (`assert api.seen[0].deadline is None`, `tests/hyper_agent/adapters/agents/test_local_router.py:767`). `test_a_cancel_still_ends_an_api_wait_that_has_no_deadline` (`tests/hyper_agent/adapters/agents/test_local_router.py:586`) is the other half, and it asserts the send was tried once (`tests/hyper_agent/adapters/agents/test_local_router.py:607`) and that a cancelled reply publishes no answer (`tests/hyper_agent/adapters/agents/test_local_router.py:608`). The row is `covered`. What is left in it is a warning rather than a gap: the 120 s figure survives as a schema bound on the *local* leg (`src/ppma/hyper_agent/ports/settings.py:246`), so what changed is not that the setting moved but that the API leg is no longer measured against it. The other kind of staleness is the one this record keeps finding. Four rows cited numbers that r188 and r189 moved or deleted: A26 named a test that no longer exists under that name (`..._or_collects_shadow_on_an_api_failure`, renamed when §8.3.4 deleted the sampler) and quoted `not sink.offers` from a file that no longer contains the word `sink`; A27 pointed at old lines for assertions that are `tests/hyper_agent/adapters/agents/test_local_router.py:1171`, `tests/hyper_agent/adapters/agents/test_local_router.py:1144` and `tests/hyper_agent/adapters/agents/test_local_router.py:1150`; A28 at old lines for `tests/hyper_agent/adapters/agents/test_local_router.py:241` and `tests/hyper_agent/adapters/agents/test_local_router.py:398`; A30 at old lines for `tests/hyper_agent/adapters/agents/test_local_router.py:535` and `tests/hyper_agent/adapters/agents/test_local_router.py:561`. And one pointer had drifted onto a *different, passing* test, which is the class no checker catches because the line is real code: A28's "a budget refusal never becomes an API send (`tests/hyper_agent/adapters/agents/test_local_task_scope.py:158`)" lands inside `test_a_direct_answer_keeps_known_cost_and_cache_counters` (`tests/hyper_agent/adapters/agents/test_local_task_scope.py:152`), which asserts a usage object and says nothing about a refusal. That clause is gone from the cell and the test that does pin the nearest behaviour is named in its place. Every pointer in the five rows was re-pointed by reading the line it names, not by arithmetic, and each row now cites each test at its `def` line as well as at its assertions, so the doc-citation checker agrees with both the name and the number: that file reads 0 problems and 0 warnings, down from 1 problem and 6 warnings, and the problem it used to report — A29's `local_router.py:883` in a file that is 886 lines — went with the arithmetic it named. A30 stays `partial` for the reason it did: what it lacks is a decision cancelled in flight publishing no *command*, and the new cancel test publishes no *answer*, which is a different door. A26's second half is now vacuous rather than pinned, since §8.3.4 left no sample to collect
- 2026-10-29 — **ID12's lookup half is now pinned, and its expansion half is measured at twenty of twenty (#1767, #1919)**: the row asks that a search finding twenty candidates expand only the two a decision needs, and that lookup not "fill a top-k or token quota" with the rest. Those are two statements at two layers, and reading them as one is what made the earlier verdict here "missing, and the code contradicts it" on both. The lookup half is now asserted where lookup lives: `test_a_full_page_of_candidates_expands_only_the_two_the_decision_asked_for` (`tests/core/retrieval/test_lookup.py:133`) builds twenty entries that one word matches, asserts its own premise — `len(hits) == SEARCH_MAX_HITS` over twenty distinct ids (`:160`), because a two-entry fixture has no "rest of the page" to pad with — then pins that the block is the two ids it was given, in that order (`:166`), and that no un-chosen candidate's digest is in it (`:177`), so none of the eighteen was read. Two mutants, and their difference is the finding: an unconditional top-up from the view turns *eight* tests red, so the no-padding rule was already partly pinned at two-entry scale, while a top-up that leaves views of two entries alone turns only the new test red (`1 failed, 12 passed`) — the full-page premise is what this test adds, and it is the only test that has it. The expansion half is not a test gap and is not claimed: `_candidates` hands every remaining hit to `_expand` (`src/ppma/core/commander/reading.py:269`-`:270`), which packs that order until `DETAILS_TOKENS` (`:233`), and a measured reading of twenty short candidates with no must entry expands all twenty. §5.2 asks for the opposite — "只对少量高相关候选展开全文，其余留在 menu", "不能为了凑满 6K/32K 预算继续展开无关正文" (handoff §5.2, `:393`, `:395`) — so the row stays partial and the residue is filed as #1919 rather than dressed as covered - #1919 has since been closed by the increment that cuts the tail to the hits `decide_slice.due` names, so the expansion half is pinned now and the ID12 cell below is the current verdict. The same paragraph's other requirement does hold, which this row did not say: `search limit` and `lookup count` are two parameters (`SEARCH_MAX_HITS = 20` against the id list's own length), so only the expansion rule is open. No `src/` change. The table now reads thirteen rows covered, eight pinned in part, one missing (A34) and one vacuous by construction (ID05), with none blocked, counted from the verdict cells rather than carried forward. Six pointers into the test file are repointed for the one-line shift the new import causes: the ID06 cell's own test (`:102`→`:103`) with its plain-case neighbour and fixture span (`:33`→`:34`, `:14`-`18`→`:15`-`19`), the ID05 cell's stale and absent pointers (`:56`→`:58`, `:32`→`:34`, a line stale even before this round), and the ID09 cell's digest pointer (`:84`→`:86`).
- 2026-10-29 — **Every stochastic scenario now has three genuinely different cases
  (#1286 §7)**: the reservoir holds nine new cases, each differing by wording, state or route to
  the same desired outcome, so `load_reservoir`'s "active 14 days without 3 distinct cases" rule
  and `vote.validate_case_diversity` hold for all ten scenarios. backends-same-answer gains
  `url-key-wording`; gui-controls `request-box-wording`; history-import-then-operate
  `synthetic-note-wording` and `two-synthetic-notes` (with a second synthetic fixture);
  install-clean `windows-stable` (documented: no lane has a Windows host); linking-native-app
  `native-sender-wording` and `native-two-notes`; missions-delegation `staged-artifact-route` and
  missions-dispatch-kinds `revoke-stops-execution`. The new cases are `tier: weekly` because the
  nightly budgets are already at 24 of 45 live minutes and 44 of 45 fake minutes (retry
  included): the Weekly lane is where three repeats of each case are spent, and its reserved
  ceiling rises from 237 to 543 of the 1140 scenario calls (`WEEKLY_MAX_CALLS` 1500 less soak 300
  and live 60). Evidence: `python -m tests.scenarios check` reads 10 scenarios / 36 cases / 3
  checklists valid; both Missions cases PASS through `missions_run.execute` on the fake row and
  both link cases PASS through `link_entrypoint.run_case` on the fake row
  `{'steps': [...], 'predicates': [True], 'hard_invariants': True}`. The GUI wording case reuses
  web-request-box's exact selectors and is executed by the advisory `gui-report.yml` lane.
- 2026-10-29 — **A background ask is no longer refused a model whose media nobody declared
  (#1767)**: §20 R13 and this module's own docstring both say an unknown media set is not a
  refusal, and `_lacking_media` contradicted them for a gate, extract, intake or decide ask: when
  the install recorded no classes, a file-carrying background ask was judged to lack the class and
  the local target was dropped, so a local-first install with no API peer turned a background pass
  into `BudgetExhaustedError("no eligible local context/media and no API peer")` instead of asking
  the model it installed. The special case is gone; `declared is None` now means unknown for every
  task, so only a *declared* set can filter anything, and a declared set still does. Two cases pin
  both directions in `tests/hyper_agent/adapters/agents/test_local_router.py`:
  `test_a_background_ask_is_not_refused_for_a_class_nobody_declared` (red before the change) and
  `test_a_background_ask_is_refused_a_class_the_model_declares_not_reading` (green before and
  after, so a widening that stopped filtering is caught too).
- 2026-10-29 — **A background local pass cannot outlast the window the owner configured (#2033)**:
  `local_wait` built its background figure from the caller's `budget.max_seconds` first and only
  then applied the `min` against it, so the cap it meant to enforce compared a number with
  itself: a 600 s budget against a 300 s window returned 600 s and held the runtime — and the
  owner's card, which reports that wait — for twice the time configured. The owner's figure is now
  the base, 300 s when unset, and the caller's budget can only shorten it. Interactive waits are
  unchanged, they were already bounded by their own setting.
- 2026-10-29 — **A deleted model leaves the chooser it was deleted from (#773 §8.2)**: the card
  drew its local rows from two copies of PPMA's state — the newest install record it offers to
  delete and the list of installs the page read when it opened — and a delete replaced only the
  first. The record it had just been asked to remove stayed in the list, so the model the owner had
  deleted went on reading «Installed» in the chooser with a «Use this model» button whose attach
  the service refuses, because the bytes are gone, until the page was reopened. The answer that
  removes the bytes now also removes the record from the list and drops a draft that named it, so
  the chooser falls back to the model that is bound or installable. The page is redrawn from that
  same list, so nothing it shows can outlive the response that deleted it. Pinned in
  `tests/api/test_gui_local_actions.py` by deleting the newest model from a card holding two, red
  before the change: the deleted row, its attach button and its name all survived the press.
- 2026-10-29 — **A delete that removes nothing leaves the model bound and routing on (#1767)**:
  `delete_local_model` released the binding first — persisting `enabled: false` and
  `local: none` — because no send may reach a model whose files are going away. Both ways it can
  then fail (a local reply still writing, the runtime refusing the removal) answered "nothing was
  removed" while the owner had in fact been moved to the API, with no way to tell that from a
  success. The state the release overwrites is captured first, and any failure after it —
  including a cancellation — puts it back through `_restore_local`, which persists the same shape
  `attach_local` writes and rebinds the engine; the migration flags the release resolved stay
  resolved, since the saved switch is still today's semantics (A09). Two cases pin it in
  `tests/hyper_agent/test_engine_routing_settings.py`
  (`test_a_delete_that_times_out_puts_the_engine_back`,
  `test_a_delete_the_runtime_refuses_puts_the_engine_back`): both read `enabled` and the bound
  model from the API and the file, and both are red before the change.
- 2026-10-29 — **A failed local delete reconciles with a newer save, a running removal and
  today's policy version (#2034)**: `delete_local_model` released the binding, awaited the reply
  drain and the runtime's removal without the routing locks, and on failure wrote the captured
  pre-release snapshot straight back. Three faults came from that one write. A save made while the
  delete waited was overwritten by the older state, so the owner's newer preference or binding
  vanished from `engines.json` and the card. A cancelled request ran the same restore although the
  thread deleting the model could not be stopped, rebinding the engine to files that were still
  going away. And the snapshot carried the `policy_version` it had been *loaded* with, so a
  migration-pending file was written back as un-migrated while this process believed it had
  migrated — the next start read it as `enabled=False` and asked for the migration again. The
  restore is now a reconciliation: `_persist` advances a routing revision, the delete captures what
  its own release left, and the restore steps aside when anything wrote after it. The removal is
  shielded and its own answer decides — a caller that goes away no longer rebinds, and the record
  is marked removed and the runtime stopped once the daemon confirms. The restored settings are
  persisted with today's `POLICY_VERSION`, so memory and disk agree. Three tests are red before
  this change, one per case.
- 2026-10-29 — **An install that ends without a model stops the runtime it started (#1767)**:
  `starting` launches a runtime only when nothing answers on the endpoint, and records the process
  before the health wait so a stop can name it (D12). Nothing ended it when the install itself
  failed or was cancelled: detached and delete are the only other stop paths and both need a
  binding or a ready model, which such a job has neither of, so a launch that never answered, a
  model the daemon would not hold, a benchmark ending `unsuitable`, or a cancel during the walk
  left an `ollama serve` process PPMA started running with no action in the card to stop it. The
  runner now settles the job on the way out: a failed or cancelled record that still owns a
  `managed` handle has that process stopped — only when the host proves it is the one PPMA
  launched — and the handle dropped, since a pid outlives its process (D11). A job that reused a
  service already answering carries no handle and stops nothing, so the owner's own daemon is
  never touched. Four cases pin it in `tests/runtime/test_local_install_runner.py`; the three that
  end an install without a model are red before the change, and the fourth holds the one it must
  not stop.
- 2026-10-29 — **A filtered-away local ask is counted even when the API then
  refuses (#2072)**: `local_router`'s terminal-error branch — a non-switchable `InferenceError`
  such as a permanent bad request or an auth failure — recorded the ask without
  `not_asked=dropped is not None`, while the loop's own exit did pass it. So when a step-2 filter
  (`too-large`, `no-media`, `too-slow`, `text-dropped`) had already removed the local leg and the
  API leg then failed outright, the switch counters under-reported skipped local asks and the
  diagnostics card hid how often the local engine was never reached. Both failure paths now count
  the same set of asks.
- 2026-10-29 — **A local stream that never starts now fails its test instead of hanging CI
  (#2025)**: `test_cancellation_closes_the_local_stream_and_clears_busy_speed` awaited the
  response stream's `started` event with no bound, so any client change that kept the iterator
  from being entered waited until the job's own timeout and reported nothing useful — a hang
  rather than a red test. The wait is bounded at one second and reports "the client never started
  reading the response stream", cancelling the task under test so the failure leaves nothing
  running behind it.
- 2026-10-29 — **A managed runtime is proved by its launch, not by its name (#773)**: the
  ownership check compared the basename of one `ps` field with the command PPMA launched, so any
  process called `ollama` at a reused pid passed — including the owner's own `ollama serve`, which
  is byte for byte the launch PPMA makes, and which PPMA would then have sent `SIGTERM` to. A
  handle now records the argv it launched, and the host believes it only when the running process
  is the same program running the same arguments (never a name alone) *and* reports a start time
  no later than the recorded one, within the two seconds `ps` truncates its stamp to; a reused
  pid always began later, so it is refused. `ps` is asked for its two columns one call at a time,
  because beside `lstart` macOS silently cuts `command` to a few characters, and its stamp is read
  under `LC_ALL=C` so a terminal in another language cannot decide whether PPMA recognises its own
  daemon. Anything unreadable, cut short, or ambiguous reads as "not PPMA's", and nothing is
  signalled on a refusal. The page re-reads it in `tests/hyper_agent/adapters/local/test_process_host.py`
  and the live check against a real process is what caught the truncation and the resolved
  executable path that a mocked `ps` had hidden.
- 2026-10-29 — **A pull's progress line is read with its cap, not checked after it (#2023)**:
  `_read_pull` refused a line longer than `MAX_LINE_BYTES` only once `readline()` had returned it,
  so the cap bounded what the reader accepted and not what it allocated: a daemon that never emits
  a newline, or one that emits a huge one, was fully buffered before the refusal. The reader now
  passes `MAX_LINE_BYTES + 1` to `readline`, which is the smallest read that can still prove a line
  is too long, and the check refuses at the same place. A test records the bound the reader asked
  for, so the unbounded read cannot come back quietly.
- 2026-10-29 — **A failure carried out of the router says whether its spend is a
  bound (#2073)**: when every leg failed, `local_router` handed the accumulated spend to the last
  error without marking it. An earlier leg that reported usage and a later leg that reported none
  therefore left the caller a total with `cost_known=True` — spend the router never observed,
  presented as a complete measurement. That path now goes through the same `with_unmeasured` the
  successful reply already used, so a total that leaves a leg out is a lower bound rather than a
  measurement, and a failure that saw nothing anywhere still reports `usage = None`.
- 2026-10-29 — **A running download can still be stopped from its card (#1767)**: the page folded
  a running install into `busy`, the flag that means "a control is mid-request", and the card's
  cancel button was disabled by it — so the one moment the owner wants to stop a download was the
  one moment the button could not be pressed. Watching and choosing genuinely have to wait for a
  download to finish; cancelling is the opposite and must not. `model.js` keeps the two apart:
  `busy` is still a request in flight, and the new `running` flag follows the install's phase, so
  the chooser and the local switch stay disabled during a download while the cancel button does
  not. `local.js` forwards `running` into the card and both directions are pinned in
  `tests/api/test_gui_preference.py`: with `running` alone the cancel is enabled, and with `busy` it
  is not.
- 2026-10-29 — **A runtime PPMA started is attached as `managed`, so the card can start it again
  (#2059)**: `attach_install` recorded `mode="external"` for every install, even when the install
  itself had started the runtime and the job carried its process handle. The local card offers
  *Start it again* only when the state is `stopped` and the mode is `managed`, so the one runtime
  PPMA could restart — the one it launched because nothing was listening — was described as a
  service the owner runs and got no start affordance at all; recovering meant restarting PPMA or
  starting the service by hand. The binding now follows the record: `managed` when the job holds a
  process handle, `external` when it does not (an install that found a service already answering
  started nothing and may not claim it). `restore_local`/`_stop_managed` already worked by that
  handle, so only the mode the record claimed was wrong.
- 2026-10-29 — **A leg that reported no usage stays unknown instead of counting as zero (#2021)**:
  three aggregations filled an unmeasured leg with `Usage()` before summing — `call_policy` over
  its retries, `local_router._send` over the switch, `_render.answer_with_reask` over the re-ask —
  so a transport failure or timeout that saw no final usage entered the total as measured zeros.
  The invented zero also went through `add_usage`'s `_known_sum`, which made it *erase* the cache
  read and write counts a leg that did report them had just contributed: a local leg timing out on
  IPv4 loopback silently dropped the API answer's prompt-cache tokens. A leg is now left out
  (`add_known`), the totals it feeds keep what was measured, and `cost_known` is cleared when a
  leg went unmeasured (`with_unmeasured`) so no total reads as a complete measurement — the flag
  `core/asking.py` already reads as reported/partial/unknown. A failure that knows nothing still
  reports `usage = None`, the contract's own word for unknown. Three tests are red before this
  change, one per site.
- 2026-10-29 — **An unqualified Core ask is the API's own, not a switch (#2082)**: in
  `local_router`'s `not routed_task` branch, `first` was `"local"` whenever routing was on, even
  though the local engine is not a candidate for a Core task outside `LOCAL_TASKS` — so
  `SwitchStats` counted `first_local`, `answered_api` and `switched` for a routing decision that
  never happened, and the card reported `command.exit_check`, `ingest.jurisdiction` and
  `ingest.trim` as asks that "switched to the other engine". Those asks are now recorded as the
  API's own, with the `not-qualified` reason still saying why the local engine was never offered.
- 2026-10-29 — **The board draws its weekly cadence lane, and says which copy is authoritative
  (#2015)**: `dashboard/board-config.ppma.json` now pins the `weekly` kind with the collector's
  default `weekly` word plus `cadence evidence`. The default word is repeated on purpose — a
  configured lane key replaces the collector's defaults for that kind instead of extending them, so
  pinning only the new name would have taken `Weekly proof`, `Weekly checkpoint` and `Weekly manual
  rollback` off the calendar. `Cadence evidence (report-only)` is pinned because its name carries no
  `weekly`, and it is the one periodic job whose silence would otherwise leave no trace anywhere.
  `tests/ci/test_dashboard_workflow.py` fails if any of the four names stops matching the pin, and
  if the pin drops the default word. `docs/dashboard.md` also records which copy to read: the
  `ppma-ci-cn` team copy re-collects every 30 minutes, while the `Dashboard` workflow's artifact is
  a once-a-day snapshot retained for 30 days, and both read the same config, so a workflow outside
  the lanes is missing from both. No lane kind, collector or gate behaviour changes.
- 2026-10-29 — **The soak cache report says which tasks the uncached input went to (#1959)**:
  `scripts/report_soak_cache.py` now gives every task its `cache_miss_tokens` and that task's share
  of the night's uncached input (`cache_miss_share_of_total`), plus the night's `cold_start_asks`
  and `warm_asks`. A miss total appears only when every ask reported a read count: below full
  coverage the report states `cache_read_coverage` and leaves the total `null` instead of quietly
  summing the asks it happened to see. A completion line the fold cannot parse, or a status tally
  the log disagrees with, withholds the total as well — both are asks the log has and the fold
  does not. Cold is a task's first completed ask in the log, and the log
  carries no prefix, session or expiry identity, so the `cold_warm` note says the split is a proxy
  rather than proof of reuse. `tests/test_report_soak_cache.py` reproduces the 2026-10-27 18:00 UTC
  Nightly from its own 14 asks: 8,832 of 50,594 input cached (17.5%), 41,762 uncached, with
  `command.decide` accountable for 38.9% of the misses and gate plus extract for 27.6% more, at
  full reported coverage and with no Record/Replay `hits` counted. The controlled cold, warm
  identical and warm append-only comparison, and any change to prompting, still need separately
  authorized paid runs on trusted main; nothing here alters prompts, slices, gates or thresholds.
- 2026-10-29 — **An assignment deadline is planned into one confirmed study block (#1946)**: a
  `gmail.assignment_notice` with a settled `due.at` is now read by a deterministic planner in the
  Core, with no model and no new connector work. It asks the connected `gcal` for one bounded
  availability read — starting at the later of now plus 30 minutes and the deadline's own seven-day
  horizon, ending at the deadline, never longer than fourteen days — and turns the answer into one
  60-minute block in the first free window that ends before the deadline; the busy windows the read
  reported are named in the proposal's reason. The write is an ordinary `gcal.add_block` at a
  fixed, already-calibrated confidence of 0.4, below the connector's own 0.5 threshold, so the
  proposal always goes through the calendar's confirmation and a decline writes nothing; a
  calibrated value is never learned, so a run of acceptances cannot make such a block automatic.
  Once the calendar reports the created event's id, the plan keeps it, so a later deadline change
  is proposed as a `gcal.move_block` of that block and never as a second one — no event PPMA did
  not create is ever moved or deleted. A deadline the mail does not settle (`due: null` with any
  `ambiguous.reason`) produces no read and no block: it becomes one explainable "waiting on the
  date" state carrying the reason, and a repeat of the same unresolved report records nothing new.
  A read that failed or was unreadable settles as `no_proposal` with an hour's cooldown before the
  same deadline's next report may read again; a read that answered and found no free window is
  not repeated on the same notice, and a proposal that failed or expired may be proposed again
  after the same cooldown, while a declined one stands. One proposal is outstanding at a time: a
  deadline that moves while the create is still awaiting an answer is kept on the plan as its
  pending report and planned as soon as that answer lands, so the change is deferred and not
  dropped, and a later report that only restates a deadline the plan already holds never
  displaces it, while a mail that settles the date again supersedes a deferred unresolved one;
  the slot a proposal names is stored beside the block the calendar already holds,
  and only a landed write moves it. A write the calendar executes without reporting the event id
  is kept as the plan's unconfirmed block — it can no longer be moved by id, so no second block
  is ever proposed beside it. The plan of one assignment lives at `planner/deadline/<key>`,
  keyed by thread and task, so a restated notice, a replay, a read that is already out and a
  restart all converge on the one plan and one block rather than issuing a second read or a
  second command.
- 2026-10-29 — A situation the model leaves without an `until` now gets the Core's default end, a week on
  (`DEFAULT_SITUATION_TTL`, `core/ingestor/applying.py`). The spec says every situation carries an
  `until` and that only `until` lets one leave the surfaces (§2, §9), yet nothing filled the gap when
  an answer left it out: the entry stayed forever, outside every trim and the exit check. The Core now
  sets the default itself (rule 4: an `until` is attention, not truth) on each situation a pass
  creates or changes and leaves open, including a profile entry promoted to a situation. Held work
  (rule 9) and an app's own record (rule 10) keep their own end, and the model's own `until` always
  stands over the default. On the owner's install on 2026-10-29 that gap was small — 7 of 385 active
  situations had no `until`, all of them facts — so this closes a leak rather than shrinking the
  surface: the mass is app records (36) that only their apps may end, and shorter Core horizons
  would not move it.

  The spec's entry table and §9 say so too, and six offline tests cover the default, the model's own
  `until`, an app's record, the promoted entry, a commitment the user stated, and a model's own end
  clearing the Core's mark.

  The Core marks the end it sets `until_default` (`surface/entry.py`), and rule 16 skips a marked end
  in both of its comparisons (`core/commander/plan_check.py`): the uncovered commitment and the plan
  whose next step falls after the entry ends. Without the mark, a commitment the user stated and left
  undated got a week from the Core, and the check read that week as the user's deadline — reporting
  it uncovered on the very pass that created it, which woke the Commander a second time and issued
  the same command again (the wake test in `tests/api/test_mission_effect_provenance.py` read two
  commands where it asserts one). A real `set_until` clears the mark; a move to profile drops the end
  and the mark, while a `set_tier` that leaves the entry a situation keeps both, so only the Core's
  own attention default is ever skipped.

  Rule 20 (#1318) lands a record whose every binding application was dropped, and those results now
  go through the same default pass (its held entry keeps rule 9's end). Situations already open when
  this reaches a store are covered once at start by `core/facade/default_until.py`: a
  `migrations/default-until-v1` marker, one decision, each entry with its `until` timer, a minute
  apart in `first_seen` order so the exit check does not see them all at once. The backfill moves no
  `last_changed` — the end is the Core's attention, not an edit to what the entry claims — so rule 16
  never reports a backfilled situation as changed after its plan and due again.

  Every situation with an `until` arms a `until` timer, so a pass that now ends a situation it would
  have left open also commits one. `tests/runtime/helpers.build_runtime` therefore always sleeps
  timers on a `ParkingSleep` — the sleeper the bootstrap wires — instead of opting in per test: a
  timer waiting for its deadline is idle to `settle` there too, as it is in the server. Without it,
  every runtime test whose model answer left a situation open saw `settle` as busy for the whole of
  its timeout.
- 2026-10-29 — **With local routing off the router hands the ask back to the legacy chain
  (#773)**: the one-switch refactor (#1907) made the off state call the API peer directly, which
  took two things away from an install that never turns local routing on — the default. An Options
  ask stopped reaching System-1, because the peer is the main engine's own binding and the chain
  below is what dispatches a closed-option shape to the S1 slot; and the recordings written in that
  state moved from the plain request key to the per-engine namespace. Both are the feature-off
  identity §17.1 protects, and the spec already said so in three places written for the earlier
  code: "System-1's fast path stays a feature-off path", "the engine namespace is the router's, not
  the cassette's" (with the residue named rather than hidden — an off install that re-points its
  main slot still finds the previous engine's record under the plain key and serves it as
  `replay:<adapter>`), and §20 A01's per-leg namespaces, which exist "only while the router runs".
  Only `tests/bootstrap/test_local_leg_replay.py`'s own header and two of its cases had been
  rewritten to the opposite reading, and the spec was never changed with them, so the branch was
  asserting both at once. Off is `await self._inner.ask(request)` again: the request travels
  unchanged, nothing is measured, and delegating cannot reach the router's local leg — that leg is
  this module's own, not part of the chain below — so §8.3.1's "pure API" still holds, and an
  install with no main engine still ends as `EngineUnavailableError` from the chain rather than as
  a peer this router made up. Three cases in that file are red on the old branch and green now:
  `test_an_options_ask_with_the_switch_off_still_reaches_s1`,
  `test_a_re_pointed_main_still_serves_its_plain_key_record_when_the_switch_is_off` (both new, and
  the two halves of the contract that had no pin at all) and
  `test_a_replay_re_decides_the_route_and_does_not_serve_the_recorded_leg`, whose miss now names
  the plain key. The API-leg cases those two had been holding up moved to the state they were
  written for, routing on with nothing local bound — `_settings(attached=False)` plus `_api_only`,
  because `_stand_ins` patches the local build to hand back an engine whatever the install says —
  and `test_an_options_ask_with_routing_on_answers_from_main_not_s1` now uses the switch its name
  and docstring always claimed. Twelve cases in the file pass, the router, install-runner and GUI
  suites that this touched are green (226), and the routing, bootstrap, adapters and settings
  neighbourhoods are green apart from `test_claude_code_boundary`'s real-child timing case, which
  passes alone and starts no child under load.
- 2026-10-29 — **Frozen release publication refuses multi-parent heads and future-cycle freezes (#1284)**: `ci_release.publish` requires exactly one parent on the frozen candidate and rechecks release evidence; `prepare` rejects a Tuesday freeze later than the owed Friday. The Nightly tag job reserves sufficient time for script fetch and tag publication. Offline negative tests cover both refusal paths; remote `make check` and OpenCode re-review are pending.
- 2026-10-29 — **A mail assignment keeps one surface entry (#1279)**: `gmail.assignment_notice`
  now carries the assignment's own id — the connector's stored key for one thread and one task
  (#1003) — so the Core attaches an app handle (ADR-0046 point 2) to the entry the report landed
  on. A later notice of the same assignment, a moved deadline for instance, then takes the Core's
  existing update path (`replace` for a situation, #697) instead of adding a second entry, so the
  surface keeps one line per assignment instead of one per state of it. The id is the stored key
  rather than a fresh hash, so a reply that rewords the task keeps folding onto the assignment the
  connector already reports. The fold stays per assignment, not per thread: two tasks in one
  thread remain two items, and a thread's messages that read as coursework are still reported once
  per task. The payload schema is the connector's own, so no `contracts/` change; `gmail.message_received`
  and the local Git events name no item and are unchanged.
- 2026-10-29 — **Two numbered tasks of one kind now stay two assignments (#1279 review F1)**: the
  connector used to treat a notice as extending a stored task when the two subjects' words
  overlapped by half, so "CS 101 Problem Set 3" and "CS 101 Problem Set 4" in one thread folded
  onto one assignment and the second deadline replaced the first's entry. A stored task now extends
  the notice only when one subject's words contain the other's and what the longer one adds carries
  no number, so a reply that adds a modifier still folds and two numbered tasks keep two ids and two
  entries.
- 2026-10-29 — **A reply that drops the course prefix still folds (#1279 review F2)**: the stricter
  rule above also rejected a notice whose words only *drop* a number, so "CS 101 Problem Set 3"
  followed by "Problem Set 3" in one thread gave one assignment two ids and two entries. A number
  one side adds now tells tasks apart only when the two subjects share no number at all: "CS 101
  Problem Set 3" and "Problem Set 3" share `3`, so the added `101` names the course, while "CS 101
  Problem Set 3" and "CS 101 Problem Set 4" share no number and stay two.
- 2026-10-29 — **The course is taken out before the match (#1279 review F3)**: the shared-number
  rule above could not tell a course number from a task number, so "CS 101 Quiz" followed by "CS 101
  Quiz 2" in one thread folded, and the second deadline replaced the first assignment's entry. Both
  slugs now lose their course's words first (`_task_words`), so the course never decides a fold and
  a task that adds its own number is a second assignment.
- 2026-10-29 — **Taking the course out never folds across courses (#1279 review F4)**: with the
  course gone from both slugs, two courses' tasks that share a task name reduced to the same words,
  so "CS 101 Problem Set 3" followed by "MATH 2140 Problem Set 3" in one thread folded onto one
  assignment and the second deadline replaced the first's entry. When both notices name a course
  and the two differ, nothing folds; a side that names no course still folds on the task's words
  alone.
- 2026-10-29 — **A course-less reply keeps the course the fold reads (#1279 review F5)**: the guard
  above read the stored payload's course, and a reminder reply that named the task alone ("Re:
  Problem Set 3") rewrote that payload with `course: null`, so a later task of another course in the
  same thread folded onto the first assignment again. A mail that names no course now keeps the one
  the thread's assignment was first reported with (`_keeps_identity`), so the guard stays armed.
- 2026-10-29 — **A course-less restatement reports nothing (#1279 review F6)**: keeping the course
  alone left the task text shortened to the reply's "Problem Set 3", which differed from the stored
  task, so a reminder that moved nothing was still reported as a change and rewrote the entry's
  task. When a mail's task words, with the course out, are the stored ones, the assignment keeps
  the task and its evidence text it already has, so the mail takes the restatement path and emits
  nothing.
- 2026-10-29 — **The local wait is the owner's own figure and the API leg keeps its own bound
  (#1767)**: Handoff §8.3.3 forbids the fixed 25-second API fallback, an added fixed reply cap, and
  the reading that treats the local stage's spend as a reason the API must finish inside 120 or 300
  seconds. The mechanism behind that arithmetic was the runtime's own stamp:
  `Runtime._stream_converse` computed one absolute deadline (arrival + the old
  `INTERACTIVE_REPLY_SECONDS`) when it accepted a converse turn, carried it on `UserMessageTrigger`,
  and every ask of the reply inherited it, so `LocalRouterAgent` could only divide a single number
  between the two legs — `FIRST_SLICE_SECONDS = 90` for local and `BACKUP_SLICE_SECONDS = 25` for
  the API. Both constants and the runtime stamp are gone. `deadline` now means a caller's business
  deadline (a dispatch's run deadline, an explicit budget) and a converse turn carries `None`, which
  keeps binding because two separate figures replace the one: `local_wait(request, settings)` gives
  the local leg the owner's `interactive_deadline_seconds` (120 s) or
  `local_background_deadline_seconds` (300 s when unset) clamped by `budget.max_seconds` and any
  caller deadline, `attempt_window(seconds)` takes the 5 s finalization reserve out of that, and the
  API leg is sent with the caller's own instant or with none of the router's making, so its engine
  allowance decides. A caller's real deadline still covers both legs and a spent one still starts no
  send, which is what §8.3.3 keeps. A29's two halves are now pinned in
  `tests/hyper_agent/adapters/agents/test_local_router.py`:
  `test_a_reply_is_not_cut_at_the_old_fixed_total` runs a 175-second reply on a fake clock (115 s
  local, then 60 s API) with no caller deadline and asserts the API ask carries no stamped deadline,
  and `test_a_cancel_still_ends_an_api_wait_that_has_no_deadline` shows cancellation is what ends an
  unbounded API wait and that nothing is published. The removed stamp also took three rewrite sites
  with it: `UserMessageTrigger.deadline`, `Asks.text(deadline=)` and the runtime's own comment now
  say what the field means rather than what the total used to be.
  `docs/specs/hyperagent-runtime-settings.md` replaces its "One reply, one bound" section with the
  per-leg rule, and ADR-0052 gains Amendment 4, which records that Amendment 3's deferred
  slice-arithmetic change landed. The status entry that recorded A29 as "blocked by a configuration
  ceiling" is superseded by mechanism rather than by configuration: the API leg is no longer
  measured against `interactive_deadline_seconds` at all, so a wait past 120 s is not a setting the
  schema refuses.
- 2026-10-29 — **Cadence policy separates M4 mechanisms from M6 coverage (#2038)**:
  The catalogue is refreshed against `96d8bdee4`; ADR-0021 Amendment 20, the spec and standard
  require daily capability proof, usable rollback and confirmed best-verified performance.
  M4 owns #2039/#2040/#2052–#2054 mechanisms; M6 owns #2041–#2051/#2055/#2061 content.
  Issues record dependencies and evidence; no new gate, scenario execution or proof is claimed.
- 2026-10-29 — **A menu line names every app it came from, and `[]` when it came from none
  (#1767)**: Handoff §4.2 requirement 5 asks a menu line for the entry's apps as one array —
  sorted, deduplicated, with no arbitrary "primary" — and ID17 asks for `[]` rather than a missing
  key, `null` or `""` on an entry no app reported. `menu_item` gave neither: it wrote
  `entry.source_app` as a bare string and left the key out entirely when that was `None`, so a line
  could only ever name the one app whose report happened to create the entry, and an entry two apps
  hold (ADR-0046) named whichever of them reported first. The field is now
  `list(menu_apps(entry))`, a new function in `src/ppma/core/surface/menu.py` that unions the
  non-empty `source_app` with every handle's `app` and sorts the set, so ID16's calendar-plus-mail
  entry reads `["calendar", "mail"]` in that order because it is the sort rather than a choice, and
  an entry with neither reads `[]`. The array stays a projection: a handle's item id, container and
  changeability are not copied into it and remain where a reader may act on them, in the details
  `render_entry` already emits per handle. `MENU_FORMAT` moved from `menu-v1` to `menu-v2` because
  the item's shape changed incompatibly — a `menu-v1` reading says the line's app was a string,
  and handoff §5 requires an incompatible layout to be told apart instead of reinterpreted. That
  is what `docs/specs/epistemic-core-v0-prompts.md`'s `SURFACE_MENU_EXTERNAL` row documents now.
  Both cases are pinned by literal assertions in `tests/core/surface/test_menu.py`:
  `test_an_entry_two_apps_hold_names_both_sorted_and_never_a_primary` checks the array and the
  unchanged per-handle details, and `test_an_entry_no_app_reported_has_an_empty_app_array` checks
  that the key is present and empty; neither passed before the change (the old code returned
  `"mail"` and no key respectively).
- 2026-10-29 — **A menu reading expands the candidates a decision needs, not the whole search page
  (#1919)**: `reading._candidates` used to return every hit left over after the prefetch floor, and
  `_expand` packed that order until `DETAILS_TOKENS`, so `OPTIONAL_PREFETCH_TOP_K = 3` behaved as a
  floor and the details budget as a target: a page of twenty short entries that all matched one
  word, none of them carrying an `until`, was expanded twenty times over - 7032 characters of
  details, and the `entry-menu-v1` header reported `details_shown: 20`, "the whole page was read",
  where handoff §5.2 asks for 只对少量高相关候选展开全文 / 其余留在 menu. The tail is now only the
  hits a decision can still act on (`decide_slice.due`, past the top-K and the profile tier), so
  the same wake expands 3 entries and 1055 characters and every hit keeps its menu line. That is
  not a count: an entry within a day of its `until` is still expanded wherever it ranks, because
  `due` is what the slice already scores like a named entry, so a page whose entries all expire
  today is still expanded whole - the rule removes the candidates a decision cannot act on, which
  is what the quota used to fill the details with. Two tests pin it (`tests/core/commander/test_reading.py`): the page
  rule, and the due entry a plain run does not reach; restoring the old tail turns both red and
  dropping the tail entirely turns the second one red. Stage A row ID12 is covered, so the row map
  reads 52 covered, 2 partial, 0 missing and 1 vacuous over its 55 rows (#1767).
- 2026-10-29 — **The menu representation no longer inherits the full surface's session, and a
  compatible one still resumes (#1979)**: handoff §8.2 warned that a Codex history does not empty
  itself because this prompt got shorter, and required the adapter to open a compatible new
  session rather than rename the blocks and carry the old one. `SessionKey` had no representation
  component, so the first menu ask after a full-surface ask resumed that session and was charged
  the whole old surface: on the 400-entry base, 3 929 input tokens of which 3 697 were cache-read,
  against the full ask's 3 694 — the compact ask cost more than the one it replaced, and grew with
  every further menu ask. The one invalidation that could have fired, `delta`, is self-relative
  (`new_chars >= delta_ratio * len(prompt)`): both sides are functions of the *current* ask, and a
  menu prompt is a fraction of the full one while the material that changed is a fraction of the
  menu prompt, so the shrinking direction could never reach the ratio while the growing one
  (`menu → full`) always did. The key now carries `representation` — the sorted *names* of the
  sections the ask renders (`INSTRUCTIONS`, each block's label, `TOOLS`), never their content —
  and `CliAgent._partition` hashes it into the cwd-slot base beside space, task, effort and
  labels, so the two representations are two partitions with a warm slot each. A menu ask
  therefore starts with no history at all: its prompt holds no line of the surface it replaced
  and no token of it is cache-read. `menu → menu` of one compatible version resumes as before, and
  now so does the rollback — full, menu, full, menu resumes the full session and then the menu's,
  because a session is kept per representation instead of only the latest. No business judgement
  enters it: no task is added, the adapter decides no candidate, and the signature is the block
  names the Core hands in, so it also changes when a section enters or leaves an ask. That cost is
  bounded and rare rather than per ask — `ASKED` and `RECENT_FAILURES` both live 14 days
  (`src/ppma/core/commander/asked.py:27`, `failures.py:25`), so a transition is one cold start
  when a window opens or closes, not a cold start every time. Four tests, each red before the
  change: `test_a_session_key_names_the_sections_the_ask_renders`,
  `test_a_menu_ask_after_a_full_surface_ask_starts_its_own_session` (which also pins that the two
  do not share a cwd), `test_a_representation_that_stays_the_same_keeps_its_session` and
  `test_each_representation_keeps_its_own_session_rather_than_the_latest`. Three mutants, and the
  finding is which assertion kills which: a constant signature dies only at the key test, because
  the partition's own cwd already separates the two (the key field is the second guard, as #1402's
  fields are), a partition digest without the representation dies at the cwd assertion, and a
  signature hashed from *content* dies at eight tests, the compatible-version one among them.
  `docs/specs/prompt-cache.md` and `ARCHITECTURE.md` now say what a partition is, and the r211
  case that filed this as a defect rather than asserting it now says what it pins instead.
- 2026-10-29 — **A revoked Mission no longer blocks every later one (#1994)**: a lock record whose owning task is gone or terminal is released when the next Mission starts, even when that task's stop was never confirmed, so one unreconciled revoke can no longer freeze Missions for the whole space; a record the start must read but cannot parse (lock, attempt or grant) blocks the start with a warning instead of failing it, the block names an unreadable lock, and a dispatch that starts stops reporting itself as waiting.
- 2026-10-29 — **Conservative publication edge cases (#2003, #2006)**: Same-named check runs retain failures from distinct workflows, base-qualified publication aliases share a lock, and repair updates avoid an unused default-branch lookup.
- 2026-10-29 — **Reviewed mission PR progression (#2003)**: Feed publication retains its command
  and decision, direct API delivery is distinguished, approved PR repairs prepare the actual head
  and can append to the same recorded PR after confirmation without force-push. The code connector
  adds confirmed ready-for-review and explicit current-head gate evidence across checks and commit
  statuses. Offline evidence does not establish real-model autonomous end-to-end acceptance.
- 2026-10-29 — **PR rerun and preview identity (#2003, #2006)**: Gate evidence distinguishes same-suite reruns from same-named jobs in other suites; missing identities remain conservative. Failed publication previews preserve the adopted receipt's target and ID while discovery retains valid inbox arguments.
- 2026-10-29 — **Mission PR review hardening (#2003, #2006)**: Unqualified inbox targets inherit unique base-qualified publication receipts, discovery reuses one history snapshot, PR checks are fetched once between head snapshots, and repair checkouts require a successful same-space delivery matching repository, PR URL, branch and SHA.
- 2026-10-29 — **A scenario run now records the session it really has and stops cleanly when
  cancelled (#1286 §13)**: `tests/scenarios/runner.py` puts the `scripts/ci_capability_probe.py`
  record in the receipt as `capabilities` (platform, session, display proof, method, `probed_at`),
  and `--verify-runner` refuses a run pinned to `--platform` the probe cannot confirm before any
  child or model call (`runner_verified` is `true` only then). `SIGTERM`/`SIGINT` — installed by
  `tests/scenarios/__main__.py` — stop the run before the next attempt, keep the attempts already
  observed, record `cancelled` and the skipped slots, and always exit non-zero — including after a
  nightly first attempt asked for its retry. No lane passes the flag yet: a cadence job runs the
  *proven nightly* tarball with main's command line, so a flag added to the workflow would be
  rejected by any candidate older than it; the lane opts in once a nightly carrying the flag is
  the proven SHA. Tests: `tests/scenarios/test_runner.py` covers the recorded-but-not-enforced
  default, a mismatched and an unknown platform, a confirmed one, a probe that cannot run,
  cancellation before the first attempt, between attempts, after the last slot and before a
  nightly retry.
- 2026-10-29 — **A failed Weekly stable pre-fetch names its hop (#1287; #1922 context)**: the `stable` step of `cadence-evidence.yml` used to fail as four identical `curl` retries, so a real connect timeout could not be attributed to the tag lookup, the API tarball, Electron's checksums or the mirror. Each network call now prints `stable-prefetch stage=<stage> target=<class>` and an `EXIT` trap prints `::error::stable-prefetch failed at stage=… target=… exit=<status>`, carrying only a stage and a target class so no URL, query or token reaches the log; the resolved SHA goes through `RUNNER_TEMP` so the marker is not swallowed by a command substitution. `continue-on-error`, the last-written `release.json` and the BLOCKED-never-PASS rule are unchanged, and no retry was added: this makes the next real failure attributable, not successful.
- 2026-10-29 — **The bound local model keeps its own install record (#773 §20 R13)**: the
  settings view read its window, measured room, media classes and runtime build from the newest
  finished install, whose model it then had to reject whenever the bound model was an older one — so
  an owner who installed a second model and attached the first again lost every measurement PPMA
  had of the engine that answers. A router without a window holds no ask against one (§12), which
  is the cut-in-the-middle answer the measurement exists to prevent, and a text-only model could
  inherit the newer record's picture classes and take an image ask the API should have answered.
  The view now asks two questions of two records: the card's delete offer still names the newest
  bytes on disk, while the measurements come from the finished record whose model is the one bound
  now — and a record for a model that is no longer bound still speaks for nobody. Two cases pin it
  in `tests/hyper_agent/test_engine_routing_settings.py`, both red before the change.
- 2026-10-29 — **The local install probes no longer hold the event loop (#1767)**: the walk's
  `_prepare`, `_verify` and `_started` called the runtime's `version()`, `models()` and the store's
  `_landed()` inline, and those are blocking: the first two probe the engine host and the third
  reads the job from disk. A slow or unreachable host therefore stalled every other task in the
  process for as long as the probe took, which is the window the install report and the GUI's poll
  share. The three are async now and hand each probe to a worker thread through
  `asyncio.to_thread`, so the loop keeps running while a host answers. The new case in
  `tests/runtime/test_local_install_runner.py` records the thread each probe runs on and fails if
  any of them is the loop's own thread; a mutant that calls `version()` inline kills it.
- 2026-10-29 — **The IPv6 loopback is loopback when PPMA manages a runtime (#2024)**:
  `local/process_host.py` accepted only `127.0.0.1` and `localhost`, so an owner whose daemon serves
  `[::1]:11434` was told "a managed runtime serves loopback, not '::1'" — an address that is the
  loopback — while every other module that decides this (`ollama_runtime`, `local/resources`,
  `bootstrap.engine_runtime`, `api.engine_settings`) already accepted `::1`. PPMA could attach to
  and read that runtime but never start or stop it. The allowlist now holds both loopbacks, and
  `OLLAMA_HOST` is spelled with the brackets the runtime parses (`[::1]:11434`), the form
  `local/resources` already used, so an unbracketed `::1:11434` cannot be handed on. The
  non-loopback test no longer lists `[::1]`; a positive case pins the accepted spelling instead.
- 2026-10-29 — **The local-model ADR is 0052, because `main` published a 0051 of its own (#1767)**:
  merging `main` into this branch put two ADRs numbered 0051 in one tree — `main`'s
  `0051-reviewed-mission-pr-progression.md` (from #2037, reviewed repairs advancing the same PR)
  and this branch's "Optional local models, task admission, API-only control and measured
  performance". As in the earlier moves (0047 → 0048 → 0049 → 0050 → 0051), `main`'s number stays
  and this branch's ADR moves: it is now `docs/adr/0052-optional-local-model-task-routing.md`, with
  its heading renamed, and every reference to it moved with it across twenty-one files — the README
  row, `ARCHITECTURE.md`, `docs/contract.md`, `docs/specs/hyperagent-runtime-settings.md` (including
  the `#amendment-1-…` anchor link), two `docs/plans/`, four dated `docs/status/` notes, and the
  citations in six modules and five test files. The three citations `main` owns — the code
  connector's "See ADR-0051" in `ARCHITECTURE.md`, "Publication progression (#2003, ADR-0051)" in
  `docs/contract.md`, and the ADR's own heading — still name 0051 and nothing else. Nothing in the
  ADR's text changed and no code behaves differently; only the number an older citation resolves to
  does, which matters because the number it resolved to before is a different document that exists.
  The owner's copy of the handoff outside this repo still calls it ADR-0051 and is not ours to edit.
- 2026-10-29 — **The routing-privacy test helper sets the state it is handed
  (#2035)**: `test_routing_privacy._view` declared `enabled` and then wrote `enabled=True` into
  `RoutingSettings`, so a case saying `_view(enabled=False)` to exercise the off path would have
  run with routing on and passed for the wrong reason. It passes the argument through now, and a
  case uses it: with routing off the local engine is nowhere in the order and nothing is counted,
  which is the legacy path (§17.1), so the helper can no longer claim a state it does not set.
- 2026-10-29 — **A local root and the main slot's `/v1` mount are recognised as one engine
  (#2022)**: `_shares_engine_with_main` compared the two stored base URLs as raw strings, so a
  local binding recorded at the daemon's root (`http://127.0.0.1:11434`, the spelling Ollama
  documents and this build's attach flow writes) and an `openai` main slot naming that daemon's
  OpenAI-shaped mount (`…:11434/v1`) looked like two targets. The settings card then promised a
  real fallback where the two roles were the same server — the overlap E05 exists to warn about.
  Both sides are compared where they are spoken to (`_local_client_url`), which already knows that
  a bare root means the runtime's root whose API is one segment down, so the mount and the root
  compare equal while a different path (a proxy prefix) still does not.
- 2026-10-29 — **Alarm when a workflow fails where no pull request shows it (#2027)**: a failed run
  reached a person only as a red check on a pull request, or through `nightly-watch.yml`, which
  watches the nightly alone. `Issue triage` (200+ runs, all green) failing would stop human-filed
  issues getting `agent/human-only`, and `Cadence evidence (report-only)` failing — or simply
  stopping — said nothing anywhere. `scripts/ci_workflow_health.py` now runs daily
  (`workflow-health.yml`, 04:40 UTC, `[self-hosted, ppma-gate]`, main only, script fetched from
  `main` by contents API) over the last 26 hours of completed runs: one open
  `Workflow failed outside a PR: <workflow>` issue per workflow whose newest non-PR run is
  `failure`/`timed_out`/`startup_failure`, one marker-keyed comment per further failing run, and a
  comment-then-close when the workflow's next non-PR run is green. PR and merge-queue runs (already
  a red check), cancelled/skipped/stale runs (concurrency), `workflow_call` children (their caller
  carries it) and the alarm itself are excluded; a run still going after the newest completed one
  defers the decision for a day. `tools/ci/gate-job-started` admits the new workflow, and
  `--dry-run` reports without writing.
- 2026-10-30 — **A course-less notice that fits two courses folds onto neither (#1279 review F7)**:
  with "CS 101 Problem Set 3" and "MATH 2140 Problem Set 3" both stored for one thread, a later
  "Re: Problem Set 3" matched both after each course was stripped, and the fold took whichever row
  SQLite returned first, so the reply's moved deadline landed on the other course's assignment.
  `_same_task` now collects every stored task it could fold onto and, when those tasks name more
  than one course, folds onto none: the reply is reported as its own assignment with its own id
  instead of overwriting a deadline it cannot be shown to name.
- 2026-10-30 — **A restatement that adds a non-numeric modifier reports nothing (#1279 review F8)**:
  `_same_task` folds "Problem Set 3" and "Problem Set 3 draft" into one assignment, but
  `_keeps_identity` restored the stored task only when the course-less word sets were equal, so
  such a reply kept the longer wording, `_restates` compared two different task strings and the
  connector queued a `changed` event that replaced the entry's task and moved nothing. The restore
  now uses the fold's own containment rule (`_same_words`), so a modifier that carries no number
  leaves the stored task and evidence in place and the mail takes the restatement path.
- 2026-10-30 — **Repeated claim proposals preserve the original claim (#2109)**: Core withholds
  explicit claims while a claim is pending or PPMA already holds the work, including duplicates
  in one decision. Linked-app confirmation response errors now say the result is uncertain,
  rather than claiming the action was not sent. Offline API and Feed regressions cover both.
- 2026-10-30 — **Engine-version evidence is attributed only to the model that produced it (#156)**:
  the #1802 review left three evidence-attribution gaps in the per-version recalibration check,
  and this closes them. A Core-composed command (rule 2/12/15 notices and asks, whose confidence
  the Core sets) is no longer stamped with the decide engine's `model_version`, so its judged
  outcome cannot count toward that engine's check (F1). A model-origin draft that reports no
  engine version fails closed instead of using its raw self-rating unqualified (F2). The version
  tally now counts normal-phase judgements only — the fast phase never applies the raw adjustment
  — and `TALLIES_VERSION` moves to 3 so a space backfilled at 2 is re-read from its pairs (F3).
  The upgrade still cannot attribute `calibration/issued/` records written before #156 stored a
  version, so the running model restarts its own count once; that one-time reset is accepted
  rather than crediting an engine with evidence it never produced (F4, documented in
  `tally_deltas`).
- 2026-10-30 — **Weekly stable prefetch separates local failures from network hops (#1287; #2087 F1/F2)**: the tag resolver now writes its output to a file before parsing, preserving its real exit status; stage markers distinguish archive unpacking, SHA/version validation, Electron checksum verification and local assembly from successful network downloads. Offline failure-path tests check resolver exit 28, corrupt archive attribution, redaction and the absence of `release.json`. This is diagnostic correctness only; it does not fix network availability, produce trusted `run.json`, or authorize performance/release promotion.
- 2026-10-30 — **Weekly memory-edge scenario content exists (#2047)**: a new
  `core-event-integrity` scenario (weekly, D7 fake row, zero calls) proves a reposted event id
  is recorded once with the first fact standing, out-of-order events keep their own
  `occurred_at`, and contradictory app facts both stay on the record; `history-import-then-operate`
  gains `duplicate-import-session-continues`. The `event` step of the reviewed entrypoints now
  accepts pinned `id`/`occurred_at` (a malformed pin blocks before any build). This is the first
  slice of #2047; corrections, filters and surface-growth cases remain.
- 2026-10-30 — Weekly candidate upgrade and rollback drill — mechanism and cases authored (#2049)

  - 2026-10-30 — **Weekly rollback drill cases and mechanism authored, physical receipt still BLOCKED (#2049)**: `install-clean/cases/linux-upgrade` (populated previous stable → exact candidate through the candidate's own installer) and the new `install-clean/cases/linux-rollback` (stop the candidate, restore the checkpoint into an isolated rollback install, do useful work again) are probation weekly cases on `install_entrypoint.py::run_upgrade_case`, with the lane-pinned candidate handed over as `channel: nightly` (`PPMA_SCENARIO_CANDIDATE_SHA` and the trusted-lane-resolved `PPMA_SCENARIO_CANDIDATE_VERSION` forwarded by `cadence-evidence.yml`). Synthetic credential, unfinished-import and monetary liabilities are compared without raw secrets, the checkpoint is snapshotted privately before the candidate starts, and failed §7.3 evidence reads cannot pass. Corrupt/incompatible/foreign checkpoints, a missing candidate installer, candidate-version mismatch, installer timeout and partial migration all refuse before any restore or pass; a passing rollback writes a `rollback.json` receipt naming the checkpoint, version/backup/schema digests, the recovery point, the supported row and the recovery instructions. The release-time `scripts/ci_upgrade.py` upgrade test gained the same rollback phase and pure refusals. Every path is rehearsed offline on a stateful loopback stub (`tests/scenarios/test_upgrade_entrypoint.py`, `tests/ci/test_ci_upgrade.py`); the trusted-main physical Linux receipt remains BLOCKED until a Weekly run executes these cases on the gate box, and the lane stays report-only.
- 2026-10-30 — GUI wording for unverifiable local route skips (#2157)

  - 2026-10-30 — **The preference card names unverifiable local skips (#2157)**: the `unverifiable` switch reason added with shape-checker routing now has its own `FILTER_WORDS` sentence instead of rendering as an unknown reason or an engine failure. The existing GUI switch-reason coverage test passes again.
- 2026-10-30 — **A failed mission ask keeps the usage the engine reported (#2115)**: the mission
  harness built a failed `DispatchResult` with the port's empty `Usage()`, so tokens an engine
  really spent before failing — a retried sequence that burned several attempts inside its wall
  budget included — read as free to any per-dispatch accounting, while the money ledger, which
  settles at the engine edge, disagreed. The typed failure the ask raised now carries its reported
  usage onto the result, its figures win over a rejected answer's (the error covers the whole
  retried sequence, the answer only the one reply that arrived), and a failure names no engine
  identity because `InferenceError` has none — the roster stamps `engine`/`model` afterwards. An
  unknown stays unknown rather than a measured zero, and the log says which of the two the result
  is, so "nobody said" can never be read as "nothing was spent". The note follows `calls` and the
  port's meaning of `Usage()` (review F2): a refusal made before egress says nothing, because
  nothing was sent, and an error carrying the all-zero `Usage()` says the engine reported none —
  it never claims a measured zero.
- 2026-10-30 — **A harness trust refusal names the task it refused (#2123)**: `ClearedHarness`
  raised its `NotClearedError` with `task=None`, where the agent boundary (`ClearedAgent`) names
  the refused ask. A dispatch is always `mission.run` at the harness boundary, so that constant is
  recorded — and named in the message like the agent's — which restores the refusals to a consumer
  that groups them by task (#530) and to the home screen that tells the owner what was set aside.
  The message still names no dispatch identity and no label the engine was not cleared for, which
  the privacy test beside it keeps.
- 2026-10-30 — **Cadence audits recorded refs without promoting them (#1284)**: the trusted read-only cadence job now publishes a second redacted `promotion.json` showing the newest immutable Weekly rollback tag and any canonical SHA/pin-frozen Tuesday candidate; tag existence is `RECORDED_UNVERIFIED`, never a release PASS, and missing physical matrix/manual sign-off remains BLOCKED. Zero-network tests reject malformed/newer refs, forged candidate manifests, and API outages. No tag/pointer writer or #527 release gate changes.
- 2026-10-30 — **A Weekly checkpoint and a biweekly candidate now publish a manifest that outlives
  their artifacts (#2100)**: Actions artifacts expire after 30 days, so a rollback point or a
  frozen candidate could not be re-verified months later — the tag and its SHA were all that
  remained. `scripts/ci_checkpoint.py` records what a checkpoint rested on, in one JSON document:
  the commit, version, the digests of the case tree, the dependency lock and the fixtures, the
  backend/model/judge pins, the runner-environment digest, the artifact digests and the aggregate
  verdict, plus the run identity the Actions API authenticated. Its digest covers the canonical
  JSON of every other field and is pinned in the tag annotation as `manifest-sha256:`, so a tag
  alone names the document it was made from. `python -m scripts.ci_checkpoint verify <tag>`
  recomputes every digest from the tag's own tree, offline and read-only, and answers `VERIFIED`,
  `STALE` (another SHA, or the manifest, case tree, lock or fixtures changed under it) or `BLOCKED`
  (missing tag, missing manifest — a distinct answer — a malformed manifest, an artifact whose
  provenance was never authenticated, a non-PASS checkpoint, or an expired window, naming the tier
  and the end date). The retention tiers are now explicit in the standard (§8.4, §13) and in the
  workflows: nightly artifacts stay at 30 days, the Weekly receipt, the Weekly checkpoint decision,
  the biweekly candidate decision and the candidate-input observation to 365. The verifier writes
  nothing, creates no ref, and the release path is unchanged until #1283's policy approval.
- 2026-10-30 — **Weekly connector-calendar scenario slice is executable offline (#2050)**:
  the new reviewed `tests/scenarios/connector_entrypoint.py` runs a connector case end to end
  with zero model calls: a fresh strict-auth PPMA serves on loopback, the owner provisions the
  real `ppma_gcal` connector exactly as calendar conformance provisions its driver (real
  manifest, minted app token, `user.request` labelled `general`), and the connector's own SDK
  runtime executes against the `FakeCalendar` stub upstream. Cases declare a narrow DSL
  (`setup.connector`/`grant`; `request`/`wait: settled`/`sync: true` steps; `ledger`/`feed`/
  `upstream`/`artifact` predicates) refused before any build. Two probation weekly cases land
  under `tests/scenarios/connector-calendar/`: `gcal-add-block-verified-upstream` (one
  `gcal.add_block` executes upstream once, its echo is deduplicated — no `gcal.event_changed`,
  no `gcal.write_verified` — and no token leaks) and `gcal-revoked-grant-add-refused` (a
  revoked grant is asked twice — GoogleHTTP's one 401 refresh — refused both times, leaves no
  upstream record and an explained rejected outcome). New mechanism shapes (`sync` step,
  `upstream` predicate) fail closed in `tests/scenarios/shapes.py` with negative tests. The
  weekly lane stays report-only and probation; Gmail/Outlook/Obsidian/Anki/code/feishu
  journeys and the real-provider rows remain follow-up slices.
- 2026-10-30 — **The hosted board's overview page can start a Nightly or a Weekly run (#2112)**:
  `dashboard/server.py`, which served the site and nothing else, now answers `GET /api/run` (each
  lane's latest run, and whether this copy may dispatch) and `POST /api/run`
  (`{"lane": "nightly"|"weekly"}`), so the two buttons the overview draws actually dispatch
  `nightly.yml` or `cadence-evidence.yml` on `main`. The nightly is dispatched with
  `inputs.night=true` because every job in that workflow is gated on `schedule || inputs.night`, so
  a bare dispatch would have started nothing; the soak and live steps still follow the repository's
  `SOAK_NIGHTLY` variable. The weekly button dispatches the report-only cadence evidence lane, which
  consumes the latest authenticated Nightly and can promote nothing. A lane whose latest run is
  still queued or running answers `409` rather than queueing a second run or cancelling someone
  else's; the POST needs `X-PPMA-Run: 1`, JSON, and a same-origin `Origin`, so a form or a
  cross-site fetch cannot dispatch, and the token from the service's `EnvironmentFile` travels only
  in the Authorization header. The page builds the panel from the `GET` answer, so a copy without
  that endpoint — the local static preview, any published site — keeps showing the read-only board
  with no button at all; without a token the hosted copy still serves and renders the buttons
  disabled. Both buttons spend CI quota, and the weekly one also model quota, so a first click only
  asks for confirmation.
- 2026-10-30 — **Legacy Missions retain their outputs before cleanup (#2128)**: completed
  dispatch artifacts are saved through Core and their references committed before review.
  Patch/base files remain discoverable and publishable after workspace cleanup. Persistence
  failures become failed results instead of silently completed work without saved artifacts.
- 2026-10-30 — **A soak night now records which model answered, so a gateway that swaps the
  weights under a configured name is caught instead of read as a regression (#2097)**: a live
  `openai` night asks three fixed probes at temperature 0 and records the provider's `model` and
  `system_fingerprint`, the gateway URL without credentials, the shape of the usage block, the
  probes' answers as digests only, and one `model_fingerprint` hash over all of it
  (`tests/soak/fingerprint.py`). The previous night it compares with must carry the same
  fingerprint, so a changed model starts a new baseline and the comparison is `NO_BASELINE` with
  its reason rather than a breach against the wrong model; a provider that names no version is
  `unverified` and likewise not comparable. A fingerprint that moves under an unchanged name is
  `DRIFT`, and `scripts/ci_model_drift.py` files one `Model drift (<name>)` issue per
  `(name, old → new)` — it is marked in the body, so the second night of the same drift files
  nothing — while the old reports stay as history. A record or replay night makes no model call
  and records no fingerprint at all; a gateway error is `NO_DATA`, never a drift. The standard
  says the same of the baseline key (§8.4).
- 2026-10-30 — **Native mission tools without a repository (#1466)**: Claude Code missions
  use the CLI default tool set, with headless approvals for shell, file, notebook and web work.
  Empty workspaces can run artifact generators; `PPMA_MISSION_CODE` controls Git staging and
  patch collection only. Runtime capability hints agree. Core inference, isolation, clearance,
  deadlines and result review retain their existing boundaries.
- 2026-10-30 — **Approvals cover the default set; web tools follow sensitivity (#1466 F1/F2)**:
  the adapter approves every documented default tool, not a subset that silently denied notebook
  reads and background-command output. `WebFetch`/`WebSearch` are approved only for a dispatch
  with no health, financial or personal label (unstamped counts as sensitive), and capability
  hints state the restriction. `WorkspaceHarness` declares whether its engine runs commands, so
  the roster no longer infers command execution from the class.
- 2026-10-30 — **Mission framing and checkout hint follow the declared engine (#1466 F5/F6)**:
  a command-capable engine is told it may run commands in the whole workspace (an empty
  workspace or an archive export has no `.git` to authorize them by) and may initialize a local
  repository; a file-only engine is told to read and edit files only. Code-mode capability text
  promises an engine with shell tools, and says so when none can run commands or when a text-only
  fallback cannot read the clone at all (#1466 F7).
- 2026-10-30 — **A red night now names its culprit merge (#2063)**: after `scripts/ci_nightly.py`
  files or updates the night's `source/nightly` issue, `scripts/ci_bisect.py` runs in the report
  job and comments once with the first bad commit. A failure is replayable when it can be decided
  without a model: the failing pytest nodes of a red `check` (`ut-junit-<run>-<attempt>`), the
  failing fake-backend missions case (`missions-<run>-<attempt>-fake`, replayed with
  `PPMA_MISSIONS=on`), or the failing soak check replayed from the night's synthetic cassette
  (`python -m tests.soak --inference replay`). A live failure, a soak night that published no
  synthetic cassette, a cancelled duplicate-guard night, a night with no earlier green and a case
  that does not reproduce at the red commit are `not_bisectable` with the reason, and the reason is
  commented on the issue too; the bisect never guesses. The range is the first-parent chain from
  the last green nightly to the red commit; each probe fetches the tarball through the contents API
  (no git), installs from `uv.lock` and runs only the failing case under a wall timeout with
  `PPMA_LLM_API_KEY`, `PPMA_LLM_BASE_URL` and `PPMA_LLM_MODEL` unset. At most eight probes run,
  each capped by the smaller of its own timeout and the budget left; when the budget runs out the
  comment says `budget_exhausted`. Commenting is idempotent per (run, attempt, red SHA), every
  comment is redacted, and the step is `continue-on-error`, so a bisect failure is a warning that
  never changes the night's verdict. `scripts/ci_nightly.py` records
  `<!-- nightly-red: sha=<sha> run=<id> -->` on the red night so the bisect finds the right issue.
- 2026-10-30 — **The nightly runs its model-free stages first and will not spend a live call after
  one of them fails (#2096)**: `check` and the fake-backend missions used to run beside `soak` and
  `live`, so a broken deterministic case was discovered only after the soak had spent up to 300
  model calls and the live tests more. A new `preflight` job needs both of them, records what they
  proved as one receipt — `stage`, `started_at`, `spent_calls` (always 0: no stage here calls a
  model), `skipped_reason` and an `artifact_digest` over the stage results — publishes it as the
  `preflight-<run>-<attempt>` artifact, and writes the stage chain into the run summary and the
  night's report. `soak` and `live` now require its success, and `report` and `tag` list it, so a
  skipped or failed preflight is a non-success stage the tag job already refuses to tag on. A stage
  that never ran reads `missing` and is `BLOCKED`, never green — distinct from a stage the owner
  turned off with `SOAK_NIGHTLY=false`, which still yields today's green `check`-only night. The
  standard's deterministic-job allowance now states the ordering and the receipt (§11.2).
- 2026-10-30 — **A red nightly now holds feature merges (#2067)**: `scripts/ci_nightly.py`
  maintains one open state issue titled `Nightly red streak (<n>)` with label `nightly/red`. A red
  *scheduled* night (hp-laptop's `night=true` dispatch or the workflow's own `schedule`) raises the
  streak; a cancelled duplicate or a skipped night does not count, while `timed_out` and
  `startup_failure` do. After two consecutive red nights, or at once when the latest red night
  failed `soak` or `live`, `scripts/ci_merge.py` holds PRs labelled `type/feature`,
  `type/enhancement`, `new feature` and `type/perf`; bug fixes, docs, tests, CI and
  `priority/critical` security fixes still merge. A green full night (check, soak and live ran and
  passed) closes the state; a hand-run green lifts it only with `<!-- ppma-nightly:verified -->`
  from a person. The owner releases one merge with `pr/hold-override`: the merger checks the label's
  author is the owner account, posts one audit comment naming the override and streak, and removes
  the label after the merge. A state-read API error fails open with a `::warning::`; a malformed
  state fails closed for the throttle decision only. The state is re-read before each throttled
  merge, and `--dry-run` prints every held PR with its reason.
- 2026-10-30 — **The opencode-review catalog lists only models the gateway key can serve (#2134)**:
  on 2026-10-29 the csi-relay upstream key lost its `DeepSeek-V4.1-Flash` grant (the 403 body:
  `key not allowed to access model … can only access models=['pool_0030']`), which broke the
  nightly soak/live lanes until `SOAK_MODEL` pointed at `DeepSeek-V4.1-Flash-1017`. The dead bare
  name stayed selectable in `tools/opencode-review/config/opencode.json`'s `provider.csi.models`
  catalog, so `tools/opencode-review` now lists only models the key actually serves.
- 2026-10-30 — **The release gate can read authenticated evidence (#1288)**: `collected_evidence` no longer returns nothing. A new reader (`scripts/ci_release_evidence.py`) lists the repository's Actions artifacts, keeps `#988` e2e receipts and `manual-signoff-<sha>-<platform>` documents, authenticates each archive against the digest the API reported, drops anything bound to another SHA or manifest digest, and judges what survives with the checked-in matrix at the frozen SHA. The manual sign-off gains its only producer, the owner-only `.github/workflows/manual-signoff.yml`. No release is authorized by this: `RELEASE_POLICY` and `ci_cadence.release_evidence` still decide, and the reader can only leave a candidate BLOCKED. No product behaviour, contract or scenario case changed.
- 2026-10-30 — **Proposed release matrix includes Windows installation controls (#1288)**: a
  report-only v2 adds the SHA-bound desktop installation and controls checklist as a required
  Windows row; it does not authenticate sign-offs or authorize releases.
- 2026-10-30 — **The answer-shape checker names what it cannot check, and the local leg is not
  offered those shapes (#2117)**: `_schema.verifiable(schema)` walks `properties`, `items`,
  `prefixItems`, `additionalProperties`, the combinators, `not`, `$defs` and local `$ref`s and
  returns the asserted keywords the checker does not implement (`uniqueItems`, `minProperties`,
  `maxProperties`, `propertyNames`, `dependentRequired`, `contains`, `multipleOf`, and a `format`
  or `pattern` value it cannot read). `pattern` and the five Pydantic formats (`date-time`,
  `date`, `time`, `uuid`, `email`) are now enforced, so the common Pydantic shapes stay
  verifiable; anything else makes the router answer the ask with the API and count the new
  `unverifiable` reason, because a local answer it could not check would leave as a good answer
  and fail the mission at `model_validate` instead of being re-asked once. `pattern` is read the
  way its owner reads it (review F1): ECMA's `$` is the very end, so an unescaped `$` outside a
  character class is compiled as `\Z`, and a value ending in a newline is no longer accepted here
  only to be refused by the owning model.
- 2026-10-30 — **The local leg sizes itself from the machine, retries once, and times the
  inference (#2113; #2125; #2116; #2124)**: an unknown window is no longer sent as `num_ctx`
  4096 — Windows reads physical memory from the kernel (`GlobalMemoryStatusEx`), the native
  client asks the daemon for the model's own `context_length` once and omits `num_ctx` when
  nobody can size it, and the router makes no output-room claim for an unmeasured window
  instead of routing every background ask to the API. The local leg gets a retry level of its
  own (`LOCAL_RETRY`: two attempts, 1–2 s), so one dropped loopback call no longer moves the ask
  to the paid API; a queue timeout that would only re-queue behind the same send is not
  retryable, and the retry log names the error's type rather than its text. A latency span is
  the inference, not the wait for the serialized local slot, samples older than 15 minutes stop
  being evidence so a recovered engine comes back, and the router hands the adapter exactly the
  slice it measured (`max_seconds` stamped on every send, and the adapter's default timeout
  follows it) instead of cutting a 300 s window at 120 s.
- 2026-10-30 — **The roster never picks an engine that is certain to refuse a capped dispatch
  (#2118)**: with a hard cost ceiling on the dispatch (`Budget.max_cost_usd`, the conservative form
  the Core uses for an unattended Worker), a `claude-code` slot was chosen ahead of a money-termed
  `openai` slot and refused the ask before sending, which the harness then reported as a model
  failure against an engine that was never asked. The roster now reads the same fact the adapters
  state at their own edge — only an `openai` slot bounds what one attempt is billed — and drops a
  candidate that cannot honour the ceiling before the choice, together with one whose ask would
  carry no ledger terms at all (`MoneyPolicy` configured and the dispatch's Space named, the same
  question the harness asks when it builds the ask). When nothing checked in can serve, the result
  is `BUDGET_EXCEEDED` naming the reason, nothing is sent, and the Core's rule-based fallback
  decides; `capabilities()` says so too, so a ceiling no engine can honour is visible before a
  mission is started. Without a ceiling the choice is unchanged, the text-only A2A route keeps its
  #807 behaviour, and `refuse_unverified_hard_cost` still stands as the ADR-0028 B2 guarantee.
  The refusal asks exactly what the choice asks (review F1): the checked-in, available, cleared,
  known-kind set is computed once and shared, so a slot `choose` would have discarded cannot keep
  a capped dispatch from being refused, and an engine uncleared for the dispatch's sensitivity is
  a trust decision the fallback answers rather than a cost refusal it is blamed for.
- 2026-10-30 — **Weekly alias audit refuses rollover snapshots (#1284)**: `promotion.json` now brackets its two read-only `latest-weekly-pass` samples with complete immutable Weekly ref inventories; a changed checkpoint, revoked repository access or annotated alias is `BLOCKED` instead of a misleading absent/stale claim. The GraphQL CAS writer remains disconnected, and no release decision or tag/ref is changed.
- 2026-10-30 — **CAS confirmation namespace race guard (#1284)**: disconnected GraphQL CAS now brackets its final pointer sample with two complete, authenticated Weekly ref inventories and blocks a concurrent checkpoint addition, including duplicate no-write events. Strict zero-network negatives added; production CAS remains disabled and no release gate changes.
- 2026-10-30 — **Weekly checkpoint creation receipts distinguish confirmed writes from concurrent retries (#1284)**: `checkpoint.json.created` is true only after an acknowledged GitHub ref POST; an idempotent PASS after a duplicate 422 or lost response records the existing immutable rollback ref without falsely claiming this observer created it. Offline race and lost-response cases cover the distinction. No pointer, release gate, tag policy or workflow trigger changed.
- 2026-10-30 — **The Weekly's install pre-fetch asks curl whether it knows
  `--retry-all-errors` before using it, and its artifact no longer carries the raw soak report
  (#2029)**: the flag that retries a dropped TLS stream (#1922) exists only from curl 7.71, and an
  older binary refuses the option while parsing — before any transfer — so on such a runner all
  three install-feeding fetches (the API tree, Electron's `SHASUMS256.txt` and the mirror zip)
  failed instantly and the install case was `BLOCKED` every week, the exact failure the flag was
  added to prevent. They now follow `scripts/install.sh`'s own probe (`curl --retry-all-errors
  --version`, which parses the options and exits without a transfer) and pass `$RETRY_ALL`, empty
  when the local curl is too old; the run log says which of the two it got, and the missions-weekly
  candidate fetch uses the same probe. The step named "no raw model transcripts" also used to upload
  `weekly-soak/*.json` untouched, so a failing check's `details` could carry seeded request or model
  text into a 30-day artifact; a step before the upload now writes a bounded copy — every number and
  verdict kept, every string flattened and capped, containers capped — and only that copy is
  published, so the guarantee the step advertises holds.
- 2026-10-30 — **Weekly alias inventory is explicit and fail-closed (#1284)**: the read-only `promotion.json` now reports `latest-weekly-pass` separately from the immutable `weekly-YYYY-MM-DD` checkpoint. A missing alias is `BLOCKED`, a mismatched alias is `STALE`, malformed or changing reads are `BLOCKED`, and even a matching alias is only `RECORDED_UNVERIFIED`, never a release PASS. Strict offline tests cover absence, matching, stale, malformed and concurrent observations. This does **not** connect the GraphQL CAS writer, move a ref, authorize a stable release, or replace #1288 physical matrix and human sign-off.
- 2026-10-30 — **GraphQL CAS groundwork for Weekly rollback alias (#1284)**: `scripts/ci_cadence_pointer_cas.py` stages a one-shot, server-atomic `updateRefs` beforeOid adapter with strict offline concurrent-writer and lost-reply refusals, repository-identity-bound pre/post observations, and a narrow transport error contract that does not mask programming errors, padded legacy GitHub node IDs, and a bounded second pointer read that rejects concurrent confirmation races. It has no production caller or HTTP transport, moves no pointer, and does not authorize a release; the immutable Weekly checkpoint remains the source of truth.
- 2026-10-30 — Weekly runtime recovery cases — outage, delivery and crash edges (#2048)

  - 2026-10-30 — **Weekly runtime-recovery cases authored for the #2048 checkpoint**: `runtime-engine-outage` and `runtime-delivery-recovery` seed the `runtime` family with three probation weekly cases on the new `runtime_entrypoint.py::run_case` — a 429-bursting gateway retried inside HyperAgent's one bounded retry level with the engine still connected (`gateway-429-retries-connected`), a SIGKILL mid-ingest that records and decides the accepted event exactly once (`crash-mid-ingest-loses-nothing`), and a dead engine that parks a posted event until the saved engine's restore decides it without a restart (`outage-pending-then-restored`). The entrypoint builds the default path over real SQLite on the configured engine seam, switches engines through the real `PUT /_local/engines/main` route and EngineManager, restarts on per-generation event loops (graceful, and kill with no shutdown so in-flight asks die as in a real crash), injects faults only at the checked-in `EngineManager._build` seam, and merges every generation's ledger so a crashed generation's accepted work is neither lost nor double-counted. Everything runs offline on the D7 fake row at zero calls and is refused before any build when the case declares something it cannot run faithfully; the physical Weekly receipt stays with the report-only lane.
- 2026-10-30 — **An OpenCode answer round wakes the gate once (#2150)**: a PR conversation
  comment wakes `Gate queue`'s `auto` and `merge` only when it carries
  `<!-- ppma-gate:evaluate -->`, and only a posted comment: edits and deletions start no run.
  Plain `F<n>: <fix or reason>` answers and resolved threads are evidence and wake nothing, so
  answering a review costs one evaluation and one merger pass instead of one per reply; the
  author closes the round with one summary comment carrying the marker, which may hold every
  answer as a markdown list. The 15-minute sweep and the
  manual dispatch remain the fallbacks, what counts as an answer is unchanged, and a marker with
  findings still unanswered leaves `merge-gate` pending. ADR-0021 Amendment 21 records why the
  per-comment wake was narrowed.
- 2026-10-31 — **The live moved-reminder Friday assertion is anchored before the second request and accepts both Friday readings (#2154)**: `test_a_moved_reminder_follows_the_commitment` formerly computed the expected date after inference and settle loops, which could cross local midnight. It now reads PPMA's timezone before the conversation, captures the speaking day immediately before the move request, and accepts today or next Friday only when that request is made on a Friday. The original Saturday reminder is not accepted as a move. The previous 2026-10-30 Weekly run (41021263989) failed on the old Friday assertion. This change has not yet been validated by a fresh physical `make live` run; remote PR CI and latest-HEAD OpenCode must re-evaluate it before normal Gate Queue merge.
- 2026-10-31 — **What is now true (#2155)**: The read-only Weekly proof observer no longer fails red when it validly observes a FAIL/BLOCKED source lane: `ci_weekly_proof.main()` returns zero after publishing a valid FAIL/BLOCKED observation, so the verdict lives in `proof.json` rather than duplicating the source failure into a `Workflow failed outside a PR` issue. The verify step has no `continue-on-error`: unexpected verifier crashes and caught API, listing or ZIP-parse failures still fail the job, while the fallback replaces any untrusted receipt with BLOCKED for audit without masking the red verifier job. The private observer-error marker is removed before publishing the receipt; a valid negative source verdict remains a completed observation.
- 2026-10-31 — **A mission artifact is found by its file name, not only its workspace path
  (#1388)**: `core.artifacts.MissionArtifacts.recent` matches a file the turn names as a whole
  name — its stored workspace-relative path first, then its own file name — so a report saved
  under `reports/brief.md` still answers "where is brief.md?" once it leaves the fifty-dispatch
  recency window, `update.md` no longer counts as naming `date.md`, and an unspaced turn such as
  `meeting-brief.md的链接` still names the file. The rest of #1388 landed earlier (PR #1390, main
  via #1477): bounded committed-artifact context in request-box replies, the authenticated loopback
  download route, and the Feed's download buttons. Offline regression:
  `tests/core/test_artifacts.py`.
