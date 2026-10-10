# PPMA Architecture

**PPMA — Persistent Proactive Management Agent** (formerly "Persistent Proactive Memory Architecture";
renamed 2026-10-08 — memory is the means, management is the work).
Maintained English architecture. It adapts `docs/vision/ppma-architecture-zh.md` (2025-09-25) with
the day-0 decisions in `docs/adr/`. Where they disagree, this file and the ADRs win.

## 1. The idea in one paragraph

Today's agents are goal-oriented: someone states a target, the agent aims, misses, corrects,
and stops. Memory is an archive found again by keyword. PPMA inverts this: **the first-class
citizen is the project's living state** (memory, materials, status). Anything that happens is an
event; each event propagates through that state; PPMA acts proactively when something
changes. Goal-seeking agents remain, but as **bounded tools PPMA launches**, sandboxed, whose
outputs are only proposals until PPMA's Epistemic Core accepts them.
(Vision: `docs/vision/wavefront.md` p1–p5, p11.)

## 2. Component map

```
              app suites (ppma-health-suite, education, research) — one repo per suite (ADR-0012)
                    │  north contract v0 (docs/contract.md)
┌───────────────────▼─────────────────────────────────────────────────────────┐
│ 00 API            src/ppma/api/          HTTP + SSE binding of the contract │
├─────────────────────────────────────────────────────────────────────────────┤
│ 01 Runtime        src/ppma/runtime/      doorbell · System-1 router ·       │
│                                          activation policy · lanes/queues · │
│                                          delivery                           │
├─────────────────────────────────────────────────────────────────────────────┤
│ 02 Epistemic Core src/ppma/epistemic/    interpret · context compiler ·     │
│                                          Deliberation · gate · commit ·     │
│                                          composer   ← SOLE COMMIT AUTHORITY │
├─────────────────────────────────────────────────────────────────────────────┤
│ 03 Agent Module   src/ppma/agents/       dispatch envelope · sandbox        │
│                                          (proposes only, never commits)     │
├─────────────────────────────────────────────────────────────────────────────┤
│ 04 Persistence    src/ppma/persistence/  PORTS: EventLedger · StateStore ·  │
│                                          FileStore · Index                  │
├─────────────────────────────────────────────────────────────────────────────┤
│ South ports       src/ppma/gateway/      ModelGateway capabilities ·        │
│                                          Harness                            │
│ Adapters          src/ppma/adapters/     models/ harnesses/ storage/ —      │
│                                          the ONLY place vendor SDKs live    │
│ Composition root  src/ppma/bootstrap.py  config → which adapters are wired  │
└─────────────────────────────────────────────────────────────────────────────┘
contracts/   ppma-contracts — Pydantic source of truth for the north contract (published)
conformance/ ppma-conformance — black-box contract tests, runnable against any backend URL
```

### 00 API — `src/ppma/api/`
FastAPI app exposing the north contract (`docs/contract.md` §8). Thin: validates with
`ppma_contracts` models, hands events to the Runtime doorbell, serves snapshot reads, streams
SSE. No domain logic.

### 01 Runtime — `src/ppma/runtime/`
The persistent, doorbell-triggered daemon.
- **Doorbell & ingress** — validates app event batches before asking the Core to record them
  (ledger sequence assignment and dedupe on `id`), then routes new events to lanes. Ingress rules
  (`check_inbound`: e.g. apps may not send commands or reserved PPMA types) are enforced before
  anything is recorded (ADR-0011). Internal timers and dispatch results enter the Runtime's lanes
  as typed triggers; they do not pass through the app-message doorbell.
- **System-1 router** — fast, cheap classification and gating (`decide` port; JEV-class
  models fit here). Most events are short-circuited to NOOP or a trivial update without an LLM
  ("most drops land outside the pond"). Outcomes are fast-pathed by `causation_id`. `user.*`
  events are never triaged away: a user is waiting, so they go to the `interactive` lane.
- **Activation policy & scheduler** — ignore, delay, merge, or escalate; owns timers. Built: one
  expiry timer per issued command; when it fires without an outcome the Core records `no_outcome`
  (app silence, ADR-0011). Planned: general scheduled `TimerTrigger`s (Route A demo plan §8.2).
  v0 timers are in memory and lost on restart.
- **Lanes** — separate queues with their own concurrency and budget profile:
  `interactive` (converse and `user.*` events; latency-bound), `background` (app events past the
  gate), `dispatches` (reviewing dispatch results). Queueing policy lives here, never in
  Deliberation (ADR-0009).
- **Converse is an entrance, not a component.** `POST /converse` becomes a `UserMessageTrigger`
  on the `interactive` lane and runs the same Deliberation as any event (ADR-0009); every turn is
  logged to the ledger, so memory learns from chat.
- **Delivery** — `/stream?app=X` carries only commands targeted at X plus untargeted PPMA→App
  events (`ppma.*`); tracks command expiry.
