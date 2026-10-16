# PPMA Architecture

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
apps → /messages → doorbell/router → intake [interpret → decompose → maintain surface]
      → commit → SurfaceChangedTrigger → action → commit → delivery → apps
      ↺ outcomes return as events; mission results return through intake
```

**Skeleton and extension points.** Everything that does the work is an extension point: an in-process
Python Protocol implemented by a module and registered in `bootstrap`.

| Fixed skeleton (kernel) | Extension points (the work) |
|---|---|
| the ledger · the stage order intake → action · the item and hub shapes · the memory verbs · the single commit path and gate · the north contract | apps (via manifest, at runtime, no code) · model, harness and storage adapters · memory categories and operations · memory policies · surface policies · lanes and profiles · suite guides (data) |

## 2. System map

![PPMA system map](docs/architecture/system-map.svg)

The picture is component level only. Outside parties point at PPMA as a whole; where they sit
hints at the component or port closest to them.

### 2.1 The four directions

| Side | What is there | What it means | Interface | Status |
|---|---|---|---|---|
| **North** | Apps: native apps (App SDK), or existing third-party apps through `ppma-bridge` connectors | The user's world: facts in, commands out | **North contract v0** (`docs/contract.md`), public and versioned | Built; bridge planned (#137) |
| **West** | Agents that *consult* PPMA (a chat agent, the user's assistant) | Read-only use of memory; what they do comes back as ordinary events from the north (ADR-0020) | Memory views, `explain`, `recall` (planned), exposed over MCP | Views and `explain` built; `recall` and MCP planned (#94) |
| **East** | Third-party agents (Claude Code, Codex, opencode, …) | Work PPMA *delegates*: autonomous, bounded, results are proposals | HyperAgent's `Harness` port, called by Missions | One bounded call per dispatch (ADR-0022); containers planned (#164) |
| **South** | Model vendors (LLM, VLM, JEV); storage backends (SQLite; Mem0-like systems only as a derived index) | What PPMA *runs on*: no autonomy, called and answered | HyperAgent model ports; Storage ports | Built (fake, replay, demo, one LLM adapter, SQLite) |

**How other software plugs in.** As an app (north: the contract, or a bridge connector), as a
consulting agent (west: read-only memory), or as an engine (south/east: an adapter behind a
HyperAgent or Storage port). Only the north contract is a published, versioned API today; the west
door will be the second. The south and east ports stay internal and unversioned.

### 2.2 Components

| Component | Job in one line | Package | Status |
|---|---|---|---|
| **API** | HTTP + SSE binding of the north contract (and later the west door); no logic | `api/` | Built |
| **Runtime** | When and in what order: doorbell, System-1 triage, lanes, timers, delivery | `runtime/` | Built |
| **Epistemic Core** | What PPMA believes and decides: intake, action, gate, calibration, commit, views; its **memory kernel** holds the pure rules for items and hubs | `core/` (memory kernel: `core/memory/`) | Built for the demo |
| **Missions** | Delegated work that can live for days: lifecycle, sandbox, supervision, routed inputs, staging of proposals | `missions/` (scope: *ADR pending*, #169; tracker #172) | Bounded one-shot dispatches built; long-lived missions planned (#170, #171) |
| **Storage** | Thin translation layer to storage backends: ledger, state, files, index; mechanical guarantees only | `storage/` (`ports/` + `adapters/`) | Built (memory, SQLite) |
| **HyperAgent** | PPMA's one formatted interface to every AI entity: model vendors (south) and third-party agents (east) | `hyper_agent/` (`ports/` + `adapters/`) | Ports and first adapters built; tracker #162, ADR pending (#153) |
| **Common** | Types that cross a component boundary, Protocols, domain-free utilities; does no work | `common/` (empty until #152) | Planned (#152) |

Also in this repo, outside `src/ppma`: `contracts/` (the published north contract), `conformance/`
(black-box contract tests against any backend URL), and the planned `bridge/` package
(`ppma-bridge`: connectors, the inbox, the vault; imports only `ppma_contracts`, #137).

**Composition root.** `bootstrap/` is not a component box. It is the one place that chooses which
concrete parts run (fake, SQLite, an LLM adapter; selected by `--profile`) and connects them. The
core may never import adapters (invariant 6), so something above it must build them and hand them
in. Under #152 it becomes the only module that imports implementations from more than one component.

**Bridge roles** (#137). A *connector* is the format layer for one existing app. The *App SDK*
(contract client, executor: policy, at-most-once execution, outcomes, expiry) is the library every
app uses, native or bridged. The *bridge host* is one process that runs connectors, the shared inbox
(an ordinary app PPMA learns to target, ADR-0018) and the token vault. To PPMA each connector is an
independent app with its own manifest and app id.

### 2.3 Interfaces between components

In-process calls today. The arrows are allowed directions; under #152 each becomes a Protocol in
`common`, wired by `bootstrap`.

```
API ──────► Runtime     doorbell.ingest(space, batch) → IngestResult
                        delivery.stream(space, app, after) → ledger entries
API ──────► Core        register_manifest(manifest); views: memory_view · dispatch · explanation
Runtime ──► Core        core.ingest(message)                   record an accepted message
                        core.handle(trigger, profile) → Handled{ActivationDecision}
                        triggers: Event · UserMessage · Timer · DispatchResult · SurfaceChanged
Core ─────► Runtime     ActivationDecision {NOOP | UPDATE_STATE | ISSUE_COMMAND | DISPATCH}
                        + committed timer intents (the scheduler reads them back from state)
Runtime ──► Missions    start a mission (envelope from the decision) → staged result
                        → back to the Core as a DispatchResultTrigger
