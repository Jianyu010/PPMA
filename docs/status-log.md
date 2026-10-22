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
- 2026-10-15 — **Failed dispatch diagnostics (#253):** rejected results keep a bounded harness
  report, evidence, worker log and Gate verdict in the dispatch record and demo ledger. Worker
  rejection removes effects while preserving diagnostic text. `/_demo/status.failed_dispatches`
  lists the latest 20 failures independently of the activity window. North schemas are unchanged.
  Scooped into `route-a/real-model` with #303: the v0 Core's mission-report handler keeps the same
  `diagnostics` on a failed dispatch record (the mission outcome stands in for the Gate verdict).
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
- 2026-10-22 — **Obsidian has a read-only local-vault connector (#1000)**: the standalone App SDK
  app watches only explicitly selected Markdown roots, emits debounced and deduplicated changes
  with link provenance, and persists the cursor with its outbox events. Excerpts are opt-in and
  personal-flow labelled; Windows real-vault acceptance remains required.