- Runtime **executes** routing and lifecycle. It never decides domain truth or commits state.

### 02 Epistemic Core — `src/ppma/epistemic/`
Maintains *what the system currently believes, on what basis, and which changes are acceptable*.
- **Input interpretation** — deterministic parsing first; `extract`/`perceive` ports when
  content is unstructured (handwriting photos → `perceive`). Outputs typed candidates with
  provenance and confidence. Never writes directly.
- **Context compiler** — assembles provenance-carrying context for a trigger from state,
  ledger, and resources (fetched via `resources.read` commands when needed).
- **Deliberation** — the single reasoning core. `run(trigger, profile)`: a user question and a
  self-posed question are the same call with a different trigger (ADR-0009).
- **Decision & output gate** — chooses the Activation Decision (below); validates dispatch outputs
  (scope, evidence, permissions, schema) before anything is accepted.
- **Commit & projection** — the **only** code path that writes authoritative state. Atomic
  commit of accepted deltas + provenance; updates memory views; emits `ppma.memory_updated`.
- **Composer** — renders answers, briefs, rationales from accepted state.
- **Calibration** — maps raw model confidence to calibrated confidence using `command.outcome`
  labels, before any command leaves PPMA (ADR-0006).

**Activation Decisions** (typed, returned by the Core, executed by the Runtime):

| Decision | Effect |
|---|---|
| `NOOP` | recorded / merged / deferred; no model or agent work |
| `UPDATE_STATE` | Core commits a delta; apps get `ppma.memory_updated` if a view changed |
| `ISSUE_COMMAND` | Runtime delivers a command (app tool or `ui.*`) with calibrated confidence |
| `DISPATCH` | Runtime queues a bounded dispatch; its result returns to the Core for review |