Missions ─► HyperAgent  Harness.run(envelope) → DispatchResult
Core ─────► HyperAgent  decide · extract · perceive · generate · embed
Core ─────► Storage     read ports (everyone reads); write ports from commit only (invariant 3)
Runtime ──► Storage     read ports (ledger follow for /stream, timer reconciliation)
```

### 2.4 Processes

**One process today.** `ppma serve` runs API, Runtime, Epistemic Core, Missions, HyperAgent's side
of each call and the storage adapters together, as async tasks on lanes; SQLite is a library writing
a file. Separate processes are the apps, the bridge (when built) and remote model vendors. The
separation between components is functional, enforced by import rules, not by process walls.

Planned splits, each cheap once components are reached through Protocols (#152):

| Split | Why | Issue |
|---|---|---|
| Missions run outside PPMA's process, ideally in a container | A tool-using third-party agent must not run inside PPMA; invariant 4 is only as strong as that wall | #164 |
| Local engines (S1, VLM) as their own servers; HyperAgent is the client | GPU resources, latency, and health data that never leaves the machine | #165 |
| A separate API front | Only when PPMA serves many users | #166 |

### 2.5 Where does X go?

| If you are adding… | It goes in |
|---|---|
| A new kind of thing PPMA should remember or notice | Epistemic Core, memory kernel: a category, operation or surface policy (ADR-0017 scope rule) |
| Domain maths (kcal, free slots, anomalies) | The app, or its connector (from that app's own data only) |
| Deciding auto-execute vs ask the user | Whoever executes the command: the app, or the bridge executor (policy table, ADR-0006) |
| How confident a command is | Epistemic Core, `calibration` |
| Which app a command targets | Epistemic Core, action phase; learned playbook memory (ADR-0018) |
| What may leave PPMA, and to whom | Epistemic Core, `gate` (flow policy, #137), re-checked by the bridge; toward engines, HyperAgent trust levels (#159) |
| Signing in to Google or Strava | The bridge's vault |
| Showing the user a question | The inbox app, or any app that renders `ui.*` itself |
| An LLM, VLM or JEV call | A HyperAgent port plus an adapter |
| Work that runs for minutes or days | A mission (Missions), started by a DISPATCH decision |
| A chat with the user | An outside agent using the west door (ADR-0020) |
| A raw photo or file | The owning app; PPMA keeps a `ResourceRef` |
| When something runs | Runtime: lanes and scheduler, driven by committed timer intents |
| A new storage backend | Storage: an adapter behind the existing ports |

## 3. Components

### API — `src/ppma/api/` (Built)

FastAPI binding of the north contract (`docs/contract.md` §8). Thin: validates with `ppma_contracts`
models, hands events to the Runtime doorbell, serves snapshot reads and streams SSE. No domain logic.

### Runtime — `src/ppma/runtime/` (Built)

The persistent, doorbell-triggered daemon.

- **Doorbell & ingress** — validates app event batches before recording (ledger sequence, dedupe on
  `id`), enforces ingress rules (`check_inbound`) before anything is recorded (ADR-0011), then routes
  new events to lanes. Internal timers and dispatch results enter lanes as typed triggers; they do not
  pass the app-message doorbell. In the demo profile an inbound sequencer (`runtime/ingress/sequencer.py`)
  stages accepted messages durably (the Core's inbound stage, before the `202`) and records them
  one per idle take, in a canonical order, so concurrent app answers cannot reorder the ledger
  between takes.
- **System-1 router** — fast, cheap classification and gating (`decide` port; JEV-class models fit
  here). Most events short-circuit to NOOP or a trivial update. `user.*` events are never triaged away:
  a user is waiting, so they go to the `interactive` lane.
- **Lanes** — separate queues, each with its own concurrency and budget profile: `interactive`,
  `background`, `dispatches`. Queueing policy lives here, never in Deliberation (ADR-0009).
- **Trigger failures** — a lane retries a *transient* south-port failure (`TransientInferenceError`:
  timeout, 429, dropped connection) with bounded exponential backoff measured on **wall time**
  (`retry_sleep`), not the demo clock — the demo clock only advances when the director moves it, so
  parking a retry on it would strand the lane; an attempt that already forwarded a reply delta is
  never retried (streaming a prefix twice would corrupt the client's reply). Any other exception
  (validation, `ReplayMiss`) is *permanent*. Once retries are exhausted the Runtime records the
  failure through the Core (never a silent drop): a `ppma.trigger_failed` ledger event — rendered
  by the demo tap as kind `failure` with the trigger, reason and time — and a NOOP decision whose
  rationale reads ``could not decide on X because Y`` (readable through `explain`). A committed
  timer is re-armed on a transient failure (at most 3 times per timer version; then the failure
  counts as permanent, so a persistent outage cannot re-fire it on every demo clock move) and
  marked `failed` on a permanent one, so it is never stuck `pending`; only the version that fired
  is marked, never a newer reschedule of the same key; restart recovery skips `failed` timers. An app resending the same event id is
  still a duplicate (doorbell dedupe), so the recorded failure is how a lost event stays visible.
- **Delivery** — `/stream?app=X` carries only commands targeted at X plus untargeted PPMA→App events
  (`ppma.*`); tracks command expiry.
- **Activation & timers** — built: one expiry timer per issued command; when it fires unanswered the
  Core records `no_outcome` (app silence, ADR-0011). The demo scheduler reads committed attention
  crossing and hub-action intents, discards stale versions and reconciles pending timers when
  attached to durable state. Command expiry and delivery recovery remain in-memory.

Runtime executes routing and lifecycle. It never decides domain truth or commits state.

**Demo profile under `--core legacy` (built, PPMA#54; v0 is the default since #307).**
`bootstrap.build("demo", core="legacy")` enters typed intake and action through the single
`Deliberation.run` path. Intake admits source-bound observations, applies the
pure memory kernel, consolidates eligible items and maintains surface pointers in one versioned
commit. A committed surface change triggers action; proposals pass the manifest gate and calibrated
command scoring before commit. Each surface change is committed as a pending review attributed
to the event (or hub action timer) that caused it; an action pass reviews the changes its trigger
names, presents that cause as its trigger and removes them in its own commit, so a later intake
cannot re-attribute it and the version cursor never skips an unreviewed cause. Commands and dispatches link only to accepted hubs. Outcome and expiry bookkeeping releases
pending links. Memory support estimates never become command confidence.

Domain reasoning is a declared hand-written south-port fixture adapter (`hyper_agent.adapters.models.demo`),
replaceable with a complete readable replay pack (`docs/fixtures.md`) or a provider. Guide Markdown
is supplied to the pipeline as configuration/context; its load source is preserved in the decision
basis and it is never admitted as a memory item or an `about_me` statement. A qualifying received mail
is currently admitted in the demo as a non-`about_me` `episode` item with `always_surface`, so it can
drive the mail/action flow without rendering raw text in the user view. Whether this event-to-memory
representation is architecturally sound is tracked in #122. App quantities remain app facts; user
assertions are pinned. Bounded harness results are proposals; scoped effects are reviewed against
accepted recipients, slots, tool scope and effect counts before issuance, and a correlated scope
rule pairs each command's recipient with that recipient's own authorized value (e.g. an invitee with
their match label) so one recipient cannot borrow another's. A re-check that the demo marks quiet
updates memory without reaching the feed, but an accepted command is never dropped by that path and
only a successfully reviewed run establishes the prior finding set. Built-in demo
`ui.notify` copies carry severity in its own field instead of the title: the S2 wake alert and the
Friday training watch are `warning`; routine reminders and info notices are `info`. Titles therefore
carry no `Warning:`/`Info:` prefix, and the `ui.notify` contract shape is unchanged.

SQLite stores retain immutable events and versioned state with atomic optimistic commits. A shared
`DemoClock` drives deadlines, scheduled action and dispatch budgets. `DemoTap` observes committed
records, including timer intents. `DemoActivity` (PPMA#116) observes the Runtime instead: each time
a lane hands a trigger to the Core it records an activity (phase, lane, trigger, hub, summary, and
the resulting decision when it returns), and it reads outstanding commands and dispatches from
state; `GET /_demo/status` reports idle / working / waiting from it. It is read-only, demo-only
and changes no ledger entry. Reset swaps disjoint generations and clears stream resume IDs.
Every launch starts a fresh take; tap, stream delivery and command-expiry tasks are ephemeral.
Restarted schedulers can reconcile persisted timer records, but the demo CLI does not resume a
previous take automatically. For the Wed 2026-10-21 demo the south-port inference runs on real model
calls, recorded and replayed (ADR-0022); learned calibration remains post-demo work.

### Epistemic Core — `src/ppma/core/` (memory kernel `src/ppma/core/memory/`; built for the demo; production inference planned)

Maintains *what PPMA believes, on what basis, and which changes are acceptable*. One reasoning entry,
`Deliberation.run(trigger, profile)` (ADR-0009), split into two phases (ADR-0019):

- **Intake** (planned) ─ `interpret` → `decompose` → `maintain surface`. Turns a trigger into
  observations, memory operations and surface operations, and commits them. Its only output is state;
  it never issues a command or a dispatch. `UPDATE_STATE` describes what intake did. Two product
  guarantees live in core code, not the inference adapter (PPMA#110): a `user.correction` always
  yields a pinned `origin: user` item — when it names a `statement_id`, the core supersedes that
  statement with the corrected claim instead of adding a second pin (PPMA#141) — and a
  `user.request` always yields a surfacing item. For a
  request the core admits its own new episode (keyed by the message id) unless the adapter already
  proposes an observation carrying that id, so an adapter that only reinforces an attached item
  still moves the surface (PPMA#141).
- **Action** (planned) ─ the decide stage moved into its own transaction, started by a
  `SurfaceChangedTrigger`. It reads the committed surface and its diff, and returns `NOOP`,
  `ISSUE_COMMAND` or `DISPATCH`; it commits the decision, the command/dispatch records and their hub
  links, plus a cursor. Action never changes memory items. To learn, it asks (`ui.ask`, whose answer
  is an event) or dispatches, and the result comes back through intake. A change caused by a
  `user.request` that leaves no surviving user-facing command (to the requesting app or a `ui.*`
  command) gets a core fallback `ui.notify` acknowledgement (PPMA#110); it is evaluated after the Gate
  and expiry filtering, passes them and calibration like any command, and is keyed so the same request
  is never answered twice (PPMA#141).
- **Gate** — what Deliberation may accept; validates dispatch outputs (scope, evidence, permissions,
  schema) before anything is accepted.
- **Calibration** — maps model confidence to calibrated confidence before any command leaves PPMA
  (ADR-0006).
- **Commit** — the only code path that writes authoritative state, with provenance attached.
- **Views** — read-only renderers of memory (`about_me`, `project:{id}`).

Built today: fake-rule Deliberation, gate, commit, views, calibration, expiry. Planned: interpret,
`decompose/{categories,operations}`, surface, action — the whole of ADR-0016–0019.

The **context compiler** (`Pipeline._context`) assembles a space's whole living state; each model
question gets a **bounded, relevant** subset of it from `pipeline.context_select` (trigger, touched hubs,
their items, state records, manifests, the guide), under a per-task character budget, with the
selection recorded in the decision basis (PPMA#112, `docs/specs/core-epistemic.md`). Fixed fields
are always kept; if they alone overflow, long strings are truncated with a visible marker rather
than returning an oversized question. A payload merged after selection (the command candidate) is
reserved up front, and the basis records the size actually sent (PPMA#143).

**Activation Decisions** (typed, returned by the Core in its action phase, delivered by the Runtime):

| Decision | Effect |
|---|---|
| `NOOP` | nothing to do; the surface did not move enough to act |
| `UPDATE_STATE` | intake committed a delta; apps get `ppma.memory_updated` if a view changed |
| `ISSUE_COMMAND` | Runtime delivers a command (app tool or `ui.*`) with calibrated confidence; a dispatch proposed with it is queued by the same decision |
| `DISPATCH` | Runtime queues a bounded dispatch; its result returns through intake for review |

**Memory kernel** — `src/ppma/core/memory/` (built for the demo). The Epistemic Core's pure rules: item
and hub types, the memory verbs, lifecycle, support and confidence, surface maintenance, and the
Protocols for categories, operations and policies (ADR-0016). No I/O and no data: memory items are
stored by Storage and written only through `commit`. Only the Epistemic Core uses it, so it is part
of that component, not a peer (decided 2026-10-13; moved inside `core/` by #186). Details in §4
and §5.

### Epistemic Core v0 — `src/ppma/core/{surface,plugins,skeleton,ingestor,commander,v0}/` (built; the default Core)

The Core rebuilt around one idea (spec `docs/specs/epistemic-core-v0.md`, PPMA#256/#281): **the
surface is everything a model ever sees, and every model call goes through one boundary**,
`ask` (`hyper_agent/ports/ask.py`). Built beside the pipeline above and the default since #307
(`--core v0`, `--agent fake` unless told otherwise); `--core legacy` selects the pipeline above for
one PR cycle and stays the 2026-10-21 fallback, until #278 removes it (plan
`docs/plans/2026-10-16-main-swap.md`).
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
  stage one `ask`; `user.*`, outcomes and mission reports skip the gate; jurisdiction's verbs are
  validated against the primitives and the invalid ones dropped with their reason; batch intake
  (an import session) chunks the history and runs extract and jurisdiction per chunk; the trimming
  pass runs when the rendered surface passes the threshold (64k estimated tokens).
- **Commander** (`core/commander/`) ─ wakes on an external surface change, an answer or outcome,
  a due plan step, an entry's `until`, or a finished batch; one `ask` with the surface, the open
  work, the tools (manifests, usage instructions, the standard `ui.*` commands) and the guide;
  per-command validation records an unknown tool as an unmet capability and issues the rest;
  `about` binds commands, dispatches and plans to entries; plans are committed timers (effect
  steps issue with no model call); the exit check decides keep, act or let go.
- **Facade** (`core/v0/`) ─ `EpistemicCoreV0` behind the `Core` Protocol the Runtime holds: one
  commit per handle with an optimistic version, wakes as `surface/wake/*` records consumed by the
  Commander's commit (coalescing and restart recovery follow from state), fired timers completed
  in their own commit, durable command expiries, import sessions resumable across a lane retry,
  `about_me` as the external surface, every failure contained and recorded (`ppma.trigger_failed`
  plus an explainable NOOP); every NOOP is a committed decision, so `explain` answers for each id
  the Runtime sees. `Core.start()` runs before the Runtime routes anything, on every generation:
  it restores the open-import flag from state and seeds the configured plug-ins. v0 does not run
  through `Deliberation.run`: it is a second Core selected by `--core`, with one `handle` entry
  point of its own (plan §12, deviation 13). `core/asking.py` is the Core's side of `ask`: the
  preamble, typed JSON asks and the cost per decision.
- **Agents** (`hyper_agent/adapters/agents/`) ─ `fake` (scriptable per task; every test),
  headless Claude Code (`claude -p`, the development agent), OpenAI-compatible, record/replay, a
  routing table by task and media class; missions run as one `mission.run` ask (`AskHarness`).

### Missions — `src/ppma/missions/` (scope: ADR pending, #169; tracker #172)

Delegated work that can live for days. A mission has a goal and a lifetime, its own sandbox, a budget
and a supervisor; what it proposes goes back to the Epistemic Core for review. A one-shot dispatch is
a short mission; a heart-rhythm watch is a long one. "Dispatch" stays the wire term (ADR-0014).

- **Built:** `sandbox` (one private directory per dispatch), `worker` (runs the harness under
  wall-clock, deadline, cost and token limits; a crash becomes a failed result), `staging` (drops
  artifacts that are missing or outside the workspace). The Runtime's `dispatches` module runs the
  lifecycle: running → reviewing → result submitted to the `dispatches` lane.
- **Envelope** — goal, completion criteria, allowed context, tool scope, budget, deadline, stop
  conditions. The Core decides it; the Runtime assembles it. Missions get context as data in the
  envelope and never read memory.
- **Planned:** long-lived missions owned by a hub, with a lifetime the Core extends or ends on
  evidence and routing rules applied after the doorbell (#170); mission state that survives a
  restart (#171); runs isolated outside PPMA's process (#164).
- **Not here:** deciding to start, extend or end a mission, and reviewing its proposals (Epistemic
  Core); lanes and timers (Runtime); talking to agents and models (HyperAgent).

Missions write their sandbox and staging only. Never authoritative state; never memory (invariant 4).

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

The adapters (in-memory for tests, SQLite) provide only mechanical guarantees: per-space sequence
numbers, idempotent append (a seen id is a duplicate, not an error), atomic commits with an optimistic
version check, a follow cursor for `/stream`, and the demo's generation swap. Retention policy is the
Core's open decision (#114); storage only executes it.

### HyperAgent — `src/ppma/hyper_agent/` (ADR pending, #153; tracker #162)

PPMA's one formatted interface to every AI entity: model vendors (south) and third-party agents
(east). PPMA does not depend on any inference engine (ADR-0008); components call **capability ports**:

| Port | Shape | Typical adapters |
|---|---|---|
| `decide` | state text + typed choice schema → value, probabilities, `calibrated` | JEV (System-1); LLM structured output (`calibrated=False`); rules |
| `extract` | content + schema → typed object, confidence, provenance | LLM structured output |
| `perceive` | image/PDF → structured content | vision-language models |
| `generate` | messages → text (streamable) | Claude, OpenAI, … |
| `embed` | texts → vectors | any embedding model |
| `Harness.run` | DispatchEnvelope → DispatchResult | Claude Code, Codex, opencode, fake |

`decide` also scores candidate commands during the action phase: state = the supporting items (claims,
support, provenance) and the surface diff; question = "issue `<tool>(<args>)` now?"; options yes/no.
A JEV-class adapter returns a calibrated probability (`calibrated=True`); LLM or rule adapters return
`calibrated=False`, and the calibration layer maps it (ADR-0016).

Routing (which adapter serves which port for which task) is configuration in `bootstrap`. Every port
has a deterministic `fake` adapter; under the default v0 Core the one `fake` agent behind `ask` plays
that part, used by all tests and by `ppma serve --profile fake`, the mock backend app repos develop
against. For the 10-21 demo one OpenAI-compatible adapter answers every
port, recorded and replayed (ADR-0022). The ports are internal and unversioned until they need to be
published.

**In HyperAgent** (planned, #162): routing and fallback chains (#156), vendor translation, strict
answer validation and honest provenance (#155), timeouts, retries, rate limits and budgets (#157),
record/replay per service class (#158), engine trust levels (#159), shadow runs (#160), and a
conformance kit every adapter must pass (#161). **Never in HyperAgent:** the System-1 → System-2
escalation decision, calibration (invariant 10), context selection, deciding what is true, committing.
The core says *what* it asks (task, schema, structured context); HyperAgent decides *how* to phrase it
for each engine.

**System 1 and System 2** (#154). S1 calls are fast, typed choices (triage, command scoring, through
`decide`); S2 calls are slow, open work (`extract`, `generate`, missions). Every request carries a
deadline; HyperAgent keeps separate pools per class so S2 load never delays S1, and a missed S1
deadline falls back to a rule. The core decides when to escalate; HyperAgent returns the signals
(abstain, margin, `calibrated`).

### Common — `src/ppma/common/` (empty; filled by #152)

Types that cross a component boundary, the Protocols every component publishes, and domain-free
utilities (ids, time). Nothing in it does work, and it imports nothing from any component. Under
#152 no component imports another: they depend on `common`, and only `bootstrap` wires
implementations together. Inside a component, modules form a star (one orchestrator; leaf modules
import only `common` and the component's own `_common`). Until then, CI enforces the layer order in
§11.

### Code map

| Component | Built modules | Planned |
|---|---|---|
| API | `api.app`, `api.sse`, `api.auth`, `api.demo` (`/_demo` only) | `recall` read route and MCP (ADR-0020, #94) |
| Runtime | `runtime.service`, `lanes`, `delivery`, `dispatches`; `runtime.ingress.{doorbell, router, sequencer}`; `runtime.timers.{activation, scheduler}`; `runtime.demo.{controller, clock, tap, activity, ids}` | command delivery/expiry recovery (#92) |
| Epistemic Core | `core.core`, `triggers`, `decisions`, `records`, `observations`, `deliberation`, `gate`, `calibration`, `expiry`, `commit`, `views`; `core.pipeline` (`intake`, `surface`, `dispatch`, `pending`, `plans`, `sources`, `timers`, `context_select`, `dispatch_scope`); memory kernel `core.memory.*` (item/replica/category types, reducer, verbs, support, policies, hub/surface) | production model-backed intake/action; flow-policy check (#137) |
| Epistemic Core v0 | `core.v0` (facade: `commits`, `events`, `wake`, `timers`, `imports`); `core.asking`; `core.surface.*` (entry, primitives, verbs, categories, render, chunking, size); `core.plugins.*`; `core.skeleton.*` (nodes, links, explain); `core.ingestor.*`; `core.commander.*` (plans, tools, wakes, work); `core.views_v0` | retire the legacy pipeline after the demo (#278); media routing live; Codex/opencode agents |
| Missions | `missions.sandbox`, `worker`, `staging` | scope (#169); long-lived missions (#170); durability (#171); isolation (#164) |
| Storage | `storage.ports.read`, `write`; `storage.adapters.memory`, `sqlite` | other backends; a derived index builder |
| HyperAgent | `hyper_agent.ports.{types, models, harness, errors, ask}`; `hyper_agent.adapters.agents.{fake, claude_code, openai_compat, replay, routing}`, `adapters.harnesses.ask`; `hyper_agent.adapters.models.{fake, replay, demo, llm, gate}`, `adapters.harnesses.{fake, replay, demo, llm}`, `adapters.replay.{cassette, fixtures, fixture_times}` | #154–#161, #165; JEV (#91), Qwen-VL (#90) |
| Common | `common` (empty) | boundary types and Protocols (#152) |
| Composition | `bootstrap.build(profile)`, `bootstrap.demo_config`, `cli` | category/operation/policy registration lists |

### Path translation (#186, ADR-0023)

One directory per component since 2026-10-13. Dated plans, specs and ADRs keep the old paths;
read them through this table.

| Before | Now |
|---|---|
| `bootstrap.py`, `demo_config.py` | `bootstrap/__init__.py`, `bootstrap/demo_config.py` |
| `runtime/{doorbell,router,sequencer}.py` | `runtime/ingress/` |
| `runtime/{activation,scheduler}.py` | `runtime/timers/` |
| `runtime/demo.py`, `demo_clock.py`, `demo_tap.py`, `demo_activity.py`, `demo_ids.py` | `runtime/demo/controller.py`, `clock.py`, `tap.py`, `activity.py`, `ids.py` |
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

## 4. Memory

Three levels, raw to meaning:

1. **Ledger** — every message in or out, append-only. The history. Never forgotten.
2. **Memory items** — what PPMA believes. Each item is a **face**: one identity, one current claim, with
   its evidence attached as **replicas**. A replica is one observation from one ledger event, with
   provenance to that event.
3. **Surface** — attention over items (§5).

**Item shape** (kernel, fixed): `item_id`; `category`; `identity_key` (the category's merge criterion);
`claim` (typed payload per the category schema, plus rendered text); `replicas[]`; `confidence`
(computed from evidence, not a raw model number); `tier`; `lifecycle` (`active` | `superseded` |
`resolved` | `deactivated`); `supersedes` / `superseded_by`; `links[]`; `pinned`; `origin`
(`user` | `app` | `app_fact` | `inferred` | `guide`). An `app` origin marks the app's own
authoritative record (a goal its owner app reported); it carries the source's authority rather than
an observation count. It is derived from that verified authority at admission, never read from
extractor output: a proposed `app` origin is admitted as `app_fact` and re-authenticated against the
reporting app. Importance is not on the item; attention belongs to the
surface.

**Two tiers**, defined by how they change:

- **STM** (working memory) — enters from a single observation; a newer verified value `replace`s the
  claim; decays to `deactivate` if not reinforced within its category's TTL.
- **LTM** (consolidated) — enters only by `promote` or a user statement; support adds replicas; a new
  value `supersede`s; forgotten only by `supersede` or `deactivate`, never by time.
- **Pinned** — explicit user assertions or corrections admitted as LTM. Learning never changes their
  claim, confidence, tier or lifecycle; only an explicit user revision can supersede or resolve them.
  The playbook's `procedure` items are the exception: always learnable, never pinned.

**Verbs** (fixed; every memory change is one of them and goes through `core.commit`): `observe`,
`replace`, `reinforce`, `contradict`, `promote`, `supersede`, `link`, `resolve`, `deactivate`. There is
no delete; forgetting is `deactivate`.

**Contradictions** follow one rule in both tiers, with no threshold (ADR-0016). A single-valued claim
(a `fact`, `commitment`, `relation`, `decision` or user-stated `preference`) has one current value A;
when a conflicting value B arrives:

- **Verified** B replaces A at once (`replace` in STM, `supersede` in LTM). Verified means B comes from
  the claim's authoritative source (the app updating its own record) or is an explicit user assertion.
- **Unverified** B overwrites nothing. A and B both stay active, linked by `contradict`, and the pair
  always surfaces as contested. A capable model settles it; otherwise, or if A is pinned, the user
  settles it through a `ui.ask`.
- **Statistical** claims (`pattern`, inferred `preference`) are exempt: one contrary observation is a
  data point, not a contradiction.

**Ten categories** (`fact`, `preference`, `pattern`, `relation`, `commitment`, `episode`, `decision`,
`procedure`, `concept`, `goal`). The `goal` category (ADR-0017) holds what is aimed at, reported by its app:

| Category | Identity key | Example |
|---|---|---|
| `fact` | subject, predicate, scope | current weight 78.4 kg |
| `preference` | person, dimension, context | prefers morning runs |
| `pattern` | subject, behaviour, context | runs Mon–Sat ~07:00 |
| `relation` | subject, relation, object | Alex plays tennis with the user |
| `commitment` | owner, obligation id | tennis with Alex Sat 14:00 |
| `episode` | episode signature | an over-budget lunch |
| `decision` | decision id | Saturday tennis selected from options |
| `procedure` | trigger, action, scope | on `diet.meal_logged` consider `diet.energy_balance` |
| `concept` | concept id | aerobic endurance |
| `goal` | owner, goal id from its source | 70 kg by Dec 31 (health app) |

**Goals are shaped by apps and held in PPMA** (ADR-0016, ADR-0017). The app that owns a domain holds the goal and
reports it as its own fact — it is the authoritative source. Initial admission records `observe`
into STM, then immediate `promote` to unpinned LTM under the goal category's authority-based policy;
both verbs and the source identity are recorded. A change from that app replaces or supersedes at
once. A goal stated to PPMA directly by the user is pinned LTM; an inferred goal is STM and never
pinned. A goal is an aim, not an obligation (`commitment`), a desire (`preference`) or observed
behaviour (`pattern`); a goal and a pattern can diverge, which is a surface signal, never a
contradiction.

Retrieval **indexes replicas and returns items** (ADR-0016). The index stays derived and rebuildable.
`explain`'s basis runs hub → items → replicas → ledger events. An action proposal may name the
items it relied on; the Core records them as `memory` basis refs (the items' `statement_id`s) right
after the `state` refs, so a command's provenance reaches item grain, not just the hub. Only ids
that are live statements in the space are recorded; an unknown id is dropped and the command still
issues. The refs are built only after the Core's final filtering (Gate, deadline), from the commands
it actually issues, so a withheld command is never cited (PPMA#115).

## 5. Surface and attention

The surface is a small set of **hubs**: live situations or threads ("this week is drifting from the
weight goal", "watching an unusual heart rhythm", "Saturday tennis being arranged"). Memory items
attach to hubs many-to-many; a hub exposes a summary and a status, and the attached items stay
underneath.

- **Pointers, never claims.** Facts live only in memory items. A hub's summary is re-rendered from its
  attached items. One source of truth.
- **The surface maintainer** (stage 3 of intake) compares staged memory operations with the current
  surface and emits surface operations (`attach`, `detach`, `bump`, `spawn`, `merge`, `split`,
  `resolve`) plus status and open-command updates. A `contradict` pair attaches as `contested`; item
  `resolve`/`deactivate` detaches without bumping.
- **Spawn** — an active item matching no hub can spawn one if the spawn policy passes (category salience
  and confidence; links to active goals raise priority but are not required, so a routine unrelated to
  any goal can still surface). A `user.request` always surfaces: it opens or joins a hub without
  consulting spawn policy (ADR-0019).
- **Lazy decay + threshold timers.** Importance at time t is computed from (`i0`, `t0`, policy); there
  are no per-item ticks. The maintainer schedules only threshold crossings (band change, resolve floor,
  a hold-until like wake time) as `TimerTrigger`s. A resolve-floor crossing retires attention, not the
  attached items; low attention is not evidence that a claim is false.
- **Silence feeds attention** (ADR-0011): an ignored or dismissed ask bumps or lowers its hub per
  policy; `no_outcome` (app silence) closes command tracking without touching importance. An outcome
  closes only its own command.
- **Decide reads the surface, not raw events.** Action reads the surface diff and returns the decision;
  no surface change means `NOOP` or `UPDATE_STATE`. This holds for every trigger (ADR-0019).

The surface is committed state (through `core.commit`, with provenance), so it survives restarts
and `explain` can cite it. Policies plug in; the shape does not: decay, bump sizes, band thresholds and
the spawn rule are per-category policies configured in `bootstrap`. Importance is clamped to [0, 1].

## 6. Action

- **Intake/action split** (ADR-0019). Intake commits state only. After an intake commit that changed the
  surface, the Runtime queues a `SurfaceChangedTrigger` for that space on the lane of the originating
  trigger. Action reads the committed surface diff, returns `NOOP` / `ISSUE_COMMAND` / `DISPATCH`, and
  commits its decision, records and hub links.
- **Cursor.** Action commits the last surface version it acted on. If the surface moved after it read it,
  the commit is refused and action reruns on the newer version. One action run may cover several surface
  versions. An intake commit is never left without an action pass.
- **Action timers.** A hub may hold a committed action timer — a one-shot or recurring duty of PPMA
  (e.g. the demo's 12-hourly analysis). It enters the action phase directly.
- **A user request is always answered** (PPMA#110). A change caused by a `user.request` always has a
  fallback `ui.notify` acknowledgement scored by `decide` for the requesting app (its items' hub when
  one exists), with a rationale naming it the core fallback. The acknowledgement is added only after
  the Gate and expiry filtering: it is dropped when a surviving command targets the requesting app or
  is any `ui.*` command, and is itself gated, expired and calibrated like any other command. It is keyed
  `request:<event id>` so it is issued at most once (PPMA#141).
- **Command confidence** (ADR-0016). Action proposes candidate commands (rules or an LLM fill the args); each
  is scored by the `decide` port (§3). Only already-calibrated adapter values pass through unchanged.
  Without outcome labels, uncalibrated sources use a configured conservative default/per-tool mapping
  (the current `FixedCalibrator`), never their raw scores; that fallback does not establish empirical
  calibration. The demo emits only calibrated JEV values or their replay/fixtures (demo plan §3).
  Learned calibration per (app, tool) from `command.outcome` labels follows when sufficient labels
  exist. The app's execution-policy threshold decides auto vs ask. Item support is an input to
  `decide`, never itself the command confidence.
- **Target choice** (ADR-0018). Every command targets exactly one app. Choosing it is an ordinary action
  decision, learned like any playbook knowledge (`procedure` items seeded by the suite guide, adjusted
  by outcomes). There is no contract field and no designated UI host. The mega-entrance `shell` is not
  connected to PPMA; it only arranges apps' own cards. A notification centre, if a suite wants one, is a
  standalone app with a manifest for PPMA to target.
- **PPMA's own proposals** (tentative blocks) are action-phase command state, never memory items (ADR-0019).

## 7. Boundaries

- **North contract.** The only thing app repos share with this repo (`docs/contract.md`): events in,
  commands out, over one ingestion path. Apps report facts; PPMA decides. Registering a manifest grants
  event receipt, resource reads and the right to *propose* tools; executing effectful tools stays guarded
  by the app's execution policy (ADR-0011). Additive changes only; breaking changes need a version bump.
- **Missions.** Delegated work launched on `DISPATCH`, sandboxed, possibly long-lived (§3, #172). Its
  results are proposals until the Core accepts them. Missions propose, never commit.
- **Bridge** (planned, #137). `ppma-bridge` is a package in this repo that imports only
  `ppma_contracts`. To PPMA each connector is an ordinary app; the bridge takes over the app-side duties
  (execution policy, outcomes, expiry) for apps that cannot, and hosts the shared inbox.
- **Flow policy** (planned, #137, #159). Sensing is open: every app feeds one memory. Egress is
  cleared: each event type carries a sensitivity label, the user pins which labels may flow to which
  app or engine, and the Gate checks every command, rationale, resource answer and mission envelope
  against them through provenance. HyperAgent applies the same clearances to model vendors and
  third-party agents.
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
  bullet; after the demo the contract adds `recall` (additive) and deprecates `/converse`.
- **Extending memory.** Adding a category or operation is a maintainer action with a scope rule: it names
  no app, suite or domain; it has a concrete example in at least two suites; a category defines its
  identity key, admission rule, merge rule and lifecycle; memory mutations use only the verbs. There is no
  plugin API, and suites never ship categories or operations (ADR-0013); a suite with domain-specific
  memory puts it in its app's events or its guide.

## 8. Domain knowledge

Apps are the domain specialists; PPMA has no domain modules (ADR-0013). Domain computation lives in apps
and is exposed as event facts or `effect: none` query tools. The cross-app **playbook** — beliefs about
how plugged-in apps relate and when to poke which tool — is memory (`procedure` items): always learnable,
never pinned, carrying provenance and morphing with outcomes. It is seeded by an optional suite **guide**
(data, not code) or by scanning manifests; a suite can seed it but never ships code into PPMA. When
PPMA wants raw evidence an app never emitted, it records the miss instead of failing silently.

## 9. Data flow examples

**A meal photo starts a chain** (health demo S1 beats 5–6).

1. The diet app estimates a lunch and `POST /messages` `diet.meal_logged{over_target, kcal_est, photo}`.
2. Doorbell validates and routes it to a lane; the System-1 router says "attend".
3. Intake: interpret → an observation; decompose → an `episode` item (the meal, over target); maintain
   surface → the weight-goal hub, which already holds this week's two over-target meals, attaches it
   and bumps (new evidence). "3rd this week" is a count over those episodes, not a stored claim.
4. Intake commits; the Runtime queues a `SurfaceChangedTrigger`.
5. Action: reads the surface diff, proposes candidate query commands (`diet.energy_balance`,
   `workout.estimate_duration`, `health.project_weight`), scores each with `decide`, and issues them.
6. The query outcomes return as events with results; intake updates memory; action then issues
   `calendar.add_block` ×3 and `ui.notify` "This week is drifting … I pencilled in 3 evening runs".

**An abnormal heart rhythm, with no user input** (S2 beats 1–3, 6).

1. Thu 02:14 the health app posts `health.anomaly_detected`.
2. Intake admits an `episode`; maintain surface spawns a hub ("watching an unusual heart rhythm"),
   importance 1.0, with a hold-until-wake-time timer.
3. At 07:00 the hold-until crossing fires; action issues `ui.notify` + `ui.ask` and tags the upcoming
   training blocks (`calendar.update_block`), without cancelling them.
4. The user ignores it; at expiry the app reports `command.outcome{expired, asked}`; intake treats it as
   bookkeeping and the ignore bumps the hub's importance (silence is a signal).
5. Action acts on the increased importance: `health.set_monitoring{level: high, until: Tue 10:00}`
   (five days, before the Wednesday evidence check) and a recurring analysis
   `DISPATCH` (a hub action timer) every 12 hours.
6. Wed the health app's `health.monitoring_completed{episodes: 0}` for that five-day period
   is reviewed; intake resolves the anomaly item
   (evidence, not decay), attention retires, and action issues `health.set_monitoring{normal}` and a
   "all clear" `ui.notify`.

## 10. Route A / Route B

Apps are built against the north contract from day one, so the engine can be swapped underneath. Route A:
fast demos using existing harnesses + LLM APIs, possibly on Orbit (integration postponed until after the
demo). Route B: PPMA on engines we own: System-1 (JEV-class) models + LLMs + memory-native models. The
conformance suite is the referee: any backend that passes it can serve the apps. The first Route A target
is the health suite demo (`docs/plans/2026-10-09-route-a-health-demo.md`).

## 11. Invariants (enforced where possible)

Failed dispatch review preserves the Gate verdict alongside bounded harness report/evidence and
worker log in an internal `diagnostics` field (#253). Both the default and pipeline review paths
commit it, and so does the v0 Core's mission-report handler (the mission outcome stands in for the
Gate verdict); the demo tap projects it with a combined summary. Demo status lists the latest 20
`failed_dispatches`, without treating terminal failures as waiting work. No diagnostic text is
accepted as an effect, and the published dispatch event schema remains unchanged.

| # | Invariant | Enforced by |
|---|---|---|
| 1 | Apps report facts; PPMA decides. Apps never send commands to PPMA. | contract (`/messages` rejects commands) |
| 2 | One ingestion path: all app→PPMA traffic is events on `/messages`. | contract, conformance |
| 3 | Only `core.commit` writes authoritative state (imports the storage write ports). | import-linter |
| 4 | Missions (`missions`) never touch Storage or the Epistemic Core (memory included); they propose via staging. Restated by the Missions ADR (#169). | import-linter |
| 5 | Vendor SDKs only under `hyper_agent.adapters` and `storage.adapters`. | import-linter |
| 6 | No component imports an `adapters` package, and ports never import their adapters; only `bootstrap` wires them. | import-linter |
| 7 | `ppma_contracts` depends on nothing in `ppma`. | import-linter |
| 7a | Current layer order: api > runtime > (core \| missions) > (hyper_agent \| storage) > common; siblings never import each other; `core.memory` imports no other `core` module and no other component; `common` imports nothing. Planned (#152): no cross-component imports at all; shared types and Protocols in `common`; star-shaped modules inside a component. | import-linter (current layers); #152 replaces them |
| 8 | Contract changes are versioned; breaking ⇒ version bump. | CI contract check |
| 9 | Provenance is always recorded internally. | review, tests |
| 10 | Emitted confidence is calibrated. | review, tests |
| 11 | User-pinned settings are never overridden by learning. | contract, conformance |
| 12 | No real model calls in tests or CI. | `live` marker, no secrets in PR CI |

## 12. Open questions

The open questions live in `AGENTS.md` §15. One addition from this document: **which agents may read a
space's memory** (ADR-0020) — it belongs to the existing auth question.

Decided on 2026-10-13, ADRs still to write: the bridge and connectors (#137), flow policy (#137),
HyperAgent's scope (#153), Missions (#169), component boundaries and `common` (#152).
