# PPMA Architecture

**PPMA — Persistent Proactive Management Agent.** This file is the scaffold: components, memory,
surface, action, boundaries, invariants and the code map. It describes the target architecture of
ADR-0016–0020 (accepted 2026-10-11, #71); built vs planned is marked per
component. It descends from `docs/vision/ppma-architecture-zh.md` (2025-09-25). Where this file
and the ADRs disagree, the ADRs win.

## 1. The idea in one paragraph

PPMA is built memory-first. Memory maintenance is about 90% of the work; acting is the remaining
10%, and acting is only as good as the surface it reads. Anything that happens is an **event**; each
event propagates through memory and the surface, and PPMA acts proactively when the surface changes.
Goal-seeking agents remain, but as **bounded tools PPMA launches**, sandboxed, whose outputs are only
proposals until PPMA's Epistemic Core accepts them.

```
apps → /messages → doorbell/router → intake [interpret → decompose → maintain surface]
      → commit → SurfaceChangedTrigger → action → commit → delivery → apps
      ↺ outcomes return as events; dispatch results return through intake
```

**Skeleton and extension points.** Everything that does the work is an extension point: an in-process
Python Protocol implemented by a module and registered in `bootstrap`. Nothing here is networked.

| Fixed skeleton (kernel) | Extension points (the work) |
|---|---|
| the ledger · the stage order intake → action · the item and hub shapes · the memory verbs · the single commit path and gate · the north contract | apps (via manifest, at runtime, no code) · model, harness and storage adapters · memory categories and operations · memory policies · surface policies · lanes and profiles · suite guides (data) |

## 2. Component map

```
              app suites (ppma-health-suite, education, research) — one repo per suite (ADR-0012)
                    │  north contract v0 (docs/contract.md)
┌────────────────────────────────────────────────────────────────────────────────────────┐
│ 00 API            src/ppma/api/         HTTP + SSE binding of the contract (Built)     │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ 01 Runtime        src/ppma/runtime/     doorbell · System-1 router · lanes             │
│                                         delivery · command-expiry timers (Built)       │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ 02 Epistemic Core src/ppma/epistemic/   intake (interpret · decompose · surface)       │
│                                         action · gate · calibration · commit           │
│                                         views (Built + Planned)                        │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ 03 Agent Module   src/ppma/agents/      dispatch envelope · sandbox · staging (Built)  │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ 04 Persistence    src/ppma/persistence/ PORTS: EventLedger · StateStore                │
│                                         FileStore · Index (Built)                      │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ Memory            src/ppma/memory/      item & hub types · verbs · Protocols (Planned) │
│                                         categories, operations and policies            │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ South ports       src/ppma/gateway/     decide · extract · perceive · generate         │
│                                         embed · Harness (Built)                        │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ Adapters          src/ppma/adapters/    models/ harnesses/ storage/ — the ONLY place   │
│                                         vendor SDKs live (Built)                       │
├────────────────────────────────────────────────────────────────────────────────────────┤
│ Composition root  src/ppma/bootstrap.py config → which adapters are wired (Built)      │
└────────────────────────────────────────────────────────────────────────────────────────┘
contracts/   ppma-contracts — Pydantic source of truth for the north contract (published)
conformance/ ppma-conformance — black-box contract tests, runnable against any backend URL
```

### 00 API — `src/ppma/api/` (Built)

FastAPI binding of the north contract (`docs/contract.md` §8). Thin: validates with `ppma_contracts`
models, hands events to the Runtime doorbell, serves snapshot reads and streams SSE. No domain logic.

### 01 Runtime — `src/ppma/runtime/` (Built)

The persistent, doorbell-triggered daemon.

- **Doorbell & ingress** — validates app event batches before recording (ledger sequence, dedupe on
  `id`), enforces ingress rules (`check_inbound`) before anything is recorded (ADR-0011), then routes
  new events to lanes. Internal timers and dispatch results enter lanes as typed triggers; they do not
  pass the app-message doorbell. In the demo profile an inbound sequencer (`runtime/sequencer.py`)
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

**Demo profile (built, PPMA#54).** `bootstrap.build("demo")` enters typed intake and action
through the single `Deliberation.run` path. Intake admits source-bound observations, applies the
pure memory kernel, consolidates eligible items and maintains surface pointers in one versioned
commit. A committed surface change triggers action; proposals pass the manifest gate and calibrated
command scoring before commit. Each surface change is committed as a pending review attributed
to the event (or hub action timer) that caused it; an action pass reviews the changes its trigger
names, presents that cause as its trigger and removes them in its own commit, so a later intake
cannot re-attribute it and the version cursor never skips an unreviewed cause. Commands and dispatches link only to accepted hubs. Outcome and expiry bookkeeping releases
pending links. Memory support estimates never become command confidence.

Domain reasoning is a declared hand-written south-port fixture adapter (`adapters.models.demo`),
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

### 02 Epistemic Core — `src/ppma/epistemic/` (built for demo; production inference planned)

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
question gets a **bounded, relevant** subset of it from `_context_select` (trigger, touched hubs,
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

### 03 Agent Module — `src/ppma/agents/` (Built)

Bounded, goal-oriented execution launched only by a decision that carries a dispatch request.

- **Dispatch envelope** — goal, completion criteria, allowed context, tool scope, budget, deadline,
  stop conditions. Assembled by the Runtime from the Core's decision. Agents get context as data in the
  envelope; they never import `memory` (ADR-0016).
- **Sandbox, worker, result staging** — isolated workspace; runs through the `Harness` port; a staged
  report, evidence and proposed delta, pending until the Core reviews it.

Agents write their sandbox and staging only. Never authoritative state; never memory.

### 04 Persistence — `src/ppma/persistence/` (Built ports; durable adapter planned)

Ports only; implementations in `adapters/storage/`. Read ports in `persistence.read`, write ports in
`persistence.write`; the latter is importable only by `epistemic.commit` (enforced in CI).

- **EventLedger** — append-only, sequenced, per space. Every message in or out is recorded here.
- **StateStore** — authoritative current state, versions, topology, dispatch and command metadata.
- **FileStore** — PPMA-owned artifacts. App-owned raw content stays in the app, preserved by resource
  reference (ADR-0013).
- **Index** — full-text/vector/caches. Derived and rebuildable; never a source of truth.

Planned: a durable (non-in-memory) storage adapter and scheduler/timer recovery.

### Memory — `src/ppma/memory/` (Planned)

A pure package (ADR-0016): item and hub types, the memory verbs, lifecycle rules, and the Protocols
for categories, operations and policies. No I/O; imports neither `gateway` nor `persistence`. It sits
below `epistemic` in the layer order (§11). Details in §4 and §5.

### Code map

| Component | Built modules | Planned (ADR-0016–0020) |
|---|---|---|
| 00 API | `api.app`, `api.sse`, `api.auth`, `api.demo` (`/_demo` only) | recall read route (ADR-0020) |
| 01 Runtime | `runtime.doorbell`, `router`, `lanes`, `delivery`, `activation`, `dispatches`, `service`, `demo_clock`, `demo_tap`, `demo_activity`, `demo`, `scheduler` (demo profile) | command delivery/expiry recovery |
| 02 Epistemic Core | `epistemic.core`, `triggers`, `decisions`, `records`, `observations`, `deliberation`, `gate`, `calibration`, `expiry`, `commit`, `views`, `pipeline`, `_pipeline_*`, `_context_select`, `_dispatch_scope` | production model-backed intake/action |
| 03 Agent Module | `agents.sandbox`, `agents.worker`, `agents.staging` | — |
| 04 Persistence | `persistence.read`, `persistence.write` | other storage adapters |
| Memory | `memory` item/replica/category types, reducer, verbs, policies, hub/surface | additional category registration |
| South ports | `gateway.types`, `gateway.models`, `gateway.harness`; command scoring | real calibrated provider |
| Adapters | `adapters.models.fake`, `adapters.harnesses.fake`, `adapters.storage.memory`, `sqlite`, model/harness replay, readable fixtures, demo inference | real model and harness adapters |
| Composition | `bootstrap.build(profile)`, `cli` | category/operation/policy registration lists |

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

`decide` also scores candidate commands during the action phase: state = the supporting items (claims,
support, provenance) and the surface diff; question = "issue `<tool>(<args>)` now?"; options yes/no.
A JEV-class adapter returns a calibrated probability (`calibrated=True`); LLM or rule adapters return
`calibrated=False`, and the calibration layer maps it (ADR-0016).

Routing (which adapter serves which port for which task) is configuration in `bootstrap`. Every port
has a deterministic `fake` adapter — used by all tests and by `ppma serve --profile fake`, the mock
backend app repos develop against. South ports are internal and unversioned until they need to be
published.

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

**Verbs** (fixed; every memory change is one of them and goes through `epistemic.commit`): `observe`,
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

The surface is committed state (through `epistemic.commit`, with provenance), so it survives restarts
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
- **Dispatch.** A bounded, sandboxed agent run launched on `DISPATCH`. Its result is a proposal until the
  Core accepts it. Agents propose, never commit.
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
(data, not code) or by scanning manifests; a suite can seed it but never ships code into the core. When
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
demo). Route B: the PPMA-owned core with System-1 (JEV-class) models + LLMs + memory-native models. The
conformance suite is the referee: any backend that passes it can serve the apps. The first Route A target
is the health suite demo (`docs/plans/2026-10-09-route-a-health-demo.md`).

## 11. Invariants (enforced where possible)

| # | Invariant | Enforced by |
|---|---|---|
| 1 | Apps report facts; PPMA decides. Apps never send commands to PPMA. | contract (`/messages` rejects commands) |
| 2 | One ingestion path: all app→PPMA traffic is events on `/messages`. | contract, conformance |
| 3 | Only `epistemic.commit` writes authoritative state. | import-linter |
| 4 | Agents never touch persistence or the Epistemic Core; they propose via staging. | import-linter |
| 5 | Vendor SDKs only under `ppma.adapters`. | import-linter |
| 6 | Core components never import adapters; only `bootstrap` wires them. | import-linter |
| 7 | `ppma_contracts` depends on nothing in `ppma`. | import-linter |
| 7a | Current layer order: api > runtime > (epistemic \| agents) > (gateway \| persistence); siblings never import each other. Planned: add `memory` to the bottom layer and forbid `agents` → `memory` (ADR-0016). | import-linter for current layers; memory rules come with implementation |
| 8 | Contract changes are versioned; breaking ⇒ version bump. | CI contract check |
| 9 | Provenance is always recorded internally. | review, tests |
| 10 | Emitted confidence is calibrated. | review, tests |
| 11 | User-pinned settings are never overridden by learning. | contract, conformance |
| 12 | No real model calls in tests or CI. | `live` marker, no secrets in PR CI |

## 12. Open questions

The open questions live in `AGENTS.md` §15. One addition from this document: **which agents may read a
space's memory** (ADR-0020) — it belongs to the existing auth question.