(The original doc's `NOTIFY/ASK` is now `ISSUE_COMMAND` with a `ui.notify` / `ui.ask` tool.)

**Baseline vs slow line.** Baseline: append-only event ledger + current-state projection +
explicit topology and provenance + simple dedupe/retention. Slow line (pluggable experiments,
never a stable-kernel prerequisite): fine-grained memory classification, consolidation,
forgetting, large-scale semantic rewriting (MnemonicOS/MemoryOS-style).

### 03 Agent Module — `src/ppma/agents/`
Bounded, goal-oriented execution launched only on `DISPATCH`.
- **Dispatch envelope** — goal, completion criteria, allowed context, tool scope, budget, deadline,
  stop conditions. Assembled by the Runtime from the Core's decision.
- **Sandbox** — temporary isolated workspace; whitelisted inputs; short-lived credentials;
  network/tool limits; audit log.
- **Worker** — runs through the `Harness` port (Claude Code, Codex, opencode, … as adapters).
- **Result staging** — report, evidence, artifacts, logs, proposed state delta. **Pending**
  until the Core reviews it.
- Hard boundary: agents can write their sandbox and staging only. Never authoritative state.

### 04 Persistence — `src/ppma/persistence/`
Ports only; implementations in `adapters/storage/`.
- **EventLedger** — append-only, sequenced, per space. Every message in or out is recorded here
  (an issued command is a "command issued" event; its outcome is another event).
- **StateStore** — authoritative current state, versions, topology, dispatch/command metadata.
- **FileStore** — PPMA-owned artifacts, including accepted dispatch artifacts. App-owned raw
  content stays in the app and is preserved by resource reference, not copied into PPMA (ADR-0013).
- **Index** — full-text/vector/caches. Derived and rebuildable; never a source of truth.

Read ports live in `persistence.read`, write ports in `persistence.write`; the latter is importable
only by `epistemic.commit` (enforced in CI).

### Code map (as built, 2026-10-09)

| Component | Modules |
|---|---|
| 00 API | `api.app` (mounts `ppma_contracts.http.ROUTES` by `operation_id`), `api.sse`, `api.auth` |
| 01 Runtime | `runtime.doorbell`, `runtime.router` (System-1 triage), `runtime.lanes`, `runtime.delivery`, `runtime.activation` (command-expiry timers), `runtime.dispatches`, `runtime.service` (`Runtime`) |
| 02 Epistemic Core | `epistemic.core` (`EpistemicCore` facade), `triggers`, `decisions`, `records` (state layout), `deliberation`, `gate`, `calibration`, `expiry` (command deadlines), `commit` (sole writer), `views` (read renderers) |
| 03 Agent Module | `agents.sandbox`, `agents.worker`, `agents.staging` |
| 04 Persistence | `persistence.read`, `persistence.write` (Protocols) |
| South ports | `gateway.types`, `gateway.models`, `gateway.harness` |
| Adapters | `adapters.models.fake`, `adapters.harnesses.fake`, `adapters.storage.memory` |
| Composition | `bootstrap.build(profile)`, `cli` (`ppma serve`) |

## 3. South ports — `src/ppma/gateway/`

PPMA does not depend on any inference engine (ADR-0008). Components call **capability ports**:

| Port | Shape | Typical adapters |
|---|---|---|
| `decide` | state text + typed choice schema → value, probabilities, `calibrated` | JEV (System-1); LLM structured output (`calibrated=False`); rules |
| `extract` | content + schema → typed object, confidence, provenance | LLM structured output |
| `perceive` | image/PDF → structured content | vision-language models |
| `generate` | messages → text (streamable) | Claude, OpenAI, … |
| `embed` | texts → vectors | any embedding model |
| `Harness.run` | DispatchEnvelope → DispatchResult | Claude Code, Codex, opencode, fake |

Routing (which adapter serves which port for which task) is configuration in `bootstrap`.
Every port has a deterministic `fake` adapter — used by all tests and by
`ppma serve --profile fake`, which is also the mock backend app repos develop against.
South ports are internal and unversioned until they need to be published. The ports live in
three modules: `types` (shared value types), `models` (decide/extract/perceive/generate/embed),
and `harness` (DispatchEnvelope → DispatchResult). The fake adapters live in
`src/ppma/adapters/models/fake.py` and `src/ppma/adapters/harnesses/fake.py`.

## 4. Domain knowledge

The original architecture bundled app vocabulary and domain logic into "Domain Packages".
Day-0 split (ADR-0004/0005):
- **North side → App Manifest** (in the contract): event types an app emits, tools it accepts,
  resources it exposes, execution-policy defaults. Registering a manifest is the permission
  grant: PPMA receives the app's events, may read its declared resources and may propose its
  declared tools; the app's execution policy still guards execution (ADR-0011 §2).
- **Domain logic → apps** (ADR-0013, replaces the planned PPMA-side domain modules). Apps
  compute domain quantities and expose them as event facts or `effect: none` query tools.
  PPMA has no domain modules. Cross-app knowledge is a learnable **playbook** in memory, seeded
  by an optional suite guide (data) or a manifest scan. When PPMA wants raw evidence an app never
  emitted, it records the miss instead of failing silently (ADR-0013 §6).

## 5. Data flow examples

**Handwritten notes → review plan** (Wavefront p6, Mon–Tue)
1. Notes app: `POST /messages` `notes.page_saved` with `resources: [notes://page/123]`.
2. Doorbell → System-1 router: worth looking at → background lane.
3. Core: `resources.read` command → app returns image URL → `perceive` → candidate concepts →
   commit (`UPDATE_STATE`).
4. Calendar app later sends `calendar.event_added` (midterm in 9 days) → Deliberation over
   state → `ISSUE_COMMAND calendar.add_block` ×3 with confidence 0.86, rationale
   "Midterm Thu; Gauss-law notes weakest".
5. Calendar app policy: `add_block` threshold 0.7 → auto-executes → `command.outcome
   {executed, auto}` → calibration label.

**Idea → overnight exploration** (p6, Thu)
`user.request` → Core decides `DISPATCH` → Agent Module runs a harness in a sandbox → staged
brief → Core reviews → `ISSUE_COMMAND ui.deliver_brief` to the ExplorePal app.

## 6. Route A / Route B

(Wavefront p12.) Apps are built against the north contract from day one, so the engine can be
swapped underneath. Route A: fast demos using existing harnesses + LLM APIs, possibly on Orbit
(internal workspace; integration shape is an open question). Route B: PPMA-owned core with
System-1 (JEV-class) models + LLMs + memory-native models. The conformance suite is the
referee: any backend that passes it can serve the apps. The first Route A target is the health
suite demo: `docs/plans/2026-10-09-route-a-health-demo.md`.

## 7. Invariants (enforced where possible)

| # | Invariant | Enforced by |
|---|---|---|
| 1 | Apps report facts; PPMA decides. Apps never send commands to PPMA. | contract (`/messages` rejects commands) |
| 2 | One ingestion path: all app→PPMA traffic is events on `/messages`. | contract, conformance |
| 3 | Only `epistemic.commit` writes authoritative state. | import-linter |
| 4 | Agents never touch persistence or the Epistemic Core; they propose via staging. | import-linter |
| 5 | Vendor SDKs only under `ppma.adapters`. | import-linter |
| 6 | Core components never import adapters; only `bootstrap` wires them. | import-linter |
| 7 | `ppma_contracts` depends on nothing in `ppma`. | import-linter |
| 7a | Layer order: api > runtime > (epistemic \| agents) > (gateway \| persistence). | import-linter |
| 8 | Contract changes are versioned; breaking ⇒ version bump. | CI contract check |
| 9 | Provenance is always recorded internally. | review, tests |
| 10 | Emitted confidence is calibrated. | review, tests |
| 11 | User-pinned settings are never overridden by learning. | contract, conformance |
| 12 | No real model calls in tests or CI. | `live` marker, no secrets in PR CI |
