# Linkie Architecture — current PPMA implementation

The product is named **Linkie** from 2026-11-02. This document continues to describe the
existing implementation and its accepted boundaries. `ppma` technical identifiers remain
unchanged. The [transition roadmap](docs/linkie-roadmap.md) describes the proposed modular
refactor; its target layout is not a description of code that already runs.

**PPMA — Persistent Proactive Management Agent.** This file is the map: the whole system at component
level (§2), then each component (§3), memory, surface, action, boundaries, invariants and the code map.
Built vs planned is marked per component. It descends from `docs/vision/ppma-architecture-zh.md`
(2025-09-25, now historical). Where this file and an accepted ADR disagree, the ADR wins.

**"Core" means the Epistemic Core** (`ppma.core` after #186). "PPMA core" is not a component: it is
the product metaphor, PPMA as the second brain at the core of a user's services. The picture's big
box is simply "PPMA".

**Names (decided 2026-10-13, #173).** Some component names and boundaries were decided by the owner
before their ADRs are written. They are marked *ADR pending* with their issue. Until the code is
renamed, each component lists the packages it lives in today.

## 1. The idea in one paragraph

PPMA is built memory-first. Memory maintenance is about 90% of the work; acting is the remaining
10%, and acting is only as good as the surface it reads. Anything that happens is an **event**; each
event propagates through memory and the surface, and PPMA acts proactively when the surface changes.
Goal-seeking agents remain, but as **bounded missions PPMA launches**, sandboxed, whose outputs are only
proposals until PPMA's Epistemic Core accepts them.

```
apps → /messages → doorbell/router → intake filter → Ingestor [gate → extract → jurisdiction] → commit
      → wake (surface change, answer, plan step, until, batch) → Commander → commit → delivery → apps
      ↺ outcomes and answers return as events; mission reports return through the Ingestor
```

**Skeleton and extension points.** Everything that does the work is an extension point: an in-process
Python Protocol implemented by a module and registered in `bootstrap`.

| Fixed skeleton (kernel) | Extension points (the work) |
|---|---|
| the ledger · the Ingestor's stage order gate → extract → jurisdiction · the entry shape and the nine primitives · the one `ask` boundary · the single commit path · the fixed Core rules · the north contract | apps (via manifest, at runtime, no code) · agents behind `ask` · storage adapters · categories, verbs and usage instructions as plug-ins · suite guides (data) · lanes and profiles |

## 2. System map

![PPMA system map](docs/architecture/system-map.svg)

The first panel is component level only. Outside parties point at PPMA as a whole; where they sit
hints at the component or port closest to them.

The second panel follows one trigger into a running mission (#1030, ADR-0044). Three things the
component map cannot show are drawn there:

- **The subscription rule source is the commit.** Core commits a mission's routes the way it
  commits filters, and both arrive on one committed channel, so nothing acts on a rule the Core
  does not have. They are not applied at the ingress: the doorbell records the fact and wakes
  route scanning, and the IntakeFilter screens the event afterwards, so the panel's "Runtime
  ingress" only records and routes.
- **A subscribed event is copied, not diverted.** It enters the Missions mailbox and still
  continues to the IntakeFilter and the Core: memory stays complete and the Commander does not
  react to the same event twice.
- **The task record stays in Core.** The committed `MissionTask` owns lifecycle, epoch, revision,
  scopes and binding, and the Core's Worker holds the work checkpoint and transcript, so there is
  no second source of truth. Missions' `task_manager` runs that record's transitions and only
  caches committed state; running the mission is the executor's job — the Missions worker
  (`missions/worker.py`) calling HyperAgent. The two boxes the plan called "proxy" are named for
  their jobs: Missions mailbox and Core facade. The lifecycle `task_manager` transitions belongs
  to the `MissionTask`, not to Missions.

### 2.1 The four directions

| Side | What is there | What it means | Interface | Status |
|---|---|---|---|---|
| **North** | Apps: native apps (App SDK), or existing third-party apps through `ppma-bridge` connectors | The user's world: facts in, commands out | **North contract v0** (`docs/contract.md`), public and versioned | Built; bridge planned (#137) |
| **West** | Agents that *consult* PPMA (a chat agent, the user's assistant) | Read-only use of memory; what they do comes back as ordinary events from the north (ADR-0020) | Memory views, `explain`, `recall` (planned), exposed over MCP | Views and `explain` built; `recall` and MCP planned (#94) |
| **East** | Third-party agents (Claude Code, Codex, opencode, JiuwenSwarm, …) | Work PPMA *delegates*: autonomous, bounded, results are proposals | HyperAgent's `Harness` port, called by Missions | One bounded call per dispatch (ADR-0022); with live Claude Code, a confined process per mission (#164); a JiuwenSwarm gateway over A2A, text-only (#807); containers planned |
| **South** | Model vendors (LLM, VLM, JEV); storage backends (SQLite; Mem0-like systems only as a derived index) | What PPMA *runs on*: no autonomy, called and answered | HyperAgent's `ask` port; Storage ports | Built (fake, record/replay, headless Claude Code, OpenAI-compatible, a JiuwenSwarm gateway over A2A as one bounded ask; SQLite) |

**How other software plugs in.** As an app (north: the contract, or a bridge connector), as a
consulting agent (west: read-only memory), or as an engine (south/east: an adapter behind a
HyperAgent or Storage port). Only the north contract is a published, versioned API today; the west
door will be the second. The south and east ports stay internal and unversioned.

### 2.2 Components

| Component | Job in one line | Package | Status |
|---|---|---|---|
| **API** | HTTP + SSE binding of the north contract (and later the west door); no logic | `api/` | Built |
| **Runtime** | When and in what order: doorbell, System-1 triage, lanes, timers, delivery | `runtime/` | Built |
| **Epistemic Core** | What PPMA believes and decides: the Ingestor, the Commander, calibration, commit, views; its pure **surface** module holds the entry shape and the only memory rules | `core/` (surface: `core/surface/`) | Built (v0) |
| **Missions** | Delegated work that can live for days: lifecycle, sandbox, supervision, routed inputs, staging of proposals | `missions/` (scope: ADR-0029, #169; tracker #172) | Bounded dispatches and opt-in adaptive watches built (#170); full restart reconciliation remains #171 |
| **Storage** | Thin translation layer to storage backends: ledger, state, files, index; mechanical guarantees only | `storage/` (`ports/` + `adapters/`) | Built (memory, SQLite) |
| **HyperAgent** | PPMA's one formatted interface to every AI entity: model vendors (south) and third-party agents (east) | `hyper_agent/` (`ports/` + `adapters/`) | Ports and first adapters built; tracker #162, ADR-0028 |
| **Common** | Types that cross a component boundary, Protocols, domain-free utilities; does no work | `common/` (`profiling`, `trace`, `version`; the rest with #152) | Build version built (#1262); the profiling port built (#1530); the rest planned (#152) |

Also in this repo, outside `src/ppma`: `contracts/` (the published north contract), `conformance/`
(black-box contract tests against any backend URL), the `bridge/` package
(`ppma-bridge`: linking today; the inbox and the vault planned; imports only `ppma_contracts`,
#137), and `connectors/`: one package per existing app (`connectors/eventkit`: macOS Calendar and
Reminders, #402), each importing only `ppma_contracts`; nothing in `ppma` or the bridge imports a
connector (layout proposed on #391).

**Composition root.** `bootstrap/` is not a component box. It is the one place that chooses which
concrete parts run (fake, SQLite, an LLM adapter; selected by `--profile`) and connects them. The
core may never import adapters (invariant 6), so something above it must build them and hand them
in. Under #152 it becomes the only module that imports implementations from more than one component.

**Bridge roles** (#137). A *connector* is the format layer for one existing app. The *App SDK*
(contract client, executor: policy, at-most-once execution, outcomes, expiry) is the library every
app uses, native or bridged. The *bridge host* is one process that runs connectors, the shared inbox
(an ordinary app PPMA learns to target, ADR-0018) and the token vault. To PPMA each connector is an
independent app with its own manifest and app id. Connectors are packages the bridge discovers
through the `ppma.connectors` entry-point group. An install ships their wheels without installing
them, and the owner adds one from the GUI, which installs it into the bridge's data directory (#543).
A stable install can also add the connectors its own release carries, signed (Ed25519, key on the
release runner) and checked against the public key the bridge ships.

The Git & GitHub connector provides read-only, authenticated GitHub directory and UTF-8
file-window tools to the Core through its north manifest (#1536). This is not a local filesystem
mount: a dispatched HyperAgent mission still needs its own explicitly provisioned, isolated
worktree if it must build or test code.

Standalone connectors run as their own tools rather than inside the bridge. `connectors/code`
(Git & GitHub) supports macOS and Windows; macOS uses a LaunchAgent and Windows a per-user
Scheduled Task. `connectors/eventkit` uses Apple EventKit and remains macOS-only. `connectors/obsidian`
(#1000, #1521) is an explicitly selected Markdown-vault sensor; it supports Windows and other
hosts, labels its events `personal`, and keeps excerpts and write tools off unless the owner opts
in to each separately. Its write-enabled manifest exposes bounded create/update only. Its vaults are
a saved list in its data dir that `--vault` adds to and that PPMA's app card edits through the
Git connector's `/_ppma/folders` shape (#1702); the write tools name the vaults selected now, so a
change re-sends the manifest (`AppRuntime.replace_manifest`, `NativePairing.update_manifest`). `connectors/anki`
(#1002) reads review outcomes from decks the owner names, through the local AnkiConnect add-on on
loopback: it labels its events `personal`, reports scheduling numbers and tags but never card text,
and exposes `anki.add_note` only with `--allow-writes`, where every write is confirmed first and
verified in the collection before its outcome claims success.

`connectors/feishu` (#995, #1524) is a standalone Feishu/Lark connector that runs wherever the
owner starts it. It reads the text messages of the chats its own self-built app was added to,
labels them `personal`, and exposes exactly one write: `feishu.send_text`, `effect: send`, so every
message is asked before it leaves and posts as the app's own bot identity (`acts_as:
own_account`), never as the person. A send carries the command id as the provider's idempotency
`uuid`, records its attempt before the message can leave, and settles an interrupted or ambiguous
send from the chat's history — never by sending again.

### 2.3 Interfaces between components

In-process calls today. The arrows are allowed directions; under #152 each becomes a Protocol in
`common`, wired by `bootstrap`.

```
API ──────► Runtime     doorbell.ingest(space, batch, source_app) → IngestResult
                        delivery.stream(space, app, after) → ledger entries
API ──────► Core        register_manifest(manifest); views: memory_view · dispatch · explanation
                        issue_app_token · revoke_app_tokens · app_for_token (ADR-0030)
Runtime ──► Core        core.ingest(message)                   record an accepted message
                        core.handle(trigger, profile) → Handled{ActivationDecision}
                        triggers: Event · UserMessage · Timer · DispatchResult · SurfaceChanged
                                  · Continuation (owed ingestion, #405)
Core ─────► Runtime     ActivationDecision {NOOP | UPDATE_STATE | ISSUE_COMMAND | DISPATCH}
                        + committed timer intents (the scheduler reads them back from state)
Runtime ──► Missions    start a mission (envelope from the decision) → staged result
                        → back to the Core as a DispatchResultTrigger; the envelope carries
                        the mission's Worker transcript, read from Core state (ADR-0041)
Missions ─► HyperAgent  Harness.run(envelope) → DispatchResult
Core ─────► HyperAgent  ask (one request shape; text, JSON-schema or closed-option answers)
Core ─────► Storage     read ports (everyone reads); write ports from commit only (invariant 3)
Runtime ──► Storage     read ports (ledger follow for /stream, timer reconciliation)
```

**Diagnostics ride along.** One capability crosses these arrows without adding an arrow: `bootstrap`
builds a single `ProfilingWiring` (the `Profiler` Protocol from `common/profiling.py` plus the
usage-provenance choice) and hands the same value to Runtime, Core, HyperAgent and Missions. A
component calls the Protocol it was handed and never imports the collector; the default is
`NO_PROFILING`, so a component built anywhere else pays one attribute read. This breaks no layer:
`common` still imports nothing, and no component imports another (#1530, ADR-0048,
`docs/specs/internal-profiling.md`).

### 2.4 Processes

**One process today.** `ppma serve` runs API, Runtime, Epistemic Core, Missions, HyperAgent's side
of each call and the storage adapters together, as async tasks on lanes; SQLite is a library writing
a file. Separate processes are the apps, the bridge (when built), remote model vendors and agent
child processes: headless Claude Code, and with it each mission's tool-using agent, which runs in an
OS sandbox that walls it off from PPMA's config and data dirs (#164). Between PPMA's own
components the separation is functional, enforced by import rules, not by process walls.

Planned splits, each cheap once components are reached through Protocols (#152):

| Split | Why | Issue |
|---|---|---|
| Missions in a container (a process in an OS sandbox since #164) | A tool-using third-party agent must not run inside PPMA; invariant 4 is only as strong as that wall | #164 |
| Local engines (S1, VLM) as their own servers; HyperAgent is the client | GPU resources, latency, and health data that never leaves the machine | #165 |
| A separate API front | Only when PPMA serves many users | #166 |

### 2.5 Where does X go?

| If you are adding… | It goes in |
|---|---|
| A new kind of thing PPMA should remember or notice | A category or verb plug-in (namespaced, registered by the suite; ADR-0025), never a Core change |
| Domain maths (kcal, free slots, anomalies) | The app, or its connector (from that app's own data only) |
| Deciding auto-execute vs ask the user | Whoever executes the command: the app, or the bridge executor (policy table, ADR-0006) |
| How confident a command is | Epistemic Core, `calibration` |
| Which app a command targets | Epistemic Core, action phase; learned playbook memory (ADR-0018) |
| Whether PPMA may do a piece of an app's work | The app reports who holds it (`app.holder`); Epistemic Core, rule 15 (`core/commander/holding.py`, ADR-0039); the owner's `take_open` per app |
| Whether a connector may write outside PPMA's own space | The owner's per-target switch (`core/facade/write_scope.py`, `/v0/spaces/{space}/write-scope`, ADR-0037 Amendment 1); the connector reads it and refuses writes to a target that is off |
| What may leave PPMA, and to whom | Epistemic Core, `core/flow` (flow policy, ADR-0033, rule 13), re-checked by the bridge (planned); toward engines, HyperAgent trust levels (#159) |
| Signing in to Google or Strava | The bridge's vault |
| Showing the user a question | The inbox app, or any app that renders `ui.*` itself |
| An LLM, VLM or JEV call | A HyperAgent port plus an adapter |
| Work that runs for minutes or days | A mission (Missions), started by a DISPATCH decision |
| A chat with the user | An outside agent using the west door (ADR-0020) |
| A raw photo or file | The owning app; PPMA keeps a `ResourceRef` |
| When something runs | Runtime: lanes and scheduler, driven by committed timer intents |
| A new storage backend | Storage: an adapter behind the existing ports |
| A measurement of how long a stage took, or what one real call spent | `common/profiling.py`'s port called at the stage's own entry, one name from `SPAN_NAMES`; `bootstrap` owns the collector, the log and the switch (ADR-0048) |

## 3. Components

### API — `src/ppma/api/` (Built)

FastAPI binding of the north contract (`docs/contract.md` §8). Thin: validates with `ppma_contracts`
models, hands events to the Runtime doorbell, serves snapshot reads and streams SSE. No domain logic.

**Auth v0** (`api/auth.py`, ADR-0030) sits behind the `Authenticator` port, wired by `bootstrap`
(`ppma serve --auth dev|strict`). A token resolves to a `Principal`: the **owner** (the
per-install owner token, `PPMA_OWNER_TOKEN` or `~/.config/ppma/setup-token`, read by
`owner_token()`), an **app** (a token the Core minted and has not revoked; looked up through
`Core.app_for_token`), or, under the default dev auth, `DEV` (the owner and every app). Owner-only
routes: memory views, dispatches, explain, converse and `POST`/`DELETE /v0/apps/{app}/token`. An
app posts, streams and updates its manifest only as itself; the API hands the principal's app to
`Doorbell.ingest`, which rejects a batch with a foreign `source.app` (403) before anything is
recorded. The `/_local` observation routes (`api/local.py`: ledger, status, settle; ADR-0031)
serve loopback clients and the owner only. `api/owner_client.py` is the same surface from the
other side: the client `ppma deliveries` and `ppma promote` use, so a terminal action is the one
request the GUI would make, with the token the server was started with (#2229).

It also serves **PPMA's own GUI** (`api/gui.py`, static files in `api/gui_assets/`) at `/app/`: the
feed, model setup, linked apps and import. Model setup saves named API connections — a name, base
URL, model and its own keychain entry per endpoint, listed above each slot and claimed by
`POST /_local/engines/{slot}/activate-profile`, never by saving (#1464); what a slot runs is read
back from the server, so the selector is always a draft. **Import is live** (`api/imports.py`,
#354): PPMA keeps
uploaded files content-addressed in the data directory (`storage/adapters/files.py`, through
`Core.store_file`, the Committer's only non-state write) and posts them as one import session of
the app `files` on the doorbell (`import.item` per file, `files://sha256/<hex>` as its resource).
The agents read such a URI through the file store's resolver that `bootstrap` hands them
(`_media.resolve_attachments`, inlined up to 20 MB). Attachment bytes reach a model once, as the
attachment; the `EVENT`/`CHUNK` blocks name an inline `data:` resource by type and size, and a
picture the agent can see comes with a generic "say what is in it" instruction (#370). The GUI is a client like any other (HTTP only, through
`js/client.js`); the Electron shell in `desktop/` opens it (ADR-0027, `docs/specs/ppma-app.md`).
The page is the owner: it sends the owner token as `X-PPMA-Setup-Token` and as the bearer, and the
shell starts a new install's sidecar with `--auth strict` (`desktop/sidecar.js`).

### Runtime — `src/ppma/runtime/` (Built)

The persistent, doorbell-triggered daemon.

- **Doorbell & ingress** — validates app event batches before recording (ledger sequence, dedupe on
  `id`), checks every message's `source.app` against the caller's app (ADR-0030, 403 `forbidden`)
  and enforces ingress rules (`check_inbound`) before anything is recorded (ADR-0011), then routes
  new events to lanes. Internal timers and dispatch results enter lanes as typed triggers; they do not
  pass the app-message doorbell.
- **Intake filter** (`runtime/filter.py`, ADR-0042) — screens every app event routed to the
  background lane against the space's active intake filters (model-free patterns: app, type,
  sender, list, labels, repo, kind). A match is held: the Core records a decision naming the filter
  and counts it, and the event is never queued, so no model sees it; one match in 25 goes through
  as the filter's probe. The filters are Core state the Commander installs and lifts (`filters[]`
  beside `plans[]`, `core/commander/filter_ops.py`), each resting on the gate's own noise
  verdicts on its pattern (`core/filters.py`, counted by `core/facade/filtering.py`); a lift reads
  the newest held events again. A filter the user asks for (ADR-0042 Amendment 1) rests on their
  request instead, may name a whole app (`code:*`), has no probe, is pinned (only the user's word
  lifts it) and is told to them in the Core's own words. The owner sees every filter in the GUI's
  *Configure app*, under the app it belongs to, and stops one directly
  (`POST /_local/filters/{id}/lift`, `Filtering.lift`: one decision through the Committer, no
  model call; ADR-0042 Amendment 2).
- **Router** — sorts recorded messages into lanes by kind; no model call (whether an event matters
  is the Ingestor's gate, ADR-0026). `user.*` events are never triaged away: a user is waiting, so
  they go to the `interactive` lane. The built-in inbox's human `ui.ask` answers and dismissals
  (`command.outcome` with `path: asked` and `status: executed` or `dismissed`) also use
  `interactive`; its automatic, expired and failed outcomes still use `background`.
  An app event recorded during an open import session goes to no lane (batch intake reads it
  from the ledger when the session closes).
- **Lanes** — separate queues, each with its own concurrency and budget profile: `interactive`,
  `background`, `dispatches`. Queueing policy lives here, never in the Core (ADR-0009).
  For #688 diagnosis, dequeue emits `lane dequeued` at INFO for all `interactive` work and
  background/dispatch work that waited at least one second. The log includes lane, trigger
  class, a 16-hex-character SHA-256 prefix of its trigger ID (when available) and monotonic
  `wait_s`. Raw app-chosen IDs, message text, payloads and prompts never enter these logs,
  and diagnostic failures never affect lane processing. This distinguishes queue delay from
  `core ask completed` wall time; it does not alter priorities or record durable state.
  A lane's profile may be `urgent` (`interactive` is): the Core's per-space ingest lock, held
  across a judgment's model calls and every commit, then lets its events in before queued
  background work, never interrupting the holder (`core/facade/locks.py`, #688). A plain app
  event's gate and extract run before that lock, and the ready events of a space are judged by
  one `ingest.burst_jurisdiction` per burst of at most 8, in ledger order (#859,
  `core/facade/bursts.py`); a user event never joins a burst. Its answer names an entry another
  of its records creates as `record:<n>`, resolved as the verbs apply (#1330,
  `core/ingestor/record_refs.py`). An import's close, which holds
  the lock over every chunk, lets urgent work in between two chunk commits, so a request waits
  one chunk, not the whole import. Which lane is urgent stays the profile's choice.
- **Early wake and owed continuations (#405, off by default)** — an event whose gate verdict says
  the user is waiting stops at the gate, and the rest of its ingestion is handed back as a durable
  continuation (`ContinuationTrigger`) rather than run inline. The Runtime queues the surface
  change that runs the early Commander wake **first** and the continuation after it, with a reserved
  single-worker response lane: the early Commander wake finishes before extraction starts, while
  response capacity stays reserved, under the ordinary version checks and flow policy. `Runtime.start` re-queues
  what a restart still owes from the durable per-event progress record, in the same order (owed
  wakes, then owed continuations), so a crash between the gate and the ingestion loses neither the
  event nor the early answer. With `PPMA_FAST_EVENTS` off every event is one trigger and one
  commit, exactly as before.

- **Trigger failures** — a lane retries a *transient* south-port failure (`TransientInferenceError`:
  timeout, 429, dropped connection) with bounded exponential backoff measured on **wall time**
  (`retry_sleep`), never the domain sleeper a test may freeze; an attempt that already forwarded a reply delta is
  never retried (streaming a prefix twice would corrupt the client's reply). Any other exception
  (validation, `ReplayMiss`) is *permanent*. This is the trigger-level retry: one engine call is
  retried inside HyperAgent by the call policy (ADR-0028 §6), so with a live agent the lane makes
  only two attempts (`LLM_LANE_RETRY`), for outages longer than the policy's waits. Once retries
  are exhausted the Runtime records the failure through the Core (never a silent drop): a
  `ppma.trigger_failed` ledger event — rendered
  by the ledger tap as kind `failure` with the trigger, reason and time — and a NOOP decision whose
  rationale reads ``could not decide on X because Y`` (readable through `explain`). Every trigger
  keeps its decision, but identical failures (same space and reason, no 30-minute gap) form a run
  whose ledger event appears only at the 1st, 10th, 100th, … failure, with `repeats` and `since`
  (`core/failure_runs.py`, #955), so a refused backlog is not thousands of events. A committed
  timer is re-armed on a transient failure (at most 3 times per timer version; then the failure
  counts as permanent, so a persistent outage cannot re-fire it without end) and
  marked `failed` on a permanent one, so it is never stuck `pending`; only the version that fired
  is marked, never a newer reschedule of the same key; restart recovery skips `failed` timers. An app resending the same event id is
  still a duplicate (doorbell dedupe), so the recorded failure is how a lost event stays visible.
  **Engine-clearance exception (#560):** a `NotClearedError` from normal app-event intake
  additionally commits a `refusals/<event_id>` record with the engine, missing labels and the
  original failure decision. The owner can request a re-read of every eligible event (last seven
  days) from the home banner. The Core commits all the queued intents before Runtime schedules
  the original ledger messages on the background lane in bounded waves (25 at a time, so incoming
  app events are not starved); restart resubmits outstanding claims. The reread's decision names
  the original failure, and the claim becomes done in the same commit as the new intake (or
  refused again if permission still blocks it). A claimed event counts as pending, not missed,
  until its re-read finishes, so one click never re-queues the same events. Doorbell id dedupe
  and engine trust remain enforced; other permanent failures are not offered for re-reading.
- **Delivery** — `/stream?app=X` carries only commands targeted at X plus untargeted PPMA→App events
  (`ppma.*`). Stream delivery state is not durable (an app resumes with `Last-Event-ID`).
- **Timers** — every timer is committed state the Core writes in the decision that needs it:
  one expiry timer per issued command (due at `expires_at` plus the grace; when it fires
  unanswered the Core records `no_outcome`, ADR-0011), plan steps, `until` checks and import idle
  checks. The scheduler (`runtime/timers/scheduler.py`) reads them back, discards stale versions
  and re-arms pending ones after a restart. There is no in-memory timer.
- **Restart (ADR-0031)** — model-free. `Core.start` restores open import sessions, seeds
  plug-ins, marks a dispatch a restart interrupted failed, and catches up (`core/facade/catch_up.py`):
  plan steps and `until` checks that fell due while PPMA was down are marked `missed` (a recurring
  step re-armed at its next occurrence after now, an `until` re-checked a day later) and command
  expiries record the silence, in one commit per space that leaves one wake record, so the
  Commander wakes once. An import whose close was interrupted has its idle check set due now and
  resumes from its last committed chunk (first running the post-entry hooks that chunk's commit
  still owed, #373); a finished import never runs again. `Runtime.start` then
  re-arms the timers, routes again any accepted event no decision names (`core/facade/recovery.py`),
  re-queues the wake records, and runs again each dispatch a restart cut off: its record keeps the
  envelope and a run `attempt`, the new attempt reuses its sandbox, and after three cut-off attempts
  (or for a record with no kept envelope) it is marked failed (#171). Before any lane runs, it
  removes every workspace under `sandbox/` whose dispatch is final or unknown (#455).

The Runtime availability observer serializes polls separately from projection reads;
recording a transition through the doorbell does not hold the projection lock.
Local settle retries observation failures and cannot declare quiet while they persist.
The observation cursor is process-local, so startup reconstructs it from ledger history.

Runtime executes routing and lifecycle. It never decides domain truth or commits state.

**Profiles (ADR-0031).** `ppma serve` runs the **default path**: SQLite in the data directory
(`~/.local/share/ppma`: `ppma.sqlite`, `files/`, `sandbox/`, `cassettes/`, a lock file; `--data-dir` for tests),
the wall clock, ULIDs, every marked space recovered on start. `--profile fake` is the same Core on
in-memory stores with fresh state per boot (CI, conformance, app development). `--agent` picks the
agent behind every model question (`fake`, `claude-code`, `openai`) and `--inference
record|replay` wraps it in a cassette keyed by the exact request (a replay miss logs ERROR).
Every answer says where it came from: `record:<agent>` live, `replay:<agent>` from the cassette;
`record` starts a fresh cassette unless `--cassette-reuse`, and `/_local/status` counts live calls
against cassette hits (PPMA#324). `record` defaults to `<data dir>/cassettes/` and refuses a
path inside a git work tree unless `--synthetic` (PPMA#463). The
Core calibrates every command's confidence (`--calibration` loads the suite's priors, ADR-0013).

**Observation (`runtime/observe/`).** Read-only diagnostics behind `/_local/*`: the `LedgerTap`
renders committed records (it observes the commit stream; bounded per space), the
`ActivityBoard` (PPMA#116) records each trigger a lane hands to the Core and reads outstanding
commands and dispatches from state, `OwedAnswers` tracks commands a listening app has not
answered, and `FlowHolds` counts the `flow_hold` refs of committed decisions (rule 13's holds,
served with the tally's engine refusals as `/_local/status.flow`, #437). A refused ask (#559)
also commits a durable `ask_refusals/<decision_id>` record with its engine, level, missing
labels, task and the concerned trigger (the failed decision's basis names it too), pruning the
oldest records so at most 50 remain; `/_local/status`
reads the newest 50 per space and marks each still blocked or cleared against the current engine
trust, so the home screen's list survives a restart while the tally keeps the process counters.
`Runtime.settle` waits until lanes, running tasks and owed answers are quiet; a task
asleep on the `ParkingSleep` until a later deadline counts as parked. The `Exporter` (#462,
ADR-0035) writes the owner's readable copy of a space (`GET /_local/export`, `ppma export`): a
versioned zip of JSON and files read from one state snapshot, the ledger up to the head after it
and the files its events name (`docs/specs/export-format.md`). `SurfaceGrowth` (#953) reads the
`size` refs of decision records into UTC daily cohorts (`GET /_local/surface?days=N`): the last
and largest surface size, entries created and changed split by resistance level, of the entries a
model created the share whose reason began `new:` (#697, null when none was counted), the trims
with their before and after, and the current size, level and trim trigger (`surface/size`). None
of them writes state.

**Inference timing (#688).** The Core's common `Asks` boundary logs `core ask completed`
with task key, monotonic wall seconds, physical call count, input/output tokens, and an
ephemeral `token`. Failures (including cancellations) log elapsed seconds, exception class and
that same token. The Runtime sets it from the 16-hex SHA-256 trigger token logged by
`lane dequeued` (#707). **Commander surface wakes always use `token=none`** because
the Core may coalesce several pending causes after their triggers are queued: attributing
`command.decide` to one user request would be misleading. Concurrent direct requests are
isolated by `ContextVar`, cleared after Core handling. No prompt, context, attachment, user text, raw
message ID or exception message is logged by these diagnostics. Together with
`/_local/status` activity timings, this distinguishes lane queueing, model wall time and
the remaining commit/delivery interval without changing inference, retries or persisted state.

**Cache-reset attribution (#1380).** Two more no-prompt log lines say why a full-surface ask
paid for its prompt again. Each Codex Core ask on a session logs `codex session task=…
start=resume|fresh reason=… slot=…`, where the reason is one of `resumed`, `none` (no session
kept), `busy` (another ask of the same partition holds its session or its slot 0), `idle` (expired,
or swept as idle by another partition's ask), `max_turns`, `growth`, `delta` (the surface
rebased), `too_large` or `compacted`. A Core CLI ask runs in a stable cwd slot (#951), and a
codex session belongs to its slot; session-mode codex asks take the lowest free slot of **their
partition's own** directory (space, task, effort, labels and the representation; #1399, #1402,
#1979), so an ask of another partition, or one with no space (which opens no session), never
pushes one off its warm session. Each stable-layout render logs `surface layout render task=…
label=… reason=… appended=… log_lines=… base_tokens=…`, where the reason is `appended` or the
rebase cause: `first`, `idle`, `left` (an entry left the surface),
`settled` (answered open work settled), `costly` (rent or buy) or `long_log`. `core.surface`
stays pure: `SurfaceLayouts` hands a `LayoutRender` to an observer, and bootstrap logs it.

### Epistemic Core — `src/ppma/core/` (built; `{surface,plugins,skeleton,ingestor,commander,v0}/`)

The Core rebuilt around one idea (spec `docs/specs/epistemic-core-v0.md`, PPMA#256/#281): **the
surface is everything a model ever sees, and every model call goes through one boundary**,
`ask` (`hyper_agent/ports/ask.py`). It is the one Core (ADR-0025, ADR-0026): the legacy
Deliberation pipeline of ADR-0016–0019 was removed with #278 S1 (plan
`docs/plans/2026-10-16-main-swap.md`) and its memory kernel `core/memory/` with S2.
The implementation plan (`docs/plans/2026-10-16-core-v0-implementation.md`) is the map of the
modules and their record shapes; its §12 lists where the code deviates from the spec and why.

- **Surface** (`core/surface/`, pure) ─ an *entry* (claim, origin, confidence, tier, `until`,
  links, evidence as replicas) replaces the memory item and the hub; nine primitives enforce the
  only memory rules (ids exist, retired entries are read-only, origin comes from the event's real
  source, an app's or the user's own record changes only by them, the Core may retire attention);
  nine verbs are data over the primitives; ten categories are data the model reads; the external
  and internal surfaces are a derived split by confidence (default 0.5); rendering never shows a
  replica. Chunking and size measurement live here too.
- **Plug-ins** (`core/plugins/`) ─ categories, verbs, app usage instructions and the suite guide
  are state records in `SYSTEM_SPACE`, read on every call, extension-only (namespaced, never a
  built-in or another app's), each version a skeleton node (`register_plugin`, `--plugins`,
  `--suite-guide`).
- **Skeleton** (`core/skeleton/`) ─ the permanent record: a node per event, entry, decision,
  command, outcome, mission, plan and plug-in version with typed links and a one-line summary,
  written in the same commit as the change; `explain` reads it and returns a readable `summary`
  and `steps` (contract: additive).
- **Ingestor** (`core/ingestor/`) ─ gate → extract → jurisdiction → one commit per event, each
  stage one `ask`, except a `user.*` event that answers no command: one `ingest.intake` ask does
  both jobs (#858); `user.*`, outcomes and mission reports skip the gate; jurisdiction's verbs are
  validated against the primitives and the invalid ones dropped with their reason; batch intake
  (an import session) chunks the history and runs extract and jurisdiction per chunk; the trimming
  pass runs when the rendered surface passes the threshold (64k estimated tokens). With
  `PPMA_FAST_EVENTS` on (#405, off by default) a digest verdict the gate marked `fast` stops the
  run there: the commit records the verdict in a durable per-event progress record
  (`core/ingestor/progress.py`, `ingest/<event_id>`: the gate checkpoint, the early branch's
  status, the ingestion's status) and owes extract and jurisdiction as a continuation, which
  resumes from the checkpoint instead of asking the gate a second time. Every commit writes that
  progress record, with the setting on or off; with it off the record carries the ingestion's
  final status and no gate checkpoint or early branch, so nothing resumes it.
- **Commander** (`core/commander/`) ─ wakes on an external surface change, an answer or outcome
  (except a plain auto-shown notice, #721), a due plan step, an entry's `until`, or a finished batch; one `ask` with the surface, the open
  work, the tools (manifests, usage instructions, the standard `ui.*` commands) and the guide;
  with `PPMA_SURFACE_MENU` on, that ask carries a bounded menu beside the entries it expanded
  instead of the whole surface (`core/commander/reading.py`, #1767);
  per-command validation records an unknown tool as an unmet capability and issues the rest; with
  the menu reading on, an effect whose `about` or `premises` name an entry the menu only listed is
  withheld, because a preview is not the entry (#1767);
  `about` binds commands, dispatches and plans to entries; plans are committed timers (effect
  steps issue with no model call); the exit check decides keep, act or let go. An **early wake**
  (#405) is the same wake with bounded raw event content: a wake record whose kind is `fast_event` is
  decided on the gate's verdict alone, so `core/commander/allowlist.py` lets it issue only
  `ui.notify`, `ui.ask`, `resources.read` or a manifest tool declared `effect: none` — never a
  mutation, a brief, a plan or a dispatch, each recorded as unmet with its reason — and its
  emitted confidence comes from the calibrator's fast phase, with `phase` in the decision's basis.
  `core/commander/receipts.py` keeps one durable `receipts/<event_id>/<digest>` per effect an
  event caused, so the wake that follows the finished ingestion withholds an exact duplicate of
  what the early wake already issued, however settled its work record is by then.
- **Copied-content provenance** (`core/flow/content.py`, #448) supplements Commander bindings
  with visible entries whose complete claim, structured text value (at least eight characters),
  quoted span or measurement appears in command arguments/rationale or dispatch goal/context.
  Sources are transitive; dispatches carry them as engine sensitivity and persisted mission
  sources, and effect plans retain them for execution-time checks. Matched entries participate
  in optimistic validation. Normalization folds Unicode/case, surrounding punctuation and
  digit/letter spacing; apostrophes inside words are not quote delimiters. This deterministic
  safeguard does not detect paraphrases, inferred facts or short generic values. The URIs of
  work the target app reported, and their parts (`work_parts`), are not fingerprints for that
  app: they are its own information (#1764).
- **Flow policy** (`core/flow/`, ADR-0033) ─ every entry records the `(app, type)` of the events
  that shaped it; labels come from the manifests' `sensitivity` and the owner's labels (unknown
  counts as every sensitive label); the Commander withholds a command whose flow (its bound
  entries, the wake's entries, or the whole surface when it binds nothing) carries a label its
  target is not cleared for, and records an undecided pair as a pending flow (rule 13); a `ui.*`
  command to the app the waking event came in is not checked (ADR-0033 Amendment 1), nor is a
  `ui.*` command or plan step to the PPMA app's own `inbox` in the owner's space, the one it
  follows (Amendment 2, #609). A pair the owner pinned `limited` reduces the command instead
  (`core/flow/check.py`: keep the args whose schema property declares `x-ppma-carries: time` or
  `title`, drop the rest — no declaration means a value — and hold the whole command when a
  required arg would go, nothing would be left, or any pair is not `limited`), recorded as a
  `flow_reduced` basis ref only when the command is issued; an arg whose text copies surface
  content behind an uncleared label is dropped too (`core/flow/content.py`), and plan steps are
  reduced when they fire and again in that fire's commit, dropping what was recorded as copied at
  install (#446). The owner reads and pins clearances on `/v0/spaces/{space}/flow`
  (`core/facade/flow.py`); pinning a held or limited pair to `full` commits a `flow_cleared` wake,
  which the Runtime queues (`Runtime.wake_due`), so held work is decided again (#437).
- **Who holds the work** (ADR-0039, rule 15) ─ an `app.holder` report sets the holder record of
  the app's `commitment` for that `work` URI with no model call (`core/ingestor/holding.py`, pure
  transitions in `core/surface/holding.py`; only the Core or the entry's own app sets it). The
  Commander withholds an effect bound to work the user or someone else holds, asks once about a
  soft hold of the user's, and claims open or handed-over work first through the app's
  `holding: claim` tool (`core/commander/holding.py`); the claim's outcome wakes it. Explicit
  claim proposals cannot replace a pending claim or re-claim work PPMA already holds;
  this includes duplicate proposals within one decision (#2109). The app, not PPMA, settles a
  claim's race: a report caused by any claim command still in flight for the work reads as PPMA's
  and the claim the app names is the one in force, and an outcome the app never reported (a failed
  handler) is not a lost claim — the work is held until `CLAIM_RETRY` (15 minutes) passes, then
  rule 15 claims again, and the app's next report settles it (#2109, ADR-0039 Amendment 2).
  PPMA's own checks and lookups bind no held work and are not checked. The owner pins `take_open`
  per app on
  `/v0/spaces/{space}/holding` (`core/facade/holding_policy.py`).
- **Facade** (`core/facade/`) ─ `EpistemicCore` behind the `Core` Protocol the Runtime holds: one
  commit per handle with an optimistic version, wakes as `surface/wake/*` records consumed by the
  Commander's commit (coalescing and restart recovery follow from state), fired timers completed
  in their own commit, durable command expiries, import sessions resumable across a lane retry,
  `about_me` as the external surface, every failure contained and recorded (`ppma.trigger_failed`
  plus an explainable NOOP); every NOOP is a committed decision, so `explain` answers for each id
  the Runtime sees. `Core.start()` runs before the Runtime routes anything, on every generation:
  it restores the open-import flag from state and seeds the configured plug-ins. `handle` is the
  single entry point for every trigger (ADR-0009 as amended by ADR-0026); a handle returns what it
  still owes as typed triggers (`Handled.continuations()`, #405), which the Runtime queues, and
  `owed_continuations(space)` re-derives that from the progress records after a restart;
  `core/core.py` is the
  `Core` seam the Runtime and the API hold. `core/asking.py` is the Core's side of `ask`: the
  preamble, typed JSON asks, and the cost and answering agents per decision (`cost` and `model`
  basis refs, #368).
- **The user's timezone** (`core/user_zone.py`, `core/facade/zones.py`, #668) ─ storage stays
  UTC; each space holds `settings/timezone` (the zone the PPMA app detected, reported on every
  load so PPMA follows the user when they travel, and the zone the owner pinned, which wins; with
  neither, the host's zone). `handle` sets the space's zone for its trigger and `core/asking.py`
  writes every instant a model sees in that zone with its offset and tells the model to write
  times for the user in it. Owner routes: `/_local/timezone` (`api/timezone.py`).
- **The proactivity dial** (`core/proactivity.py`, `core/facade/proactivity.py`, #820) ─ how
  readily PPMA acts on its own, one owner setting per space (`settings/proactivity`), snapped to
  five levels: Off, Quiet, Balanced (the default, today's behavior), Active, Eager. Not a
  confidence threshold (emitted confidence is a calibrated prior, and auto-execute vs ask stays
  the app's, ADR-0006). A level sets which wake kinds reach `command.decide` (`facade/wake.py`
  holds the rest with no model call and records `proactivity/held/*`; at Off a plan's effect step
  is held too), one line of the decide framing, and the most asks in a row. A user request is
  answered at every level; the exit check runs at every level. Owner routes:
  `/_local/proactivity` (`api/proactivity.py`), with the last week's counts.
- **The write language** (`core/reply_language.py`, `core/facade/turns.py`, #931, #1024) ─ the
  language the user reads PPMA's own words in: the converse reply follows its turn and, since
  #1024, the Commander's `ui.*` texts follow the conversation. Both select over the same bounded
  ledger read (`facade/turns.py`: a `user.request` or a converse turn's user message), so they
  never disagree; the decide framing gains one language bullet only when the conversation is not
  English, so an English wake keeps the prompt it always had. Command arguments, ids and JSON
  property names are never translated.
- **Workers** (`core/workers/`, ADR-0041, #910; on by default since #918, `PPMA_WORKERS=off`
  turns them off and missions run fresh)
  ─ a checkpoint of mission work per exact work ID (an app's work URI, or `entry:<id>`): a
  partition it never crosses, an append-only transcript the next mission replays, the accepted
  handoff note and a watermark into the space's delta track. Records live at `workers/live/<key>`
  and the track at `workers/track/<n>`, written only by `core.commit`, on no surface. A delta is
  rendered once by `core/surface/delta.py` and says what changed ("is now Y (was Z)"). The
  track (`core/workers/track.py`, #912): while a Worker is live, `Committer.apply` adds one
  record per commit that changes the external surface, keyed to that commit's version and in
  the same transaction, with the changed entries' sources for rule 13; a reinforcement is no
  change. The same commit prunes what every live Worker's watermark is past. A dispatch carries
  its exact key (`DispatchRequest.work`, derived from its bound entries by `workers/bound.py`,
  never by a model) and a mission returns `report_for_worker`, `handoff_note` and
  `handoff_applied` on `DispatchResult` (#914). Routing (`core/workers/route.py`, #915), in
  the DISPATCH decision's own commit: the exact work key, else a unique `about` link from the bound
  entries one hop out (two, or one in another partition, is a conflict and goes fresh), else
  fresh; a work key with no Worker creates one with a base of the external entries linked to
  the work plus one hop (the whole surface when it is within 2× of that), filtered by the
  partition's labels. A running Worker takes the dispatch as a pending input and no second
  mission starts; an idle one gets the covered track deltas since its watermark and starts,
  its input kept as `current` until the review. The dispatch runner replays the transcript in
  `DispatchEnvelope.transcript` (`core/workers/replay.py`). The review (`core/facade/workers.py`,
  `workers/review.py`, `workers/settle.py`, #916) is its own commit right after the report's
  intake: it appends the mission's input, report and a model-free verdict (accepted, modified,
  rejected) to the transcript the mission ran on, takes the handoff note only from a mission it
  did not reject, then applies what is owed in order (retire > one reset > one compaction) and
  starts one next mission for the pending inputs, in ledger order. Compaction
  (`workers/compact.py`) replaces the transcript with a new base and the dated note once it
  passes `PPMA_WORKERS_COMPACT_AT` (default 2) times its base, measured from at least
  `PPMA_WORKERS_COMPACT_FLOOR` (default 2000 tokens, #1010); a reset does the same into a new
  partition (clearance, partition, or — from the engine a mission actually ran on — model and
  trust; drift on `handoff_applied: false` or two rejections in a row),
  keeping the note only where rule 13 still covers it. A dispatch to a Worker carries that
  Worker's engine and model as an opaque `DispatchRequest.preferred_engine`, with the trust
  generation beside it in `preferred_trust_generation` (`DispatchEnvelope`, ADR-0041 point 7 and
  Amendment 2, #1006, #1054): HyperAgent's roster keeps that engine and model when they are
  checked in, available, trust-cleared, at their old generation and at or above the dispatch's
  tier, so the transcript keeps its cache. At the review the engine the roster ran —
  `DispatchResult.engine`, `model` and `trust_generation` — is written onto the partition, the
  fallback that answered included (#1054); a different engine or model resets with reason
  `model` (before any generation check), a changed generation on the same engine with `trust`,
  and the first write-back only fills the placeholder in. Operations that
  fall due while a mission runs wait in `owed`; `workers/stats` counts each by reason. The
  lifecycle (`workers/lifecycle.py`, #917): the commit that closes a Worker's work — a goal or
  commitment entry retired or reached, an `app.holder` report closing the commitment its `work`
  URI names (ADR-0039) — retires it, writing a `worker` skeleton node (its key and status, the
  handoff note, the verdict texts, the partition, links to the work's entry and to each mission
  it ran) and deleting the live record, so it holds no delta back; a retirement that falls due
  while a mission runs is owed to its review, which retires it and hands its pending inputs
  back to the Commander as a wake. A Worker with no input for `PPMA_WORKERS_IDLE_DAYS` (default
  7) is archived the same way, with its whole record on the node, by a committed `worker_idle`
  timer re-armed on every commit that gives it a new input and reconciled after a restart; a
  running or pending Worker is never archived. An archived Worker revives by its exact key:
  compacted in the same partition, reset into another; the node stays as history. At most
  `PPMA_WORKERS_CAP` (default 512) live Workers per space — over the cap the commit that brings
  one live archives the longest idle, ties by fewest missions. A Worker still `running` a
  dispatch whose record is final (its review commit cut off by a restart) is settled once on
  start, from that record, and its next mission resumed (`facade/recovery.py`,
  `facade/workers.py`). `workers/stats` also counts retirements and archives by UTC date.
- **Agents** (`hyper_agent/adapters/agents/`) ─ `fake` (scriptable per task; every test),
  headless Claude Code (`claude -p`, the development agent), OpenAI-compatible, record/replay, a
  routing table by task and media class; missions run as one `mission.run` ask (`AskHarness`), as
  that ask of a tool-using agent in its own confined process (`WorkspaceHarness`, #164), or — live,
  with an engine manager — on one engine of the dispatch roster the owner checked in, picked by the
  dispatch's difficulty (`RosterHarness`, #855).

### Missions — `src/ppma/missions/` (scope: ADR-0029; tracker #172)

Commander lifecycle controls (#1560, part of #1492) reuse `core.mission_control.operations`.
`core.commander.mission_ops` loads a bounded, sensitivity-labelled task view and accepts only
pause/resume/revoke of tasks in that view. The facade revalidates their Core-derived revision
and epoch, and `core.commit` renders the lifecycle plan into the same CAS commit as the decision,
including its durable control/outbox. Route approvals still require `commit_mission`'s ledger
boundary transaction and cannot use this lifecycle-only seam. This introduces neither a second
state authority nor new protocol records. Bootstrap exposes the capability only when managed
Missions is enabled; early wakes do not read or control Missions.
The existing owner conversation path reads the same bounded view for immediate status answers;
it remains read-only and never applies lifecycle controls.

Delegated work that can live for days. A mission has a goal and a lifetime, its own sandbox, a budget
and a supervisor; what it proposes goes back to the Epistemic Core for review. A one-shot dispatch is
a short mission; a heart-rhythm watch is a long one. "Dispatch" stays the wire term (ADR-0014).

- **Built:** `sandbox` (one private directory per dispatch), `worker` (runs the harness under
  wall clock — `PPMA_MISSION_SECONDS`, doubled for `hard` work (#2239) — deadline, cost and token
  limits; a crash becomes a failed result), `staging` (drops
  artifacts that are missing or outside the workspace). The Runtime's `dispatches` module runs the
  lifecycle: running → reviewing → result submitted to the `dispatches` lane. A dispatch's record
  keeps its envelope, so a run a restart cut off runs again in the same sandbox (#171). A
  workspace lives as long as its dispatch: once the Core has reviewed the result and the record
  is final (completed, failed, cancelled) the Runtime removes it; a run left in flight keeps it
  for its next attempt, and a start clears leftovers of final or unknown dispatches (#455).
- **Isolation (#164, ADR-0029 decision 8):** with live `--agent claude-code` a mission runs in its
  own process, Claude Code with its default native tools, including command execution and
  supported web tools, even without a repository checkout (#1466). Web fetch and search are
  approved only for a dispatch whose sensitivity labels are all general; one carrying a health,
  financial or personal label is denied them (ADR-0047 Amendment 1). It runs in its workspace under
  `_sandbox.confined`: it cannot read PPMA's config or data dir and
  writes only to the workspace and the engine's own state. The worker's deadline kills the
  process group, so nothing the agent started outlives the mission. A roster-checked-in codex or
  opencode mission runs the same way, in its CLI's workspace-write mode under the same wall
  (#855). Record/replay and the other agents keep the in-process `AskHarness`, which runs no
  tools.
- **Execution evidence on a completed result (#1466):** the worker returns what the engine
  observed — the selected engine, last phase, and tool call, result and failure counts — as one
  `PPMA observed: …` evidence line, so the Core can tell an executed result from narration. The
  counts are content-free (no prompt, argument, path, output or exit status); a zero says the
  engine reported no tool call, never that no tool ran, and a harness that observes nothing adds
  no line rather than claiming a zero (ADR-0047 Amendment 2).
- **Approved checkout (#862, `PPMA_MISSION_REPOS`):** when a dispatch's Worker key is a
  `code://github/<owner>/<repo>/issues|pulls/<n>` URI and the owner approved that repository
  (`{"owner/repo": "/absolute/worktree"}`), the Runtime stages its tracked `HEAD` at `repo/` in
  the workspace before the harness runs (`missions/checkout.py`). The agent reads and edits it in
  place and names changed files as artifacts; the checkout carries no `.git` directory and no
  credentials. It can run scripts or initialize local Git history, but publication still requires
  separate approval; the result remains a proposal. The export runs
  inside the dispatch under its own wall clock (300 s at most, 512 MiB at most) and is moved into
  place only when complete, so a resumed attempt keeps the checkout it was working on and never
  adopts a torn tree. A staging failure becomes a failed result for Core review on both the
  managed and the legacy path.
- **Desktop approvals (#1878):** `mission_repos` and boolean `mission_code` in
  `~/.config/ppma/desktop.json` supply the existing bootstrap settings at sidecar startup.
  Explicit environment values win; the backend still validates the Git worktrees. These
  saved approvals do not disable isolation, enable managed Missions or authorize publishing.
- **Code execution in an approved checkout (#1466, `PPMA_MISSION_CODE=on`):** with the owner's
  opt-in, an approved checkout is instead a shallow clone with its own `.git` and a `mission/...`
  branch. This controls Git staging and automatic patch collection, not native tool availability
  (ADR-0047 Amendment 1). The clone carries its own Git identity and no remote, so the
  agent can run tests and linters and commit locally, but still holds no credentials and cannot
  push. Its work reaches the Core as PPMA-collected artifacts — `mission.patch` (the whole work
  tree against the clone's base), `mission-base.txt` (that base commit) and
  `mission-commits.txt` — collected by `CheckoutHarness` after the run, not named by the agent,
  so the result remains a proposal (ADR-0029 decision 3, ADR-0047).
- **Outbound delivery (#1826, ADR-0049):** after review, the owner may ask PPMA to deliver a
  completed dispatch's patch. `runtime/outbound.py` reads the committed `mission.patch` and
  `mission-base.txt` from the artifact store, checks that the dispatch completed and that a
  repo-bound target names the repository the work named, and hands one
  `common/delivery.DeliveryRequest` to a `DeliveryTarget` wired in `bootstrap`; it then commits a
  `deliveries/<id>` record through the Core. Nothing delivers on a timer or from a model
  proposal. The inbox's `list_deliverable_missions` tool reads completed patches and existing
  receipts; `deliver_mission` prepares an immutable Feed confirmation (#1952). Only the owner-
  authenticated `POST /_local/feed/{id}/confirm` (or direct `POST /_local/deliveries`) starts a
  write. Only these two native owner-local preparation tools share the owner-UI flow
  classification (ADR-0049); arbitrary inbox tools and other spaces do not. Confirmation binds the dispatch, repository, base, patch hash, title and body; changed
  artifacts require another confirmation. The inbox reports the actual URL/error as a normal
  `command.outcome`, and the Feed reads durable delivery records after a restart. The id is derived
  from the dispatch and target, so a repeated request returns the recorded success and a retry
  reuses the same branch: the record is the idempotency key. The first target,
  `runtime/outbound_github.py`, applies the patch to its base, pushes `ppma/mission/<dispatch>`
  and opens a **draft** pull request with the owner's `PPMA_GITHUB_TOKEN`; the mission never holds
  that token, and PPMA never merges or force-pushes.
  A target may publish without activating — a draft PR starts no CI — and reports that as
  `withheld`; the Runtime records it and applies the owner's policy for that whole target
  (`auto | ask | never`, default `ask`), continuing through `PromotableDelivery.promote` and
  `POST /_local/deliveries/{id}/promote` (#2211, #2227, ADR-0053). The policy comes from
  `~/.config/ppma/promotion.json` and `PPMA_DELIVERY_PROMOTION`, each naming a scheme or a whole
  target; a target's own rule beats its scheme's, and the environment beats the file for the
  selector it names. Promotion binds the published head, verifies by read-back, and never
  rewrites a succeeded delivery. `ppma deliveries` and `ppma promote <id>` are the command-line
  surface for the same route (#2229): a client of the running server's owner routes, never a
  second writer of the data directory that server owns. Nothing here names pull requests, so a
  mail, docs or calendar target reuses the policy, record and route. A publication left `pending`
  or `failed` is not only listed but announced: the release timer takes an injected source of
  items that ask the owner for something, and `/poll` supplies the deliveries whose promotion
  waits on a person, so they answer to the same quiet hours, daily cap and one-slot-per-id rule
  as a question (#2232, ADR-0038).
  The legacy dispatch runner also retains completed result files through Core before review
  and workspace cleanup (#2128). Their file references stay on the dispatch record, so the
  same artifact reader and delivery service work after cleanup; a file-store failure becomes
  a failed result rather than a completed mission with lost outputs.
- **Envelope** — goal, completion criteria, allowed context, tool scope, budget, deadline, stop
  conditions, the Worker key the dispatch runs on. The Core decides it; the Runtime assembles it.
  Missions get context as data in the envelope and never read memory.
- **Workers (ADR-0041, on by default; `PPMA_WORKERS=off` disables):** a mission on one piece of
  work (an app's work URI, or a goal or commitment entry) runs on that work's Worker, a Core-owned
  checkpoint: the envelope's `transcript` replays its base, the deltas since, earlier inputs,
  reports and the Core's verdicts, and the mission writes `report_for_worker`, `handoff_note`
  and `handoff_applied` back. Routing, the review, compaction, resets, retirement, the idle
  archive and the cap are Core work (Epistemic Core, `core/workers/`); the Runtime only reads the
  Worker record to fill the envelope, and a mission never sees another work's transcript.
  `/_local/status.workers` reports them.
- **Planned:** long-lived missions bound to entries, with a lifetime the Core extends or ends on
  evidence and routing rules applied after the doorbell (#170) and their lifetime across a restart
  (#171, after #170); missions in containers.
- **Not here:** deciding to start, extend or end a mission, and reviewing its proposals (Epistemic
  Core); lanes and timers (Runtime); talking to agents and models (HyperAgent).

Missions write their sandbox and staging only. Never authoritative state; never memory (invariant 4).

### Mission control — the Core/Host side (ADR-0044; #1030)

Missions proposes; the Core decides and commits. This is the seam that carries that, built as
`docs/specs/missions-message-protocol-v0.md` (version 0.1) plus the Core/Host machinery behind it.
Missions stays its own component and reaches PPMA only over that protocol.

The managed stack is opt-in with `PPMA_MISSIONS=on` (default off, #1477). With it off,
ordinary dispatches use `DispatchRunner`; existing managed/unknown attempts remain durable and
are never replayed through that path. Explicit peer injection opts in unless `off` is set.
Owner controls and managed recovery require the stack to be enabled. ADR-0044 is accepted with
the staged-rollout gaps recorded there and tracked in #1492; offline tests do not prove live
acceptance.

The gateway is an internal in-process capability. App messages on `/messages` remain ordinary
facts even when their type matches a Mission protocol type; they cannot supply a sender identity
or confirm a stop. Doorbell fan-out only wakes the durable event scanner. A selected event beyond
the dispatch's clearance gets an explicit blocked reference without copying its payload, and
the cursor continues to later authorized events. Blocked inputs are excluded from next-turn
context. Current-owner/lifecycle and assignment checks apply to input ACKs as well as processing
claims. Ended attempts cannot be relabelled by later execution status; revocation is resolved
only from complete stop evidence. Stale Mission decision wakes are retired without discarding
coalesced user work or overwriting concurrently resolved requests.
Terminal proposals are durably staged before model review. The Host schedules review separately
from its mechanical drain, with one task per attempt and at most 64 in flight; a parked engine
cannot hold a result lock or physical stop confirmation. Staged results remain recoverable after
cancellation/restart. Pausing/stopped attempts cannot consume buffered input; terminal-task data
intents receive non-retryable dispositions instead of an endless retry loop.

- **Protocol** (`common/mission_protocol.py`, v0): frozen envelopes in both directions, typed
  payloads, submit/delivery receipts, snapshot reads and the three ports Missions holds
  (`MissionGateway`, `MissionInbox`, `TaskSnapshotReader`). Parsing keeps `unsupported_version`,
  `unknown_type` and `invalid_message` apart, and never echoes a payload.
- **Records** (`core/mission_control/`): a task with its scopes, routes, attempts, controls, input
  attempts, decision requests, send intents (the outbox) and route scan cursors, each keyed by its
  own identity. `plan.py` renders them into one `MissionCommit`; `scope.py` decides a requested
  route by a deterministic subset proof against the granted matcher and never merges its verdicts
  (in scope, out of scope, unsupported).
- **One write path** (`core/facade/mission_messages.py`): an inbound message commits its state
  change and its `MissionReceipt` in the same commit, so an answer never exists without the change
  it answers. Dedupe is per sender namespace (§12.1), and a stale compare-and-set re-decides
  instead of dropping the message. A control result may only effect what it can prove: the attempt
  must belong to this task, have run under the dispatch the result names, and be one the control
  itself targeted. A verified stop of a pause writes `paused` over a stopped execution and
  releases that dead execution's locks, where a bare `applied` changes nothing about execution
  (§13.2 L02/L03).
- **Restart** (`core/facade/mission_recovery.py`): a model-free survey of the committed records,
  then at most one ordered resume commit — inspect what is active or unconfirmed first, re-arm what
  is still owed under its own message id, and hand a route's scan over with its committed boundary
  untouched. A resume also allocates the new dispatch/attempt pair it authorizes and commits the
  task bound to it, because a start/resume control carries a fresh pair and the Host has nothing to
  execute until the Core has committed that binding; the body it hands the delivery side is the
  rendered `task.control` itself. Nothing is fabricated: an ACK is not processing, a timeout is not
  a stop, and a missing liveness record stays missing.
- **Host transport** (`runtime/mission_bridge.py`, `runtime/mission_delivery.py`): the bridge is the
  gateway Missions submits to and reads snapshots from; it queues a message on the model-free
  `missions` lane and reads the receipt back, so it never invents an acceptance. The doorbell wakes
  route scanning for recorded app facts before the intake filter screens them (§14.2); it never
  converts them to internal Mission envelopes. The
  delivery side drains the committed outbox, rechecks egress per operation against committed state,
  and commits every outcome through the Core; the retry ladder settles at 30 s and the data budget
  is 120/hour with a burst of 10, both durable. The lane follows the work: a message the Core
  commits with no engine goes on the `missions` lane, while one that may have to wait for a model
  (`mission.report`, `decision.request`) goes on `background`, so a parked item never holds a stop
  confirmation behind it.
- **Default execution loop** (`runtime/mission_host.py`, `core/mission_control/operations.py`):
  bootstrap composes the protocol inbox, task manager, proxy and executor. Core-approved dispatches
  become atomic task/attempt/control/lock/outbox commits. A durable launch claim precedes process
  creation. Ledger scans register bounded, clearance-checked inputs and assignments; pauses buffer
  them for explicit resume with a fresh execution pair. Owner controls use revision/epoch checks.
  Host stages results and persists artifacts before the existing Core ingestion/Worker review;
  accepted terminal results retire routes, return unconsumed inputs and release resources. Receipt
  is never processing evidence. Dependency readiness creates a correlated Commander wake.
- **Recovery:** managed attempts with missing local handles are inspected and remain unknown;
  neither a restart nor a timeout proves stop or authorizes replay. The prior legacy dispatch
  recovery remains for records without a managed task. Paused tasks require explicit owner resume.
  See `docs/plans/missions-integration-testing.md` for local endpoints and backend limitations.
- **Not here:** the Missions process itself, review verdicts and model questions (the Core's
  Commander), lanes and timers (the Runtime).

Failed staged-result review is paced through Core-committed metadata on the existing staged
record: `review_retry_count`, `review_retry_at` and `review_retry_blocked`. Host polling performs
no model work before the due instant. The existing 1/2/4/8/16/30-second retry ladder determines
pacing; after **three failures** the automatic review is blocked, with an owner-visible task
reason where that attempt is still current. The proposal, receipt, artifacts and physical
execution evidence remain intact; neither blocking nor restart fabricates a stop or resets the
failure budget. Only exceptions after entering Core report review consume that budget; transient
NOT_READY snapshots and transport refusals remain owed without incrementing it (#1477 F23).
An injected Missions peer without a Host also wakes its sender after handled work and polls at
most every five seconds, including across yielding marker/outbox commits (#1477 F24).
The owner listing skips unreadable task rows while recovery retains them as blocked; valid task
snapshots stay inspectable (#1477 F27). General owner reconciliation remains #1492 L/A5.
No new protocol record type.

#### Managed-work authority and rollout follow-up (#1477 A1–A4)

| Record | Authoritative fact | Link to the other records |
|---|---|---|
| Dispatch record | One dispatch's scheduling, staged result and Core review outcome | `mission_task_id` identifies managed work; dispatch status alone cannot prove physical stop |
| Worker | Work/partition checkpoint, transcript and next pending turn | `running`/`current` refer to the dispatch under review, not an independent physical-process claim |
| MissionTask | Task lifecycle, owner epoch, revision, scopes and current binding | Binding names the current dispatch/attempt; task terminality alone cannot free a possibly live attempt |
| MissionAttempt | One execution's physical condition, status sequence and stop evidence | Attempt/task/dispatch/epoch must agree; UNKNOWN remains possibly live and retains protection |

This describes current responsibilities, and the linking invariants below are mechanically checked
at recovery. #1518 implemented the check in `core.mission_control.consistency.diagnose`, which
`MissionRecovery` runs before it plans any ending or resume. ADR-0054 proposes the answer to the
follow-up question of consolidating dispatch/task status and awaits the owner's decision, since
#1518 carries `agent/human-only`. #1519 (Evelynn-V) still owns removing
the duplicate owner/protocol lifecycle state machines; that is explicit post-merge work, not
completed here. Managed Missions stays default-off. Nightly fake and weekly real-engine reservoir
cases opt in; ADR-0044 records default-on exit criteria and the 2026-12-01 legacy retirement
target. Blocked route observations keep their reason and no unauthorized content, but consume
neither pending input capacity nor the bounded eligible assignment batch.

Recovery's check reads exactly the mission records plus the dispatch and Worker records those
tasks and attempts name, and reports each disagreement as an `Inconsistency`. The invariants it
enforces are:

- **Binding ↔ attempt.** The task's binding names one attempt that exists, belongs to the same
  task, names the binding's `dispatch_id`, and agrees with the attempt's `condition` and with the
  task's own `execution`. A confirmed stop keeps the binding: `stopped` in both places is
  consistent, not a mismatch. A retained attempt may carry an older `owner_epoch`; that is legal
  under ADR-0044 and is not a disagreement.
- **Possibly live work is bound.** A possibly live execution (`starting`, `running`, `waiting`,
  `unknown`) needs a current binding, and every possibly live, unfenced attempt must be the one the
  binding names. Revoked tasks and fenced attempts are exempt: ADR-0044 deliberately keeps them,
  and `revoked` with an unconfirmed stop is a legal, meaningful pair (§11).
- **A dispatch status is never a physical stop.** A final dispatch (`completed`, `failed`,
  `cancelled`) beside a possibly live attempt is reported as a disagreement. Recovery does not end
  the task, does not release its locks and does not settle its Worker from that dispatch status;
  the attempt is inspected first. `Recovery.owed_worker_reviews` asks the same predicate the check
  uses (`consistency.may_still_run`), over the task row, its binding (including a bound attempt
  whose record is gone) and every attempt the task records. Revocation ends authorization, not
  execution: a revoked task keeps its Worker's review while its execution, an unfenced attempt or
  its own binding names `starting`/`running`/`waiting`, and is exempt only once nothing says a
  process runs (§11). A binding whose attempt record was not read is not a stop either, for a
  revoked task as much as for a settled one. The §11 exemption covers the binding rule only: a
  revoked task's *unfenced* live attempt beside a final dispatch is reported like any other, since
  the dispatch may not claim a stop the attempt denies; only a fenced attempt is retained evidence
  of an older epoch whose dispatch may legitimately have closed (ADR-0044).
- **A Worker's `running` is a review claim.** It names the dispatch under review, not a live
  process. A Worker still running a dispatch its mission closed has a review owed; while the
  linked attempt may be live, `Recovery.owed_worker_reviews` leaves it to mission recovery instead
  of settling it. The dispatch record's own `mission_task_id` also names that review, so the claim
  is found where the mission closed a dispatch no attempt read still names.
- **Absence is not evidence.** A missing or unreadable attempt holds the task it is bound to; a
  missing dispatch record is reported without proving a stop; a dispatch record that cannot be
  read as a `DispatchStatus` is treated exactly like one that is not there; an attempt whose task
  record is missing or unreadable is reported (`attempt_task_missing`) instead of being dropped.

A disagreement that may hide a live attempt (`holds`) keeps the task, its locks, its budget and its
routes where they are: recovery refuses to resume or end it, states the reason in
`MissionSurvey.held`, and names what to inspect in `MissionSurvey.inconsistent`. Any disagreement
that could hide a live attempt — a holding one, an attempt whose task record is missing, or a live
attempt whose dispatch record cannot be read — also withholds that task's owed START/RESUME, so a
re-delivery cannot start it. The one intent exempted is the one whose own delivery explains the
absence (the still-owed start that creates that dispatch record), and only while that is the sole
reason the task withholds starts: a task that still holds keeps every start. A start a restart
blocked for this cause is re-armed once nothing withholds it any more, so repairing the records
lifts the hold instead of stranding the mission; a deadline refusal is never lifted. Recovery never
invents a stop, a liveness time or a reconcile result from a record set that contradicts itself.

### Storage — `src/ppma/storage/` (Built)

A thin translation layer to storage backends, the counterpart of HyperAgent for bytes. It keeps and
fetches; it never decides what is true or what to keep. Read ports in `storage.ports.read`,
write ports in `storage.ports.write`; the latter is importable only by `core.commit` (enforced in
CI). The adapters live in `storage.adapters`.

- **EventLedger** — append-only, sequenced, per space. Every message in or out is recorded here.
- **StateStore** — authoritative current state, versions, topology, dispatch and command metadata.
- **FileStore** — PPMA-owned artifacts. App-owned raw content stays in the app, preserved by resource
  reference (ADR-0013).
- **Index** — full-text/vector/caches. Derived and rebuildable; never a source of truth. External
  memory systems (Mem0 and similar) may sit here, and only here: as the main store they would become
  a second commit authority (invariant 3). Nothing builds the index yet.

- **Backup** (`storage.ports.backup`, `storage.adapters.backup`; #461, ADR-0035 §2) — one copy of
  the data directory in a backup root outside it (`<data dir>-backup` by default): the SQLite
  online backup of `ppma.sqlite`, the file store (unchanged blobs hard-linked from the previous
  copy, so only new ones are copied) and a manifest (PPMA build version, schema, spaces, time, file
  hashes). Each run writes a new copy beside the current one, checks it (`PRAGMA
  integrity_check`, hashes against the manifest) and makes it current by atomically replacing the
  root's `state.json`; a failed or cut-off run leaves the old copy current. After a version change
  the previous version's copy is kept until the new one has run 7 days with a backup of its own.
  A copy is a read: it changes no state. The Runtime's `runtime.timers.backup` runs it every 5
  minutes when the store's fingerprint (summed space versions, ledger size) moved;
  `/_local/status` shows the result. `ppma backup <path>` makes one copy elsewhere and
  `ppma restore <path>` puts one into an empty data directory no server holds (ADR-0031's lock),
  refusing one made by a newer PPMA; `Core.start`'s catch-up covers the time that passed. Agent
  child processes cannot read the backup root, as for the data directory.

The adapters (in-memory for tests, SQLite) provide only mechanical guarantees: per-space sequence
numbers, idempotent append (a seen id is a duplicate, not an error), atomic commits with an optimistic
version check, and a follow cursor for `/stream`. Retention policy is the
Core's open decision (#114); storage only executes it.

### HyperAgent — `src/ppma/hyper_agent/` (ADR-0028; tracker #162)

The existing `Agent.ask` and `Harness.run` ports have one minimal semantic contract:
`docs/specs/hyperagent-minimal-protocol.md` (#412). It maps command, bounds, context and
output to existing types; no parallel request/response classes or implicit memory writes.

PPMA's one formatted interface to every AI entity: model vendors (south) and third-party agents
(east). PPMA does not depend on any inference engine (ADR-0008, amended by ADR-0026); the Core
calls two ports:

| Port | Shape | Adapters |
|---|---|---|
| `Agent.ask` | `AskRequest` (task, instructions, question, labelled context blocks, attachments, tools, budget, an answer shape: text, JSON schema or closed options, and an optional ordered `history` of labelled messages, each its own chat message where the engine takes messages, ADR-0041 point 9) → `AskAnswer` (text, JSON or option probabilities; `calibrated`; provenance; usage; calls) | `fake` (scriptable per task; every test), headless Claude Code (`claude -p`), OpenAI-compatible (`llm_client`), record/replay (cassette), a routing table by task and media class |
| `Harness.run` | DispatchEnvelope (with an optional Worker `transcript`, replayed as the ask's history after the framing and effects, the newest input with `NOW` last; ADR-0041) → DispatchResult | `AskHarness`: one `mission.run` ask of the configured agent; `WorkspaceHarness`: the same ask of a tool-using agent made for the mission's workspace (#164); `RosterHarness`: the same ask of the checked-in engine `choose` picks by the dispatch's difficulty (#855) |

Claude Code stdout is consumed as JSON events arrive (#388): only the final answer and Read
metadata survive parsing. The runner drains stdout and stderr concurrently, retains at most
64 KiB of each for diagnostics, and drops an event over 32 MiB with a warning rather than
growing without bound, so a dropped event never costs the answer. Timeout, cancellation or a
parser failure terminates the child tree.

An agent that runs as a child process (headless Claude Code) runs inside an OS sandbox
(`adapters/agents/_sandbox.py`: macOS `sandbox-exec`; Linux `bwrap` with its own PID and user
namespaces, nested ones disabled) that hides PPMA's config dir, where the owner token lives
(ADR-0030), and its environment never carries `PPMA_OWNER_TOKEN`. On macOS a token in PPMA's
environment cannot be hidden (same-user processes read each other's exec-time environment), so
the agent refuses to run while `PPMA_OWNER_TOKEN` is set. Every caller names the paths to hide
(`hidden` is required); with no sandbox the agent fails at startup (`build_agent`) unless the
owner sets `PPMA_AGENT_SANDBOX=off`. Bootstrap also hides the data dir (the database, imported
files) from every agent child. A mission's tool-using agent runs under the stricter
`_sandbox.confined`: it may write only to its workspace and the engine's own state (#164), and on
Linux its home is a PPMA-owned directory seeded with the CLI's global config, so the CLI can save
that config the way it does — a sibling and a rename, which a bound file refuses — unless the
owner set `CLAUDE_CONFIG_DIR`, whose directory is then the engine's own state, bound writable with
nothing seeded (#450); the runner kills an agent's whole process group on a timeout or
cancellation.

A closed-option ask is the System-1 shape (a JEV-class model answers it with a calibrated
probability, `calibrated=True`); an LLM answers `calibrated=False` and the Core's calibration
layer maps it (invariant 10). Validation and the one re-ask on a malformed answer live behind
`ask`; the Core never puts CLI flags, chat roles or model names in a request. In particular,
`TextShape` requires visible non-blank text (one plain-text re-ask if blank), and the JSON Schema
checker applies `items: false` without requiring a `prefixItems` declaration (#155).

Routing (which agent answers which task, and which one reads which media class) is configuration
in `bootstrap`, and the task names are one registry: `hyper_agent/ports/tasks.py` holds `Task`
and `check_route_key`. Every `AskRequest.task` comes from `Task`, and `RoutingAgent` checks each
table key (and `Profile.routing` each mapping key) at construction, so a misspelt task or media
class fails at startup instead of routing silently to the default agent. **Engine trust**
(ADR-0033, #159): the Core stamps every ask and dispatch envelope with the sensitivity labels of
what informed it (`ports/trust.py`; unstamped counts as every sensitive label), and the engine
behind each agent sits in a `ClearedAgent` that refuses, before sending, a request its trust level
(`local`, `approved-cloud`, `cloud`; `--agent-trust`, `--agent-clear`) is not cleared for; the
refusal is a permanent failure the Core records. A stage that asks over a space's surface may
retry such a refusal **once with less** (ADR-0033 Amendment 3, #447): the same ask over a
rendering of the permitted entries alone, labels recomputed from what the retry carries and
checked again by `ClearedAgent`, and the withheld entry ids and labels recorded in the decision's
basis as "decided with less context". Nothing fixed is dropped: an uncleared or untraceable
event, an attachment, history, a sensitive wake ref or open-work answer, or the Commander's
stable layout keeps the refusal (an Ingestor stage wired with a layout still retries, from a
plain rendering of the permitted entries: the retry neither inherits nor extends the layout's
base). The fake agent is used by
all tests and by `ppma serve --profile fake`, the mock backend app repos develop against. The
ports are internal and unversioned until they need to be published.

**JiuwenSwarm over A2A (#807).** JiuwenSwarm is an agent system, not a model vendor: its opt-in
A2A gateway is one more engine behind the same ports, never a chat-completions endpoint. Selecting
`jiuwenswarm-a2a` as the main backend asks it once per request (one `SendMessage` carrying one text
part, a fresh message and context identity per attempt) and reads only the final `response`
artifact; working-state, reasoning and tool traces never enter PPMA's answers, evidence or logs.
The same slot is offered to the dispatch roster as a text-only candidate with its own
`JiuwenSwarmA2AHarness`; a dispatch with a tool scope, a stop condition or a hard token/cost budget
never routes there, and the gateway never gets a workspace. Only an inline text attachment travels
with an ask: a picture, a binary file or a URI the remote would fetch is refused rather than
answered without it. The endpoint is owner-configured, its bearer token lives in the OS keychain
bound to that URL, and the backend is saved only after the owner attests the deployment profile this
client was written against (pinned release, tools disabled or read-only, reasoning not exposed). Save
admits only what the transport admits (plain `http` to a literal loopback host with the explicit
switch, `https` otherwise) without resolving DNS, and the bounded transport then resolves the
endpoint once and pins the address, follows no redirects, caps the response — sized to the request
the gateway echoes — permits plain `http` only for an all-loopback gateway behind the switch and
requires `https` for a remote one. Remote usage is unknown: answers report it as unknown and a hard
cost ceiling is refused before egress, and a submission whose outcome cannot be proven is never
retried.

**In HyperAgent** (planned, #162): routing and fallback chains (#156; `engines.json` chains a task
to an ordered list of purposes, tried until one answers, and an engine that just failed sits out of
its chains for a cooldown), vendor translation, strict
answer validation and honest provenance (#155), timeouts, retries and budgets (#157; no rate limits, ADR-0028 Amendment 1),
record/replay per service class (#158), shadow runs (#160; with the owner's `PPMA_SHADOW` opt-in,
a sampled System-1 question is asked again of one configured System-2 purpose off the live path,
under its own daily cap, both answers are recorded under one question id derived from the question's
content but not from the clock it was asked at, and the command outcome that settles the thing the
question was about — the event a gate question asks about, the entry an exit check asks about —
joins it, offered under every name the command answers to — including the entries it serves), and
a conformance kit every adapter must pass (#161). **Never in HyperAgent:** the System-1 → System-2
escalation decision, calibration (invariant 10), context selection, deciding what is true, committing.
The core says *what* it asks (task, schema, structured context); HyperAgent decides *how* to phrase it
for each engine.

**The edge (ADR-0028).** The ports are a shared contract: `hyper_agent/ports/` changes only
with a Core-side review and an updated conformance kit; adapters change freely if they pass the kit
(#161). Task names are one registry (#333). Adapters classify failures (transient, permanent,
`BudgetExhaustedError`) and never retry on their own; one call is retried at one level, by the call
policy (#157). An adapter renders the Core's framing for its engine and adds no domain text.

**The call policy** (`adapters/agents/call_policy.py`, #157, #331). `bootstrap.build` puts every live
agent behind `CallPolicyAgent`, just inside the tally, however the agent was built: a `TransientInferenceError` is
retried up to five attempts with waits of 2, 4, 8 and 16 s, and no retry starts if its wait would
end at or past the request's `deadline`; each attempt stays inside the `AskBudget` the adapter
enforces. Permanent failures, `AnswerShapeError` and `BudgetExhaustedError` (the Claude Code CLI's
`error_max_budget_usd`) are raised at once. The failed attempts count in the answer's `calls`.
The engines configured in the app retry per slot, inside the runtime agent (#852): only a failure
that outlasts the retries, or a refused key or provider, becomes `EngineUnavailableError` and
marks the slot failing.
`LLMClient` normally makes one POST per call; a 400 rejecting optional budget fields may trigger
one compatibility POST without them. Both physical POSTs count toward `AskAnswer.calls` or
`InferenceError.calls`, including failures, shape re-asks and policy retries (#157). S2
Space/day and Dispatch monetary reservations are separate: `MoneyAgent`, under the call policy,
holds each physical attempt's ceiling in the Stage-A ledger before anything is sent (#157 B2).
The conformance kit checks that an adapter raises the first
transient failure instead of calling again (R7) and that a reached cap is `BudgetExhaustedError`
(R6). Still to come under #157: cost accounting per space. PPMA imposes no rate limits on engine
calls (ADR-0028 Amendment 1).
An explicit, unverifiable live `max_cost_usd` hard ceiling is refused before
HTTP or CLI egress with `UnverifiableBudgetError(calls=0)` (#157 B3):
this is an unsupported ceiling, not spent funds (`BudgetExhaustedError`).
A capped ask that carries `AskRequest.money` was admitted by that ledger first, and the refusal
then lifts only where the reservation bounds the bill: an adapter that spends at most one
provider request per ask — the OpenAI-compatible client — may send it, while the CLI adapters
(claude-code with tools, codex, opencode) and the JiuwenSwarm A2A adapter keep refusing, because
one of their asks can issue an unbounded number of internal paid calls and nothing reports what
they cost (#1793 F6).

**Output budgets** (#688). A model call's time follows its output length, and a reasoning model's
hidden reasoning is most of that output (DeepSeek-V4.1-Flash on #688: two thirds or more, and a
70 s tail spent weighing verbs and working out the weekday). Two things shorten it: `NOW` names the
weekday in the user's zone, and the extract, jurisdiction and decide framings say "without
deliberating". `AskBudget` carries `max_tokens` and `effort`; `ingest.extract`,
`ingest.jurisdiction`, `ingest.intake` (#858: the two caps together) and `command.decide` set
both (`EXTRACT_BUDGET`, `JURISDICTION_BUDGET`, `INTAKE_BUDGET`,
`DECIDE_BUDGET`). The cap bounds a runaway,
not a normal answer. The OpenAI-compatible client sends them as `max_tokens` and
`reasoning_effort` (and stops sending them after an endpoint rejects them with HTTP 400). Codex
gets `-c model_reasoning_effort=…` over the user's own `config.toml`, Claude Code `--effort`;
opencode takes neither. An answer the endpoint stopped at its output limit (`finish_reason:
length`) is re-asked once with "think briefly", whatever its shape and content, then fails as an
`AnswerShapeError`: a cut answer is never applied (conformance kit R9).

**System 1 and System 2** (#154). S1 calls are fast, typed choices (closed-option asks); S2 calls
are slow, open work (JSON and text asks, missions). The Core's closed-choice ask is the exit
check (`command.exit_check`: keep an hour/day/a week, act, let go, or `unsure`), asked through
`Asks.options` with a five-second deadline of its own; every other Core task is open work.
HyperAgent keeps separate pools per class so S2 load never delays S1, and a missing S1 answer —
an abstention, a refused slot or a failed call — falls back to the Core's rule (keep the entry
24 hours). The core decides when to escalate; HyperAgent returns the signals (abstain, margin,
`calibrated`).

### Common — `src/ppma/common/` (filled by #152)

Types that cross a component boundary, the Protocols every component publishes, and domain-free
utilities (ids, time). Nothing in it does work, and it imports nothing from any component.

**Build version (#1262, #1303, #1337, ADR-0021 Amendments 14 and 15).** `common.version` is where PPMA's version
comes from. The patch number belongs to the nightly: a stable release is `X.Y.0`, a `main` commit
that passed the full nightly is tagged `ppma-vX.Y.(Z+1)` by the nightly's `tag` job
(`scripts/ci_nightly_tag.py`), and a commit between tags is a dev build of the next nightly,
`X.Y.(Z+1).devN`, with `X.Y.Z` from the newest ancestor `ppma-vX.Y.Z` tag (stable or nightly;
`0.0.0` before one, so `0.0.1.devN`) and `N` the merges into `main` since it
(`git rev-list --first-parent --count`; through the API, a first-parent walk of the compare
response's commits); a tagged commit is its tag's version. No PR writes it;
`pyproject.toml`'s version is only the floor the release PR sets. Wherever a stable version is
chosen (the installer's `stable` channel, the release job, the upgrade test) it is `X.Y.0` only;
`PPMA_CHANNEL=nightly`, the installer's default, installs the newest `X.Y.Z` (Amendment 19). The
same job publishes each nightly tag as a *prerelease* GitHub Release (Amendment 18, #1896): the
release page shows the newest build, while GitHub's *Latest* and the `stable` channel stay on the
newest `X.Y.0`. Every release carries its own signed connectors (Amendment 19): the release job
signs an index for the newest tags, stable or nightly, and `ppma_bridge.connector_download`
downloads from the tag the install's record names (`ref` `ppma-v<version>`).
`scripts/install.sh` runs the module by path before PPMA is installed (git for a checkout with
history, the compare API for its shallow clone) and records the result in `desktop.json` and the
tool environment's `install.json`; `scripts/install.ps1` does the same on Windows (#1315). The
running PPMA (`build_version()`) reads that record, then
its own checkout's git (`+dirty` with local edits), then the installed floor `+unknown`, and names
it in `ppma --version`, `/_local/status` (`version`), `/_local/about` (with the commit, the
install record and the platform, for Settings → General → About PPMA, #1314), provenance (`Source.app_version`) and the
backup and export manifests; the tray shows `desktop.json`'s. Standard library only. Under
#152 no component imports another: they depend on `common`, and only `bootstrap` wires
implementations together. Inside a component, modules form a star (one orchestrator; leaf modules
import only `common` and the component's own `_common`). Until then, CI enforces the layer order in
§11.

**Internal profiling (#1530, ADR-0048).** `common.profiling` is the diagnostic port: the `Profiler`
Protocol (`trace`, `span`, `capture`, `attach`, `enqueue`, `adopt`, `observe_usage`, `enabled`), its
`ProfileScope`/`TraceScope`/`ProfilerControl` Protocols, the frozen `TraceLink`, `QueueHandle`,
`UsageObservation` and `ProfileStatus` values, the closed 44-name `SPAN_NAMES` vocabulary, and the
stateless `NULL_PROFILER`/`NO_PROFILING` an unwired component gets by default. It imports nothing
and does no work: with profiling off every call is one attribute read and returns a shared null
scope whose `__exit__` is `False`, so exceptions and cancellations propagate unchanged. The
implementation is the composition root's: `bootstrap/profile_collector.py` (traces, spans, atoms,
bounds), `bootstrap/profile_records.py` (fixed record shapes, `UsageTally`), `bootstrap/profile_writer.py`
(bounded queue, daemon thread, rotation, torn-line repair, degrade) and `bootstrap/profiling.py` (the
switch: `profiling.json` beside `engines.json`, generations, states). `bootstrap` decides once where
usage atoms come from (transport `provider`, logical `adapter_aggregate`, opaque `external_aggregate`)
so one call is counted once; totals are sums of those atoms only, never a delta of a running tally.
`docs/specs/internal-profiling.md` has the coverage table, the token rules, the bounds and the known
gaps.

### Code map

| Component | Built modules | Planned |
|---|---|---|
| API | `api.app`, `api.sse`, `api.auth`, `api.local` (`/_local` observation), `api.gui` | `recall` read route and MCP (ADR-0020, #94) |
| Runtime | `runtime.service`, `lanes`, `delivery`, `dispatches`; `runtime.ingress.{doorbell, router}`; `runtime.timers.{activation, scheduler, backup}`; `runtime.observe.{tap, activity, owed}` | command delivery/expiry recovery (#92) |
| Epistemic Core | `core.core` (the `Core` seam), `triggers`, `decisions`, `records`, `observations`, `calibration`, `expiry`, `commit`, `credentials` (app tokens as committed records, ADR-0030), `flow` (labels, clearances, rule 13; ADR-0033), `dispatch_diagnostics`, `asking`, `views`; `core.facade` (facade: `commits`, `events`, `wake`, `timers`, `imports`, `flow`); `core.surface.*` (entry, primitives, verbs, categories, render, menu, chunking, size); `core.retrieval.*` (types, `search` the menu's candidates by ID/handle/context/words, `lookup` the whitelist read, #1767); `core.plugins.*`; `core.skeleton.*` (nodes, links, explain); `core.ingestor.*`; `core.commander.*` (plans, plan_check, tools, wakes, work) | bridge re-check of flow policy (#137); media routing live; Codex/opencode agents |
| Missions | `missions.sandbox`, `worker`, `staging` | scope (#169); long-lived missions (#170); durability (#171); isolation (#164) |
| Storage | `storage.ports.read`, `write`, `backup`; `storage.adapters.memory`, `sqlite`, `files`, `backup` | other backends; a derived index builder |
| HyperAgent | `hyper_agent.ports.{types, harness, errors, ask, tasks, service}`; `hyper_agent.adapters.agents.{fake, claude_code, _sandbox, openai_compat, llm_client, replay, routing, chain, runtime, pool, call_policy, tally, trust, jiuwenswarm}`, `adapters.harnesses.{ask, roster, jiuwenswarm_a2a, jiuwenswarm_http}`, `adapters.replay.cassette` | #154–#161, #165; JEV (#91), Qwen-VL (#90) |
| Common | `common.version` (the build version, #1262) | boundary types and Protocols (#152) |
| Composition | `bootstrap.build(profile)`, `bootstrap.wiring` (agents, the object graph, plug-in dirs), `bootstrap.data_dir`, `bootstrap.backups`, `bootstrap.suite_guide`, `cli` (`serve`, `backup`, `restore`) | local engine processes (#165) |

### Path translation (#186, ADR-0023)

One directory per component since 2026-10-13. Dated plans, specs and ADRs keep the old paths;
read them through this table.

| Before | Now |
|---|---|
| `bootstrap.py`, `demo_config.py` | `bootstrap/__init__.py`, `bootstrap/suite_guide.py` (2026-10-17) |
| `runtime/{doorbell,router,sequencer}.py` | `runtime/ingress/` |
| `runtime/{activation,scheduler}.py` | `runtime/timers/` |
| `runtime/demo.py`, `demo_clock.py`, `demo_tap.py`, `demo_activity.py`, `demo_ids.py` | `runtime/demo/…` until 2026-10-17; now `runtime/observe/{tap,activity,owed}.py` (the clock, controller and ids are gone, ADR-0031) |
| `epistemic/*.py` | `core/*.py` (`epistemic/core.py` → `core/core.py`) |
| `epistemic/pipeline.py`, `_pipeline_<x>.py`, `_context_select.py`, `_dispatch_scope.py` | `core/pipeline/__init__.py`, `<x>.py`, `context_select.py`, `dispatch_scope.py` |
| `memory/` | `core/memory/` |
| `agents/` | `missions/` |
| `persistence/{read,write}.py` | `storage/ports/` |
| `adapters/storage/` | `storage/adapters/` |
| `gateway/` | `hyper_agent/ports/` |
| `adapters/models/*.py` | `hyper_agent/adapters/models/` |
| `adapters/models/demo.py`, `_demo_<x>.py` | `hyper_agent/adapters/models/demo/__init__.py`, `<x>.py` |
| `adapters/harnesses/` | `hyper_agent/adapters/harnesses/` |
| `adapters/cassette.py`, `fixtures.py`, `_fixture_times.py` | `hyper_agent/adapters/replay/cassette.py`, `fixtures.py`, `fixture_times.py` |

`tests/` mirrors the same tree (`tests/core/`, `tests/storage/adapters/`, …). Provenance actor
strings follow the module path (`ppma.core.memory.surface`).

### Reviewed code publication and CI progression (#2003)

Commander guidance connects reviewed patch discovery to the existing owner-confirmed delivery
service, then follows the returned PR/head with the code connector. Local delivery records preserve
the originating command and decision for Feed confirmations, distinguish direct owner API calls,
and leave old origins unknown. A successful HTTP publication is never autonomous E2E evidence.

A later confirmed repair may name a prior delivery with `update_of`. The stored receipt fixes its
PR, repository, PPMA branch and expected head; the patch base must match. GitHub revalidates that
open PR and the remote head, then accepts only a normal fast-forward push. In code-enabled approved
repositories, work bound to a PR is prepared at its verified same-repository PPMA head before the
agent starts (`runtime/repair_checkout.py`); the shallow checkout retains no credentials/remotes and
is preserved on resume. Preparation and resume require the PR URL, repository, branch and SHA to
match a successful delivery in the same space. Commander never hands a publishing token to Missions.

Draft creation and ready-for-review stay separate. The code connector's `ready_for_review` requires
owner confirmation and an expected SHA. `pr_status(required_checks=[...])` reports the named gates'
check-run and commit-status evidence, including `merge-gate` when requested. A skipped/unknown or
missing check, draft, incomplete read or changed head cannot establish a pass. The list is policy
input, not an inferred merge authorization. See ADR-0051: a real Commander run produced the live
trace from issue #2106 through mission publication to PR #2188 (status entry
`2026-11-01-live-mission-publication-trace.md`); the PR-metadata gap it exposed stays open (#2237).

## 4. Memory: entries and surfaces

The decisions are ADR-0025 and ADR-0026; the detail is `docs/specs/epistemic-core-v0.md` §4–§12.
Three levels, raw to meaning:

1. **Ledger** — every message in or out, append-only. The history.
2. **Entries** — what PPMA holds. One kind of thing: a claim (one readable line plus structured
   data), its category, `origin` (`user`, `app`, `extracted`, `inferred`; derived from the event's
   real source, never from a model answer), a confidence the model sets (1 for what the user or an
   app stated about itself), a tier (`profile` for long-term entries, `situation` for short-term
   ones with an `until`), typed links (`evidence_for`, `derived_from`, `about`, `contradicts`,
   `part_of`), a lifecycle (`active` or `retired`, with the replacing entry) and its evidence as
   replicas. There are no hubs, no importance score and no pins: a `user.correction` is user input
   at confidence 1. One that names its statement and an `action` (*What PPMA knows*' Edit,
   That's wrong, Forget this, #1032) the Core applies itself after the model's verbs
   (`core/ingestor/corrections.py`, spec §14 rule 18, ADR-0025 Amendment 2, accepted): the
   entry is retired, replaced by a user entry (or by nothing, for `forget`), which no app
   changes after. An app's own record stays (rule 10): the user's entry (for *Forget this*, "the
   user asked PPMA not to rely on this") stands beside it, linked `contradicts`, prevails as the
   newer claim and marks the record `challenged` on every surface (`core/surface/challenges.py`,
   #1143) until that app reports a change, which takes the user's entry back (spec §14 rule 19). An
   app's record a model bound to a verb that was dropped (an entry id that does not exist) is
   observed as its own entry, never lost (spec §14 rule 20, #1318). One item several apps
   report is one entry holding each app's handle: its item id, container and `changeable`
   (ADR-0046, `core/surface/handles.py`, `core/ingestor/handles.py`). Only the Core sets
   handles; the Commander sees them and the read-only guard reads the target app's. An app's own
   attested report that changes an item it already holds the handle for updates that entry
   (`replace` a situation's claim, `supersede` a profile entry) instead of adding a second entry
   for one item (#697, spec §4).
3. **Skeleton** — the permanent record of what PPMA did and why: a node per event, entry,
   decision, command, outcome, mission, plan and plug-in version, with typed links and a one-line
   summary, written in the same commit as the change. `explain` reads it.

**Two surfaces, derived by confidence.** The external surface is every active entry at or above
the threshold (0.5 by default; a category plug-in may override); the internal surface is the
other active entries, held as hypotheses. Bare holds are on neither: an app's report that nobody
holds a piece of work, with nothing else true of it, which rule 15 reads but no surface shows
(ADR-0039 Amendment 1, #1107). The split is a view, not state. The external surface is what the Commander
acts on and the only thing an outsider sees (missions, chat agents, `about_me`); the Ingestor's
gate and jurisdiction see both. Rendering shows id, category, claim, key data, origin, confidence,
tier, `until`, links, open work, evidence count and times, **never the replicas** (spec §14 rule 6).
A task that reads a full surface renders it through the stable, append-only layout
(`core/surface/layout.py`, #677): per `(space, surface, task)`, the remembered base verbatim, then an append-only log of the lines
that changed since under a fixed separator (a later line for an id wins). An entry that left
the surface, by any path, appends a removal marker and keeps its old line in the base (#1387);
every stable-layout ask counts the ids the layout still carries (`SurfaceLayouts.held`) in its
labels, so each line it sends stays covered (ADR-0033). It rebases to the plain rendering when a
departed line showed an answered command or dispatch, or a shown answered open work settled,
when idle, when the log outgrows the base, when departed lines pass `FLUSH_SHARE` of it, or once
re-sending the log and those lines has cost one rebase at `PPMA_CACHE_PRICE_RATIO` (rent or
buy), so a provider's token-prefix cache holds across asks. The gate's slice, the jurisdiction
slice (#1114) and a sliced trim are partial views and always render plain.
How asks, surfaces and engine sessions keep the prompt cache today, task by task, is recorded in
[`docs/specs/prompt-cache.md`](docs/specs/prompt-cache.md) (#1403).

**The only memory rules** are nine primitives in pure code (`core/surface/primitives.py`):
`create_entry`, `set_claim`, `set_confidence`, `set_tier`, `set_until`, `add_evidence`,
`add_link`, `remove_link`, `retire`. Ids must exist; a retired entry is read-only; an app's own
record (`origin: app`) and the user's (`origin: user`) change only by that app or the user, while
the Core may retire a situation's attention, an app's only once its `until` has passed (an app's
record is retired only by its app until then: rule 10, ADR-0025 Amendment 1, #1122); of a
contradiction between the user's correction and apps' records the claim stated last prevails
and the other is marked `challenged` (rule 11, #1143); `until` exists only on situations. **Verbs are data**
over the primitives (the built-in nine: `observe`, `reinforce`, `replace`, `supersede`,
`contradict`, `promote`, `link`, `resolve`, `deactivate`), and **categories are data** the model
reads (the built-in ten: `fact`, `goal`, `preference`, `pattern`, `relation`, `commitment`,
`episode`, `decision`, `procedure`, `concept`). A jurisdiction answer is a list of verb
applications; an invalid one is dropped with its reason and the rest apply.

**Plug-ins** extend both: categories, verbs, app usage instructions and the suite guide are state
records in the system space, read on every call, namespaced (`<app>.<name>`), extension only (a
suite never replaces a built-in or another app's plug-in), each version a skeleton node. They
enter prompts as untrusted text; the primitives bound what they can cause.

## 5. Attention: `until`, the exit check, size

- **`until`, decided by the model.** Jurisdiction sets a situation's `until` when it creates or
  changes it, and new evidence may move it. When it passes, a committed `until` timer fires and
  the Commander's **exit check** decides: keep (a new `until`), act (a normal Commander wake) or let
  go (the entry is retired with the reason). Letting go retires attention, not truth. Profile
  entries have no `until`. There is no decay curve.
- **Abnormal things surface.** Jurisdiction is asked what in the input deviates from what PPMA
  holds (goals, patterns, preferences); an over-target meal becomes a situation because it is
  abnormal, not because meals are tracked.
- **Size is a trigger, not a budget.** The surface itself has no limit; one ask does. Every ask
  that reads a surface reads the part of it closest to what the ask is about, under its own budget
  and by one deterministic ranking (`core/ingestor/closeness.py`): the gate (4k, #950), the stages
  that create entries (6k, #1114/#1672), the Commander's decide (6k, `core/commander/decide_slice.py`,
  #1244) and the exit check (6k, `core/commander/exit_slice.py`, #1169); below the budget the ask
  carries the surface whole. With `PPMA_SURFACE_MENU` on (off by default, `core/commander/reading.py`,
  #1767) the decide ask instead carries a menu bounded at 1 500 tokens beside the entries its slice
  expanded in full — the must entries, the top prefetch hits, the profile tier and the ones expiring
  within the day, with the rest of the search page left as menu lines rather than expanded to fill
  the budget (#1919) — and the menu says in its own header how much of the surface it shows. A preview
  is never read as the entry: an effect a decision bases on an entry the ask only listed is
  withheld rather than acted on. A whole or sliced surface declares no read set, and then nothing
  is withheld on those grounds.
  After an entry commit the Core measures the rendered surface (estimated tokens); above the trim
  threshold (64k by default) it emits `ppma.surface_oversize` and runs one trimming pass, a
  jurisdiction ask with the same verbs, recorded with the size before and after. The surface has
  no limit (#953), but one ask does: a surface over `TRIM_SLICE_TOKENS` (16k) is trimmed in slices
  by category, one ask each (`core/ingestor/trim_slices.py`). Whatever the asks did, the Core then
  retires the situations whose `until` has passed (`core/ingestor/shrink.py`, #835), never stated,
  lasting or held entries. Only a pass whose every ask answered moves the next trigger; a failed
  ask keeps it and the next pass waits `TRIM_RETRY` (`core/surface/size.py`, #1148).
- **Silence** (ADR-0011): a command whose deadline passes with no outcome gets `no_outcome` from
  its committed expiry timer, and its open work becomes `silent`; that wakes the Commander like an
  outcome, with the silent record in `WOKE_BY`. The decision that sees a finished record
  (`answered` or `silent`) settles it (#377).

## 6. The Ingestor and the Commander

Two modules of the Core that run asynchronously (ADR-0026). Both commit only through
`core.commit`; the facade `EpistemicCore.handle` is the single entry point and commits once per
call with an optimistic version (plan §9.1) — an event the early path split into a gate commit and
an ingestion commit is two calls, one commit each, and never a second commit per call
(ADR-0026 Amendment 1, #405).

- **Ingestor** — one event at a time per space, in ledger order: **gate** (noise or digest, which
  categories; `user.*` events, outcomes, answers and mission reports skip it), **extract** (records
  from the event alone, each marked `asserted` when it is the app's own record), **jurisdiction**
  (verbs over the slice of both surfaces closest to the records, #1114), one commit. An outcome
  lives on its command's work record and becomes an entry only when it can change a belief: a
  query's answer, an `expired` or `failed` outcome and a plainly shown notice (#688) reach no
  model; a plain auto-shown notice also leaves its answer and label on record without waking the
  Commander (#721). Any other outcome is extracted with its `COMMAND` (#297). A
  `user.request` always reaches the external surface: if the model created nothing for it, the
  Core adds an `episode` situation itself (rule 2). An app event that responds to something PPMA
  has no record of (jurisdiction's `unplaced`) marks what it created `unplaced`, or an `episode`
  that holds it, and wakes the Commander (rule 12). A confirmed command-stream outage and its
  recovery also go through ordinary intake, but whether the outage's entry still holds is not the
  model's to judge: the Core records the entries a disconnect event created under
  `outages/<app>` and retires them when an `ok` status of the same app is ingested — in the
  same run, a later one, or at once when the ok was ingested first (`core/ingestor/liveness.py`,
  #603). **Batch
  intake**: an import session (`import.started` … `import.finished`) is held record-only by the
  router and ingested on close in chunks of whole days, extract and jurisdiction per chunk, each
  chunk a resumable commit.
- **Commander** — wakes on an external surface change, an answer or outcome tied to open work
  (except a plain auto-shown notice, whose answered work waits for the next wake, #721), a
  due plan step, an `until` passing, or a finished batch. Wakes are `surface/wake/*` records, so
  they coalesce and survive a restart. **One `ask`** with the external surface (the part of it
  closest to the wake past `DECIDE_SLICE_TOKENS`, #1244), what woke it, the
  open work, the tools (manifests, usage instructions, the standard `ui.*` commands) and the guide
  returns a review, commands, a dispatch, plans or a reason for silence. `about` binds each to the
  entries it serves, and answers come back to those entries' open work, so the next wake continues
  instead of re-deriving.
- **Early wake and the durable continuation (#405, off by default).** The gate is the first thing
  the Ingestor asks, and its verdict already says whether the user is waiting; the latency that
  matters is everything after it. With `PPMA_FAST_EVENTS` on, a digest verdict the gate marked
  `fast` commits the gate checkpoint and the early Commander wake and **stops**: extract and
  jurisdiction are owed as a typed, durable continuation (`ingest/<event_id>`), which the Runtime
  queues after the wake on that same single-worker response lane and re-queues on restart for as long as the record says the ingestion is
  unfinished. The event is never re-routed and the gate is never asked twice for it, and a crash
  between the two commits loses neither the event nor the early answer. The early wake is decided
  on the verdict alone, so it may tell or ask the user and nothing else
  (`core/commander/allowlist.py`: `ui.notify`, `ui.ask`, `resources.read`, or a manifest tool
  declared `effect: none`; a plan, a dispatch, a brief or a mutation is recorded as unmet and
  waits for the wake the finished ingestion brings), its confidence comes from the calibrator's
  `fast` phase with `phase` in the basis, and the effect it issued is remembered against that
  event (`core/commander/receipts.py`) so the later wake does not repeat it. Rules 1 and 12 are
  untouched: user events, answers and outcomes never stop at a gate, and a batch import owes no
  continuation.
- **Per-command validation, never a whole-decision gate.** An unknown `(target, type)`, or a
  standard command whose args fail its payload model, is an **unmet capability**: recorded in the
  basis, visible, and the other commands still issue (rule 9); a bare tool name (`suggest_meal`
  to `diet`) is first read as the target's own declared tool (#1008). A user request whose wake
  issued nothing user-facing (no `ui.*` command, no effect tool of the requesting app) gets a Core
  `ui.notify` in the Core's own words, never the model's review (rule 2, #1008); in the PPMA inbox,
  which showed the request when it came (#695) and answered it from memory beside its intake (a
  converse turn, ADR-0040), the Core adds nothing. An effect bound to an
  `unplaced` entry, or whose declared `premises` resolve to nothing on record, is withheld as
  unmet (a `ui.*` command may name an unplaced entry as its premise); an unplaced entry no `ui.*` command names gets a Core `ui.notify` (rule 12, ADR-0032). A move or remove
  command on an item its app can read but not change (entry data `changeable: false`, #1092),
  and a `ui.ask` offering PPMA moving or deleting it, is withheld the same way: the new event
  goes to PPMA's calendar and the user changes the original. The newest `writable` report wins,
  even one intake has not reached yet: it is kept per item when the event is recorded (#1123).
- **Health copy** (#1033, #1113): every text the user reads is the model's words, so the rule
  lives in the framings: the decide framing (prompts doc §5) and the converse and request-box
  framings (§10, `HEALTH_WORDING`) say that text about the user's health describes what was
  observed and suggests a doctor, and never diagnoses or names a condition. Behind them is a
  deterministic check (spec §14 rule 21, `core/flow/health.py`): a `ui.notify`,
  `ui.deliver_brief` or `ui.ask` bound to a declared-health entry — or copying one, as rule 13
  reads a copied surface fact — whose text names a condition or
  suggests no care is withheld as unmet — a plan's `ui.*` effect step included, checked when it
  fires and again as it is committed, and health copy when the plan binds such an entry or the
  install-time flow that wrote it carried one (`Plan.flow_sources`) — and a converse reply that
  names a condition, or that copies such an entry and breaks the rule, is asked once more with
  the rule restated and then replaced by the Core's own words in the turn's language. Emergency
  advice (a hospital, urgent care, "the ER", an emergency number directly after call/dial/phone —
  not a bare reading) counts as suggesting care, and a condition spelled apart or hyphenated
  ("A-fib") counts as naming it, in either Chinese script.
  `tests/api/test_system_health_copy.py` checks the framings and the check; `tests/live` checks a
  real model's copy.
- **Confidence** (invariant 10): every command passes the calibrator before it is emitted; the
  model's own number never leaves PPMA unchanged. `issue` gives it a configured prior (the suite's
  per command type, `--calibration`, ADR-0013; the `fast` prior on an early wake). For a normal
  model-origin command, `raw_weight` (default and maximum 0.5) forms an effective prior
  `prior + raw_weight * (raw - prior)`, so the uncalibrated self-rating can never outweigh the
  configured prior. Fast-phase commands and plan steps do not use this adjustment. Below
  `min_labels` judged outcomes the effective prior is emitted directly; after that, the existing
  #821 beta-binomial calibration moves it using outcomes per (phase, origin, app, type) and, for a
  model's command, per raw-confidence band (< 0.5, < 0.8, ≥ 0.8; a band is centred on the tool's
  other bands, so each label counts once). Thus judged outcomes increasingly dominate while the raw
  score remains only a bounded prior centre. Judged means a person answered (`path: asked`):
  `executed` is correct, `rejected`/`modified`/`dismissed`/`failed` are not; `expired`,
  `no_outcome` and every `auto` outcome are left out (an auto-executed command would feed the
  calibrator its own output). Each learned command commits `calibration/issued/<command_id>`
  (bucket, raw, configured prior, effective prior when used, emitted) with its decision; the fit
  joins it with `calibration/labels/<command_id>` through `StateReader`. `[learning]` in the
  TOML sets `min_labels`, `strength` (10), `raw_weight` (0.5) and `enabled`.
  `/_local/status.calibration` reports the Brier score, a reliability table and the judged labels
  per bucket. Deadlines come from `ExpiryPolicy`; a command already past its deadline is withheld.
- **Plans** are versioned state with committed timers per step occurrence: an **effect** step
  issues its pre-approved command with no model call (rechecked against the current manifests when
  it fires), a **review** step wakes the Commander with its question. `amend` bumps the version and
  discards the older timers; `stop` ends the plan. A plan's steps run only while it is active.
- **Dispatches** are one `mission.run` ask with tools and a budget derived from the deadline, run
  by Missions in a sandbox; the report returns as `ppma.mission_reported` through the Ingestor. A
  failed mission keeps its bounded diagnosis on the dispatch record (#253).
- **Failures** (rule 11): a malformed answer is re-asked once behind `ask`, then recorded
  (`ppma.trigger_failed` plus an explainable NOOP decision) and PPMA continues; a transient error
  is retried by the lane before the first commit.

## 7. Boundaries

- **North contract.** The only thing app repos share with this repo (`docs/contract.md`): events in,
  commands out, over one ingestion path. Apps report facts; PPMA decides. Registering a manifest grants
  event receipt, resource reads and the right to *propose* tools; executing effectful tools stays guarded
  by the app's execution policy (ADR-0011), whose manifest defaults follow the tool's effect
  (ADR-0045). Additive changes only; breaking changes need a version bump.
- **Missions.** Delegated work launched on `DISPATCH`, sandboxed, possibly long-lived (§3, #172). Its
  results are proposals until the Core accepts them. Missions propose, never commit.
- **Bridge** (planned, #137). `ppma-bridge` is a package in this repo that imports only
  `ppma_contracts`. To PPMA each connector is an ordinary app; the bridge takes over the app-side duties
  (execution policy, outcomes, expiry) for apps that cannot, and hosts the shared inbox.
- **Flow policy** (ADR-0033; #137, #159). Sensing is open: every app feeds one memory. Egress is
  cleared: each event type carries a sensitivity label, the owner pins which labels may flow to which
  app, and the Commander withholds every command (and plan step) whose provenance carries a label
  its target is not cleared for. HyperAgent applies the same labels to model vendors and
  third-party agents (trust levels, #159); the bridge will repeat the app check outbound.
- **Chat** (ADR-0020, Proposed). PPMA runs no chat loop and puts no gate in front of a chat. If the user
  wants to chat, a goal-oriented agent the user chose does it; PPMA is that agent's read-only memory pool
  (views, `explain`, and a new additive `recall` route), reached through an MCP server, and it never
  writes memory. The only gate is observation: the chat host posts each turn and action as app-namespaced
  events, and intake handles them like any event. A turn addressed to the chat agent is not a
  `user.request`, and PPMA never replies in chat. The chat agent owns the effects requested in its
  turns; the host records ownership and action progress with causal links to the turn and resulting
  app records/events. Observed plans or imperatives do not authorize PPMA to duplicate those effects;
  missing progress or failed actions do not delegate them. A handoff requires a separate explicit
  `user.request`. PPMA may still react to resulting app facts with distinct proactive work.
  On acceptance this supersedes ADR-0009's two-entrance
  bullet; after the demo the contract adds `recall` (additive) and deprecates `/converse` as a chat
  surface for other apps. PPMA's own request box keeps a one-shot converse answer beside each
  `user.request` (ADR-0040, accepted: amends ADR-0020 decision 5 for PPMA's own app).
- **Extending memory.** A suite adds categories and verbs as namespaced plug-ins (state records, never
  code), registered at startup (`--plugins`) or at runtime; they extend PPMA's built-ins and never
  replace them or another app's (ADR-0025, which supersedes ADR-0013/0017's scope rule). A verb may
  only compose the nine primitives; logic beyond that is a PPMA release.

## 8. Domain knowledge

Apps are the domain specialists; PPMA has no domain modules (ADR-0013). Domain computation lives in apps
and is exposed as event facts or `effect: none` query tools. The cross-app **playbook** — beliefs about
how plugged-in apps relate and when to poke which tool — is plug-in text today: each app's usage
instructions and the optional suite **guide**, both in every Commander prompt and versioned in the
skeleton. Learning it as `procedure` entries from outcomes is a later feature (#146); a suite seeds
it but never ships code into PPMA. When
PPMA wants raw evidence an app never emitted, it records the miss instead of failing silently.

## 9. Data flow examples

**A meal photo starts a chain** (health demo S1). Wording and figures come from the apps and the
model; these are the kinds of steps, not a script.

1. The diet app estimates a lunch and `POST /messages` `diet.meal_logged{over_target, kcal_est, photo}`.
2. The doorbell records it; the router puts it on the background lane.
3. Ingestor: the gate says digest (`episode`); extract makes a record from the event (the photo is an
   attachment; extract names what it shows under `seen`, the kcal stay the app's); jurisdiction sees this week's two over-target meals on the surface and the weight
   goal, `observe`s an `episode` and creates a derived situation ("this week is drifting from the
   goal", `until` the end of the week). One commit; a wake record.
4. Commander: one ask over the external surface returns query commands (`diet.energy_balance`,
   `workout.estimate_duration`) about that situation; they are validated, calibrated and issued.
5. The answers return as `command.outcome` events, settle the open work and wake the Commander,
   which issues `calendar.add_block` ×3 and a `ui.notify` about the plan, bound to the same entries.

**An abnormal heart rhythm, with no user input** (S2).

1. Thu 02:14 the health app posts `health.anomaly_detected`; the Ingestor makes a situation entry.
2. The Commander dispatches an investigation; the mission reports a warning and proposes a plan.
3. The Commander installs a plan: review the readings every 12 h, `health.set_monitoring{high}` now,
   a morning `ui.notify` + `ui.ask`. Effect steps run on their timers with no model call.
4. The user ignores the ask: its expiry records `no_outcome`, which wakes the Commander.
5. Wed `health.monitoring_completed{episodes: 0}` arrives; jurisdiction resolves the situation on that
   evidence, and the Commander stops the plan and issues `health.set_monitoring{normal}` and an
   all-clear `ui.notify`.

## 10. Route A / Route B

Apps are built against the north contract from day one, so the engine can be swapped underneath. Route A:
fast demos using existing harnesses + LLM APIs, possibly on Orbit (integration postponed until after the
demo). Route B: PPMA on engines we own: System-1 (JEV-class) models + LLMs + memory-native models. The
conformance suite is the referee: any backend that passes it can serve the apps. The first Route A target
was the health suite demo (`docs/plans/2026-10-09-route-a-health-demo.md`); that suite is retired
(#1028) and real apps link through the bridge and `connectors/`.

### Continuing watches (#170)

With `PPMA_MISSIONS=on`, Core may approve `DispatchRequest.watch`: an active owning surface
entry, an explicit lifetime and next review, and exact event patterns from linked manifests.
The earlier hub terminology maps to this owning entry (ADR-0025). Core commits the task, grant,
route boundary and publication intents together; subscribed facts still take normal ingestion.
A reviewed execution ends its attempt and releases execution locks, while a continuing task
stays `waiting/stopped`, retaining its subscription, workspace and reviewed checkpoint.

Commander reads the committed watch in `MISSIONS` and may extend its time, continue with one
fresh bounded attempt, or finish by revoking authorization. A continuation carries the previous
attempt's verified stop evidence, never infers it from a missing handle. The existing Host drain
checks model-selected review times and newly ingested routed inputs and commits deduplicated
Commander wakes; no domain duration or medical conclusion is coded. Expiry or retirement of the
owning entry revokes the watch with the existing confirmed-stop rules. Owner validity is also
rechecked in the authorizing CAS and execution claim: missing, retired or unplaced owners cannot
extend or start another cycle while waiting for the periodic drain. One-shot requests keep
`watch=None`. Mid-run injection and aggregate-budget/restart guarantees remain #279/#171.

## 11. Invariants (enforced where possible)

Mission timeout diagnostics (#2187) retain attempt-local, content-free execution observations
through the outer worker cancellation: selected engine, last CLI phase, tool call/result counts.
The observations cross the existing Harness/ask ports only in memory, carry no prompt, reasoning,
tool arguments or outputs, and establish neither capability nor successful effects.
Commander publication guidance checks repository contribution requirements, explicit issue links
and required body declarations before preparing the owner's publication confirmation.

Configured-engine outages (#679) leave accepted observations pending: the Runtime waits before
handling when main is disconnected and parks a trigger on `EngineUnavailableError`, resuming at
most once per 30 seconds with a fresh Core view and ask budget. Ingress still records through the
Core. No terminal failure decision consumes the event during an outage; shutdown cancellation
leaves it for the existing ledger recovery (ADR-0031), and committed wakes/timers retain their
existing recovery. Model-free timers may still run. Shape, per-request budget and clearance
failures retain their existing semantics. The optional System-1 slot falls back to main on an
outage. These are lifecycle changes within the existing Runtime/HyperAgent ports, with no new
ingestion or storage-write path.

SQLite store shutdown (#825) waits for its in-flight snapshot and explicitly drains that snapshot
before closing an owned connection. It does not depend on done callbacks being scheduled before
the next drain check; cancellation shielding and caller-owned connections retain their semantics.

Failed dispatch review preserves the Gate verdict alongside bounded harness report/evidence and
worker log in an internal `diagnostics` field (#253). Both the default and pipeline review paths
commit it, and so does the v0 Core's mission-report handler (the mission outcome stands in for the
Gate verdict); the ledger tap projects it with a combined summary. `/_local/status` lists the latest 20
`failed_dispatches`, without treating terminal failures as waiting work. No diagnostic text is
accepted as an effect, and the published dispatch event schema remains unchanged.

Internal profiling (#1530, ADR-0048) is a side channel, not a state change: records go to
`<data_dir>/logs/profile.jsonl` only, no Core judgment, calibration, budget, route, permission,
clearance or mission lifecycle reads them, and nothing here writes PPMA state (invariant 3). It is
off by default and, while off, takes one attribute read and no clock, id, context variable, dict,
serialization or queue. Its totals are sums of atomic `model_usage` records — a parent's number is
an inclusive rollup, a replay lists its recorded tokens with zero spend, and an unreported call is
`unknown` rather than `0`; no running tally is ever subtracted. Everything it holds is bounded
(queue, record size, live traces, spans per trace, file size and rotations) and every loss is
counted, so a slow or full disk degrades the diagnostics and never the business path. No prompt,
answer, path, URL, key or exception message can enter a record (§9 of the spec).

| # | Invariant | Enforced by |
|---|---|---|
| 1 | Apps report facts; PPMA decides. Apps never send commands to PPMA. | contract (`/messages` rejects commands) |
| 2 | One ingestion path: all app→PPMA traffic is events on `/messages`. | contract, conformance |
| 3 | Only `core.commit` writes authoritative state (imports the storage write ports). | import-linter |
| 4 | Missions (`missions`) never touch Storage or the Epistemic Core (memory included); they propose via staging. Restated by the Missions ADR (#169). | import-linter |
| 5 | Vendor SDKs only under `hyper_agent.adapters` and `storage.adapters`. | import-linter |
| 6 | No component imports an `adapters` package, and ports never import their adapters; only `bootstrap` wires them. | import-linter |
| 7 | `ppma_contracts` depends on nothing in `ppma`. | import-linter |
| 7a | Current layer order: api > runtime > (core \| missions) > (hyper_agent \| storage) > common; siblings never import each other; `core.surface` imports no other `core` module and no other component; `common` imports nothing. Planned (#152): no cross-component imports at all; shared types and Protocols in `common`; star-shaped modules inside a component. | import-linter (current layers); #152 replaces them |
| 8 | Contract changes are versioned; breaking ⇒ version bump. | CI contract check |
| 9 | Provenance is always recorded internally. | review, tests |
| 10 | Emitted confidence is calibrated. | review, tests |
| 11 | User-pinned settings are never overridden by learning. | contract, conformance |
| 12 | No real model calls in tests or CI. | `live` marker, no secrets in PR CI |

## 12. Open questions

The open questions live in `AGENTS.md` §15. One addition from this document: **which agents may read a
space's memory** (ADR-0020) — auth v0 (ADR-0030) makes those reads owner-only until reads are
filtered by principal and flow policy (#137).

Decided on 2026-10-13, ADRs still to write: the bridge and connectors (#137), flow policy (#137),
HyperAgent's scope (#153), Missions (#169), component boundaries and `common` (#152).

### Local engine configuration (#289)

The default CLI uses configured engines behind a stable `Agent.ask` proxy, wired by
`bootstrap`; Core/Missions do not import concrete adapters. The GUI local settings
API updates that proxy for subsequent calls without restarting PPMA. Credentials
live in the native OS vault, configuration JSON contains no provider keys, and the
settings API uses the same owner token as strict auth. `--profile fake` remains
offline. See `docs/specs/hyperagent-runtime-settings.md`.

The optional local-model install and managed-runtime restart are separate GUI actions (#773),
with distinct client methods and rendered-button regression tests. HyperAgent's process-local
diagnostics also estimate API tokens replaced by direct live local replies, excluding fallback
and replay. Bootstrap joins these content-free counters to `/_local/status` for the home
token dock; actual usage is preserved and no Core/Storage commit or shared ask-port change is made.

The home dock also reads CPU/RSS for the configured local Ollama service (#773). Bootstrap owns
one read-only HyperAgent adapter sampler with the server lifespan; OS work runs off the event
loop, and `/_local/metrics/local-runtime` reads only its cache. The two-second resource poll is
independent of token/status polling. Measurements cover the listener's process tree (shared runtime
work included), not model file size or isolated GPU allocations; unknown/stale gauges stay unknown.
No new ask port, Core state, model call or durable write is involved.

Local routing details are recorded in [ADR-0052](docs/adr/0052-optional-local-model-task-routing.md):
HyperAgent admits conversation, event gating and extraction; exit checks, jurisdiction, intake,
Commander decisions and mission execution retain their existing chain. Native Ollama uses bounded
async streaming, a RAM-sized per-request context, and runtime generation counters for tokens/s.
The 120-second interactive deadline includes queue, repair and backup; longer background budgets
stay separate. With the switch off, routing is API-only, failures included (#1767 §8.3.1).
Per-task live/replay usage and the five-row numeric home dock are observations; they add no
business commit authority.

### Experimental fast-event rollout (#405)

`PPMA_FAST_EVENTS=on` opts into early low-risk Commander responses; unset keeps normal intake.
Response work has one reserved worker independent of slow intake. The Commander reads at most
8 early events per round (16,000 text characters each, attachments through the usual mechanism),
with their original source privacy labels. Fast asks expire 30 seconds after the wake was committed;
this is an execution bound, not a measured response SLO. Calibration TOML accepts `fast = 0.25`
(the default prior), independent of the ordinary per-type priors; the fast phase learns only from
fast-phase labels, so it keeps that prior until it has labels of its own (#821).

Full ingestion persists its owed post-commit hook version with the memory writes; recovery pays
those hooks without repeating extraction. Duplicate event triggers reuse their checkpoint.
Exact `(target, type, arguments)` receipts survive settled work and follow query-answer chains;
receipts are shown in later response context. Reworded actions are not semantic duplicates:
richer explicit intent amendments, admission/backpressure and measured rollout gates remain open.
The north wire schema is unchanged. ADR-0026 Amendment 1 is Proposed; keep this rollout opt-in.


Completed dispatch artifacts are read through `core.artifacts.MissionArtifacts` using the
space-scoped state and file read ports. The inbox conversation receives a bounded list of
committed artifacts with availability and authenticated local download URLs. `GET
/_local/artifacts/{dispatch_id}/{file_id}` is loopback and owner-only and always downloads
as an attachment; temporary workspace paths are never presented as permanent artifact locations.
Feed recognizes plain and Markdown-escaped local artifact links and exposes authenticated
download buttons; copying the internal URL into a browser does not supply owner authentication.

### Conversation context cost (#1649)

`core/facade/converse_context.py` selects the reply's memory before the shared ask boundary:
standalone greetings omit memory, recent file artifacts and Mission listings. Clearly targeted
turns use Core relevance with a soft 8K surface budget,
and explicit/linked/oversized relevant sources remain complete. The framing marks partial views;
broad/temporal/unmatched turns retain the full view. Selection changes neither stored memory nor
action authority. HyperAgent only admits the complete
result against its model window, now up to the reviewed 40,960 native choice when RAM permits.
See ADR-0052 Amendment 1 for evidence, privacy/deadline constraints and test requirements.

### Local-first coverage and live observation (#1672)

`local-first-switch-v4` replaces the participation dial with one **本地优先 / Local first**
switch (ADR-0052 Amendment 3): on attempts the qualified local engine first for conversation,
gate, extraction, user intake and Commander decide, and off is pure API. Off prohibits local
inference entirely — no local answer, fallback, shadow, scoring sample or generative warm-up,
including when the API fails. Attribution,
burst/batch, trim, exit checks and mission execution remain on their existing paths; failed
attribution anchors are not presented as an admitted class. Diagnostics include unqualified Core
asks as `not-qualified`, so they are visible in the real API share.

Core owns 6K soft decide/jurisdiction/intake views and the intake known-verb argument schema.
Required entries remain whole above the budget; unknown verbs retain isolated Core rejection.
HyperAgent owns shape repair/one backup, the cancellable native slot (queued conversation first),
and Boolean Qwen3 effort mapping. Low/medium use non-thinking; high/xhigh request thinking; API
effort is unchanged. Realistic output quality still needs task anchors, not a schema pass.

The settings health poll refreshes local status/counts without replacing edits, with a non-generating
local model-list probe every five seconds while visible. A failed completion retains the last
valid generation sample until its normal ten-minute expiry. CPU/RSS still use the independent dock
poll. A historical skip is labelled as historical, not the latest ask's outcome.
