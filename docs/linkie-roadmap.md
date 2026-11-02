# Linkie transition and refactor roadmap

Updated 2026-11-02 · [Tracker #2263](https://github.com/Jianyu010/PPMA/issues/2263)

**Goal:** refactor the working PPMA into Linkie's six independently usable packages while
preserving its capabilities, correctness and performance. Memory's menu/detail redesign and
independent Commander development proceed alongside extraction, against the same Linkie
contracts. A different directory tree alone does not meet this goal.

**Branch scope:** documentation and package structure only. There is no application code, PPMA
Core, executable test suite, build system or CI workflow in this branch. The existing PPMA
implementation remains on other branches and at the [recorded source baseline](https://github.com/Jianyu010/PPMA/blob/064dca110677708de19ce113b95e8ff54818c286/).
References to current/legacy code below identify extraction inputs there, not files here.

This roadmap carries forward the owner's **Plan PPMA memory extraction** discussion
(2026-10-30–2026-11-02), its [preserved design documents](linkie-baseline/README.md), and the
owner's roadmap instructions on 2026-11-02. It separates accepted design from implementation
and verification. **Backend → Memory submission is designed and accepted; it is not an open
architecture question or an implemented standalone service.**

- [1. Detailed Memory refactor](#1-detailed-memory-refactor): boundaries, scenarios and tasks.
- [2. Six-package separation](#2-six-package-separation): scope and task lists for every package.
- [3. Parallel delivery and integration](#3-parallel-delivery-and-integration): shared interfaces
  let Memory, surfaces and Commander progress together.
- [4. Preserve performance and behavior](#4-preserve-performance-and-behavior): comparable
  baselines, quality checks and cutover evidence.
- [5. Migration and naming](#5-migration-and-naming): authority, compatibility and rollback.
- [6. Checkpoint and next work](#6-checkpoint-and-next-work): what is true and what comes next.

## 1. Detailed Memory refactor

### 1.1 Deliverable and scope

Memory ships its reasoning engine and memory-owned data layer together, as an independently
installable service plus a lightweight public contract/client. Linkie and Digital Mate use
**separate instances and data**, sharing release artifacts. DM need not install Backend,
Proactivity, Missions or Bridge. HyperAgent is a library dependency, not a required daemon.

Memory owns interpretation, reconciliation, memory maintenance, validated commits, durable
receipts, processing progress, memory provenance and permitted retrieval. Product admission,
routing, app installation, learned ingress filters, act management and execution remain outside.
A public read reaches the data layer without going through memory reasoning or waiting for
pending ingestion. It never returns intermediate extraction or an uncommitted belief.

A receipt is durable responsibility for processing, not a promise that a surface entry will be
created. There is no second semantic admission gate after the host decides to submit; schema,
authorization and resource-limit checks still apply. Internal retries/checkpoints belong inside
Memory and do not automatically require new public operations.

### 1.2 Boundary register

Each row is a distinct contract or integration responsibility. Operation names below are
conceptual unless an accepted specification supplies a wire path.

| ID | Boundary / direction | What crosses it | Current design status / next work |
|---|---|---|---|
| MEM-01 | Linkie Backend or DM integration → Memory | Source observations, stable event identity, attribution, optional item/change/version hints, original attachments; durable receipt back | **Submission v1 accepted.** Implement and prove the existing design; do not reopen without new evidence |
| MEM-02 | Proactivity, DM or authorized UI via its backend → Memory | Complete permitted surface menu; exact-ID requests and full permitted details; revision/origin information | Two-level direction agreed; settle entry/menu/detail shapes and changed/retired/denied ID behavior |
| MEM-03 | Authorized owner tool via backend → Memory | Explicit correction, withdrawal or forgetting request and its observable outcome | Scenario identified; define distinct operations, authority, effects and retention |
| MEM-04 | Memory → subscribed Backend/Proactivity/DM | Committed changes and resumable positions; consumer reconnect/resync | Scenario identified; define envelope, revision/cursor rules, delivery and retention |
| MEM-05 | Proactivity ↔ Memory's action-status surface | Authorized operational-status publication and permitted read projection | Dedicated region requested; publication/recovery draft available; independent-owner claims deferred |
| MEM-06 | Memory engine → Memory data/commit layer | Typed processing/commit operations, validated changes, evidence and read projections | Internal boundary to extract; single memory-state owner, no unvalidated model writes |
| MEM-07 | Memory → HyperAgent public library APIs | Memory-owned prompts/schemas, model requirements, clearance, budgets; answers/usage/failures | Reuse current ports; remove product-specific coupling and define local composition |
| MEM-08 | Launching host/operator → Memory service lifecycle | Configuration, readiness, stop/drain, backup/restore and version compatibility | Package/deployment contract to specify; ordinary reads must not depend on host internals |

**Deliberately absent:** direct Missions → Memory calls/subscriptions, raw skeleton traversal,
generic public CRUD over private records, a second DM-specific memory protocol, or a required
shared Linkie/DM deployment. Missions receives context and work controlled by Commander.

Privacy crosses these boundaries without creating another package: keep the existing sensitivity
mark, derived-material propagation, owner-controlled processing and app disclosure, and model
clearance checks. Retrieval restrictions still need a concrete contract. Retrieval permission is
not permission to forward the result to an app or a model. Do not invent a new policy registry
without evidence that the existing marks and permissions cannot serve the requirement.

### 1.3 Scenario 1 — Receive an observation (MEM-01: design complete)

**Guiding scenario:** an app/connector reports an occurrence; Backend persists its identity and
submits it. Memory durably receives it, but the reply is lost. Backend retries after a restart.
Memory returns the original receipt and recovers the existing processing obligation. A genuinely
new occurrence with the same text and a different identity is still new evidence.

The accepted [submission v1](specs/memory/observation-submission.md) and
[its ADR](adr/0001-memory-submission-v1.md) are the design baseline:

- `POST /api/memory/v1/submit`; one memory scope per instance, not health/financial spaces.
- Required `source_id`, `event_id`, `content`; optional source `item_id`, `change_type`,
  `item_version`. Connectors normalize explicit change declarations; they do not infer them.
- Require `event_time` or the complete `(observation_time, observation_party)` pair. Upstream
  attribution is preserved across retries; Memory independently records `event_receive_time`.
- JSON for event-only input; one multipart request for event plus original files. Memory owns
  extraction. Initial formats: PDF/JPEG. The receipt covers the event and all attachments.
- `202` for new durable receipt, `200` for an authorized duplicate. Deduplication is indefinitely
  by `(source_id, event_id)` **only**, with no payload comparison/hash requirement or `409`.
  Reusing an ID with changed contents returns the original receipt and ignores the new contents;
  the caller owns consistent identity reuse.
- Preserve the accepted revision/error/authentication/source-binding/sensitivity/size rules.
  Memory revision is not source chronology or merely a reception counter.

Tasks:

- [x] Finish the consumer-facing submission design and its rationale.
- [ ] Publish versioned request/receipt/error definitions and the lightweight client.
- [ ] Implement durable event/file receipt, atomic duplicate recognition and recoverable work.
- [ ] Adapt Backend/DM input translation; persist identities before the first attempt, including
  stable mapping of connector retries to Backend ingress records.
- [ ] Prove lost-reply/crash/concurrent-duplicate behavior, same-content distinct events,
  changed-content duplicate keys, limits, denied retries and acknowledged attachment recovery.

These are implementation/conformance tasks, not reasons to restart the finished API discussion.

### 1.4 Scenario 2 — Read a menu, then fetch details (MEM-02)

The [Memory–Commander interface draft](specs/memory/commander-interface.md) now supplies
concrete fields, paging, changed-ID handling, read coverage and validation proposals,
plus MEM-04/05 interaction diagrams. Review those proposals against the tasks below;
their existence does not mark the acceptance, implementation or measurement tasks complete.

**Guiding scenario:** Commander or DM reads the complete permitted surface as a compact menu,
selects entry E by exact ID, and requests its details. Between those reads, ingestion changes E,
retires it or changes who may see it. The consumer must know what it actually received and must
not treat a menu preview as the complete evidence for an action.

Agreed direction:

- Layer 1 is the complete permitted **menu**; layer 2 is full permitted entry content available
  through **exact ID matching**. Details are hidden from the initial menu/context, not private
  skeleton data. Skeleton/provenance internals stay inaccessible externally.
- Reads are asynchronous with ingestion and expose committed state. No initial general semantic
  search API or historical snapshot service is assumed.
- A concise, permission-filtered origin/derivation summary may accompany details. Action “Why?”
  belongs to Proactivity/Backend, based on the actual information and versions used.

Tasks and decisions:

- [ ] Define what counts as a surface entry and the relationship of legacy fine categories,
  fact/act presentation, lifecycle and visibility. Do not conflate a projection with ownership.
- [ ] Define menu fields, complete-coverage markers, stable IDs and detail shape; preserve complete
  details and multi-source/app association. Specify large-menu transport without silent omission.
- [ ] Set changed/retired/unknown/denied-ID behavior and menu-to-detail revision semantics.
  “Latest committed details with explicit differences” was a recommendation, **not an accepted
  snapshot guarantee**. Do not assume retired content is publicly retrievable.
- [ ] Apply disclosure restrictions consistently to menus, IDs and origin summaries; prevent an
  ID lookup from bypassing a menu restriction or exposing private provenance.
- [ ] Track full-detail read coverage separately from menu exposure; Commander retains its actual
  decision basis. Define validation before accepting an effect under a changed memory basis.
- [ ] Test the normal sequence and changes between reads; verify reads do not wait for ingestion
  or invoke a memory model. Measure total menu/detail round trips and assembled context cost.

**Reuse current work:** [surface/menu.py](https://github.com/Jianyu010/PPMA/blob/064dca110677708de19ce113b95e8ff54818c286/src/ppma/core/surface/menu.py) already implements
an Entry-only `menu-v2` projection. [ADR-0050](https://github.com/Jianyu010/PPMA/blob/064dca110677708de19ce113b95e8ff54818c286/docs/adr/0050-menu-surfaces-and-entry-id-retrieval.md) separates
that stage from the target fact/act layout. Reconcile this code and its tests with the standalone
contract; do not build a competing menu implementation or declare the entire fact/act migration
complete because the menu renderer exists.

### 1.5 Scenario 3 — Correct or forget information (MEM-03)

**Guiding scenario:** the owner corrects a remembered statement or asks to forget it. Separately,
a calendar source reports that an event was deleted. Other sources may still support related
knowledge. These are different requests with different effects.

- [ ] Define correction, source-assertion withdrawal and explicit forgetting separately, with
  the caller/authority, target identity, confirmation and result for each.
- [ ] Decide effects on current details, menu membership, supporting evidence, derived claims,
  original files, processing work and future re-ingestion.
- [ ] Reconcile forgetting with indefinitely retained submission receipts; source deletion must
  not silently erase another source's evidence or all historical knowledge.
- [ ] Define retry and concurrent-correction behavior, and what a reader/change subscriber sees.
- [ ] Specify purge/restore exceptions: ordinary restart preserves receipts; erased history cannot
  promise deduplication. Prove the explicit retention/restore guarantees before advertising them.

**Status:** scenario agreed for design; no operation path or complete contract accepted yet.

### 1.6 Scenario 4 — Follow changes and reconnect (MEM-04)

**Guiding scenario:** Proactivity follows Memory changes, disconnects while ingestion commits,
then restarts. It must resume or explicitly rebuild from current state without silently missing
work, replaying an effect twice or treating receipt acknowledgement as a new belief.

- [ ] Define which committed changes are published, their IDs/revisions and bounded payloads;
  distinguish receipt/progress changes from surface changes and operational projections.
- [ ] Define subscription start, resume cursor, duplicates/order, acknowledgement responsibility,
  retention/expiry and a full resynchronization path.
- [ ] Couple content and revision coherently. Different permitted surface content cannot carry
  the same revision/representation; different revisions may still expose the same surface.
- [ ] Keep host wake consumption and act deduplication separate from stream delivery guarantees.
- [ ] Test disconnect before/after consumer persistence, replay, expired cursors, restore epoch
  changes, slow consumers and reconnect storms without unbounded polling/model calls.

**Status:** consumer workflow identified; wire and lifecycle guarantees remain to design.

### 1.7 Scenario 5 — Reconcile related, conflicting or late observations (MEM-01/MEM-06)

**Guiding scenario:** source version 12 arrives before 11; two sources disagree about one fact;
an `update` arrives before any known `add`; or an app sends no item/change hint. Delivery identity
must not be mistaken for chronology, source authority or permission to mutate a memory record.

- [ ] Keep retry identity `(source_id, event_id)`, source-object association `(source_id, item_id)`,
  source-issued `item_version`, attributed time and Memory commit revision distinct.
- [ ] Move identity-directed preprocessing into Memory so Linkie and DM reuse it. Retrieve
  associated entries and linked context before reasoning rather than always sending the whole
  surface. Missing hints still have a supported interpretation path.
- [ ] Define source-specific stale-version handling, conflicting evidence, correction authority
  and unknown-item behavior without imposing a total order across unrelated sources.
- [ ] Keep `add/update/delete/null` as source reports, not generic database mutation commands.
  Do not drop model reasoning or merge distinct occurrences merely because a hint is present.
- [ ] Test late arrivals, concurrent sources, repeated evidence, unknown source items and missing
  hints; compare reconciliation quality, model calls/tokens and ingestion latency to baseline.

**Status:** submission fields are settled; reconciliation policy/internal operations still need
scoped design and implementation. This is not an invitation to expose every internal stage.

### 1.8 Separate topic — Proactivity and the action-status surface (MEM-05)

**Guiding scenario:** Commander triggers a report mission. Before it completes, Commander or
another permitted consumer reads Memory again. It must see that work is underway and avoid
proposing the same action solely because it sees the original need again.

- [ ] Design an explicit publisher contract and dedicated retrievable action-status region.
  Preserve the authoritative operational owner; Memory exposes a projection, not an inferred
  replacement of Proactivity's act record.
- [ ] Define action identity, publisher scope, lifecycle updates, revision/freshness and the
  relationship of publication to accepting, dispatching and completing work.
- [ ] Define interruption/recovery/reconciliation between the owner and projection; do not make
  operational visibility wait on a model rediscovering an action from event text.
- [ ] Specify consistency and duplicate-prevention separately. Two actors can both read before
  either publishes; surface visibility alone is not an atomic claim/grant protocol.
- [ ] Keep Memory reassessment/expiry, Commander reconsideration and execution deadlines distinct.
- [ ] Test competing proposals, delayed/out-of-order publication, crashes and stale readers.
  Standalone Memory must work with no running Proactivity instance.

**Status:** the region and rationale are owner-requested; a detailed
[interface proposal](specs/memory/commander-interface.md) is now available.
See the [recorded discussion](architecture/proactivity-surface-interaction.md).
Review this jointly with Commander and MEM-02; the mechanisms are not yet accepted or implemented.

### 1.9 Internal extraction, lifecycle and completion evidence (MEM-06–08)

- [ ] Classify memory versus product state in Ingestor, surface, skeleton, commit and storage.
  A skeleton includes mission/command/decision history today; do not move all of it into Memory.
- [ ] Replace Ingestor's Commander imports, generic foreign-key reads and callable-bearing
  proposals with typed interfaces. Keep Memory's deterministic commit validation underneath
  model proposals; persistence adapters remain private to the owner.
- [ ] Provide local composition, fake inference and explicit HyperAgent sessions/configuration.
  Keep prompts and answer schemas with Memory rather than moving policy into HyperAgent.
- [ ] Define service startup/readiness, shutdown/drain, recovery, health and artifact versions.
  Shared-model scheduling/budget coordination is a deployment concern only where resources are
  actually shared; do not turn it into new submission-envelope machinery.
- [ ] Build/install wheels in a clean environment, launch Memory as a separate process, and run
  a small DM-style consumer with no Linkie source path or private imports.
- [ ] Rehearse synthetic populated-state migration, useful post-upgrade work and usable rollback.
  Measure correctness, recovery and performance across the actual TCP boundary.

**Memory is complete only when** its advertised contracts pass black-box conformance, standalone
installation/recovery works, Linkie integrates through the same public interfaces as DM, and
end-to-end quality/performance meets section 4. An editable install or green import check is
insufficient. [Pending-observation discovery #2219](https://github.com/Jianyu010/PPMA/issues/2219)
remains deferred; do not confuse it with committed menu/detail or action-status visibility.

## 2. Six-package separation

These are the **six capability packages** from the original discussion. Contracts/clients,
provider distributions, the desktop frontend/shell and the development dashboard are supporting
artifacts with their own boundaries; they are not extra peer reasoning/control packages.
Directory names do not settle exact wheel/import names. The full provisional showcase is
recorded in [linkie-scaffold.txt](linkie-scaffold.txt), not a mandate to populate every leaf.

| Package | Target location | Owns | Default runtime placement |
|---|---|---|---|
| Backend | `ppma/backend/` | Product assembly, ingress, admission/grants, routing, delivery and combined views | Linkie host |
| Memory | `ppma/memory/` | Memory engine, validated memory data, evidence, receipt/processing and retrieval | Memory service |
| Proactivity | `ppma/proactivity/` | Commander reasoning, acts/plans, decisions and completion validation | Linkie host |
| Missions | `ppma/missions/` | Scoped execution, attempts, mailbox/checkpoints and execution evidence | Linkie host; isolated workers as needed |
| HyperAgent | `hyperagent/` | Inference/harness mechanics, adapters, per-instance sessions and usage | Imported library in its callers |
| Bridge/Connectors | `connector/` | App links, provider credentials, sensing/execution mechanics and receipts | Bridge host; standalone providers as needed |

Three default persistent processes: **Linkie host, Memory service, Bridge host**. Separate
packages may share a process while still using public interfaces and separate state ownership.
Memory includes its own data layer; there is no required separate data-plane or HyperAgent daemon.

### 2.1 Backend separation

**Boundaries:** apps/Bridge → ingress; Backend → Memory submission; committed changes → routed
wakes; Proactivity → authorized effect admission/routing; Backend ↔ Missions control transport;
Backend → apps/Bridge delivery; product API ↔ desktop.

**Guiding scenarios:** connector retry after a host crash; a remembered user request becomes an
act and a delivered command; owner policy changes while an effect is pending; a self-installed
filter/app requires authority and returns an outcome rather than becoming a memory mutation.

- [ ] Map current `api`, `runtime`, `bootstrap`, admission/calibration and product-control parts
  of `core` into a host that composes published factories without importing private internals.
- [ ] Specify ingress identity/attribution, grants, routing, committed-change consumption and
  durable delivery contracts. Backend transports Commander-controlled mission work; it does
  not create an independent decision authority over Missions.
- [ ] Classify host-owned operational records and define their validated commit/recovery path.
- [ ] Publish the desktop/backend API contract and combined-view freshness rules.
- [ ] Keep learned filters, app install/uninstall and product policy outside Memory; preserve
  owner-pinned settings, app permissions, calibrated commands and provenance.
- [ ] Migrate one event-to-effect flow through public capability interfaces; retain old app
  contract compatibility until an explicitly versioned change is accepted.
- [ ] Prove restart/dedupe/outcome behavior, no bypass of admission, and whole-flow performance.

**Done when:** the host assembles replaceable capability implementations and existing app flows
work through their contracts without foreign tables or a new all-knowing Core facade.

### 2.2 Memory separation

**Boundaries and scenarios:** MEM-01–08 and the five scenarios plus action-status interaction
in section 1 are the detailed task list, not a separate competing plan.

- [x] Accept Backend/DM → Memory submission v1.
- [ ] Finish retrieval, correction/forgetting, changes/reconnect and reconciliation decisions.
- [ ] Design action-status publication jointly with Proactivity.
- [ ] Extract engine/data/commit boundaries and public artifacts.
- [ ] Deliver menu + exact-ID details in the new package, reusing existing surface work.
- [ ] Prove independent installation, TCP conformance, recovery, migration and performance.

**Done when:** the same published Memory capability serves Linkie and an independent DM-style
consumer, with separate deployments and no dependency on the other five implementations except
HyperAgent's declared public library interface.

### 2.3 Proactivity / Commander separation

**Boundaries:** host wake/context → Proactivity; Proactivity → Memory menu/details and change
subscription; Proactivity ↔ action-status projection; Proactivity → host effect/mission intents;
outcomes/evidence → act management; recorded decision basis → action explanation.

**Guiding scenarios:** read a menu and details to plan a report; observe that it is already
underway; receive a successful execution that does not satisfy the act's completion criteria;
reconsider when memory or authorization changes between decision and dispatch.

- [ ] Extract current `core/commander` reasoning and act/plan responsibilities into a public,
  independently testable Proactivity package. Reconcile current ADR-0050/fact-act work first.
- [ ] Define wakes, act identities/lifecycle, completion criteria, intent/result and recorded
  decision-basis contracts. Distinguish no-op decisions, commands, execution success and fulfilled acts.
- [ ] Implement Commander against the accepted Memory client/menu/detail contract and a
  conforming fake; do not wait for the real Memory service to finish before independent work.
- [ ] Jointly settle full-detail coverage, stale basis revalidation, action-status publication
  and concurrency with Memory/Backend; a check then a write is not automatically atomic.
- [ ] Keep act records and their validated mutations in Proactivity; expose status through
  explicit projections. Do not re-ingest each operational transition through an LLM.
- [ ] Route work to Missions through the host with Commander-controlled scope/context; define
  handling of answers, outcomes, cancellations, failures and restart/reconsideration.
- [ ] Compare decision/action quality, missed/duplicate actions, latency, calls and total tokens
  on the same scenarios. Preserve a faithful “Why?” using the actual read basis.

**Done when:** Commander can be developed/tested separately and replaced by a contract-compatible
implementation, while making equally correct decisions through Linkie's public boundaries.
This is a **parallel development track**, not a post-Memory cleanup phase.

### 2.4 Missions separation

**Boundaries:** Commander-controlled work/input via host → Missions; Missions → HyperAgent
harness; progress/results/evidence → host/Proactivity; authorized pause/resume/cancel/revoke.
There is no direct Memory client or subscription.

**Guiding scenarios:** a mission continues across routed input; cancellation races with completion;
a worker dies after an external action; a completed execution produces a proposal, not a committed
belief or an automatically fulfilled act.

- [ ] Separate current Core-owned task grants/control from mission-owned execution attempts,
  mailbox/checkpoints and process handles; reconcile the existing mission-control lifecycle.
- [ ] Define scoped start/input/status/result/cancel contracts, stable identities and epoch/
  revision rules. Decide the native internal-app contract without requiring Bridge transport.
- [ ] Extract execution supervision and local composition behind those interfaces; retain
  sandbox boundaries and bounded model/budget/deadline behavior.
- [ ] Define crash recovery, ambiguous external attempts, revoked/late input and result staging.
- [ ] Prove Missions cannot grant itself work, directly commit Memory, or certify act fulfillment.
- [ ] Test restart, stale epoch, cancellation, duplicate input/result, routing and resource use.

**Done when:** independently packaged execution remains supervised by Commander/host authority,
recoverable and behaviorally equivalent without private Core or storage access.

### 2.5 HyperAgent separation

**Boundaries:** Memory/Proactivity → inference API; Missions → harness API; local factory/config
→ explicit instances; adapters → model/agent providers; usage/failures → caller.

**Guiding scenarios:** Memory and Commander use the library concurrently with different session
state; a provider times out or rejects a schema; a repair/fallback consumes additional tokens;
one process restarts while another still uses the same model server.

- [ ] Extract `src/ppma/hyper_agent` ports/types/adapters and explicit public factory/configuration.
- [ ] Remove Core-specific task registry/prompt assumptions; capabilities own namespaced task
  descriptors, prompts and schemas, while HyperAgent validates generic execution requirements.
- [ ] Declare optional provider dependencies and keep sessions/handles per instance; no hidden
  shared global state or dependency on Backend, Memory, Missions or Proactivity implementations.
- [ ] Preserve effort/capability routing, clearances, deadlines, retry ownership, usage provenance
  and monetary admission; count every physical attempt and repair/fallback.
- [ ] Define coordination only for resources genuinely shared across processes: model removal,
  drain, configuration, scheduling or shared budgets. A library does not imply a central daemon.
- [ ] Prove adapter/harness conformance, independent installs and concurrent-instance isolation;
  compare overhead/call behavior under identical fake or replay inputs.

**Done when:** each capability uses the same swappable inference/harness mechanics without
inheriting another capability's policy or state.

### 2.6 Bridge / Connectors separation

**Boundaries:** external apps ↔ provider adapters; providers ↔ SDK; SDK/Bridge ↔ app-facing
contract; host ↔ connector lifecycle; command → policy/execution → outcome.

**Guiding scenarios:** reconnect a provider with a saved cursor; retry delivery without creating
a new source occurrence; execute one authorized command despite repeated delivery; revoke a
provider grant; reinstall a connector without losing source identity or execution receipts.

- [ ] Separate Bridge host (`connector/backend`), independent SDK (`connector/sdk`) and each
  provider (`connector/providers/<provider>`); retain standalone connector support.
- [ ] Preserve source/account identity, delivery IDs, time attribution and explicit change hints.
  Fetch original files with provider credentials; Memory owns extraction of submitted bytes.
- [ ] Preserve policy checks, at-most-once execution, expiry, outcomes, echo suppression, liveness,
  credential isolation and provider-specific calculations from that provider's data only.
- [ ] Define plugin discovery, install/enable/disable/upgrade and signed artifact compatibility.
- [ ] Migrate providers one at a time with fake upstream tests; prohibit sibling-provider imports
  or implementation dependencies on PPMA packages.
- [ ] Verify linking/revocation/retry/recovery and sensing-to-receipt/command-to-outcome performance.

**Done when:** SDK and provider artifacts install independently and existing native/bridged apps
remain conformant without importing Linkie's private implementations.

## 3. Parallel delivery and integration

**Branch strategy (owner decision):** `codex/linkie-transition` is the long-lived integration
branch, starting from zero application code. Refactor feature branches merge here while normal
PPMA development continues to merge into `main`. After the refactor is complete, adapt all
continuing main developments into Linkie's new packages, verify convergence and replace main
with the assembled Linkie product. This branch must not merge into main as an early cleanup PR.

Follow [branching and final cutover](procedures/branching-and-cutover.md). The
[main convergence ledger](migration/main-convergence.md) tracks source changes from the pinned
baseline; inventory now, port at convergence. Whole-branch merges from main must not reintroduce
the old implementation. Final comparison includes the latest main cutoff as well as inherited
performance bounds, and a final tail audit accounts for changes during porting.

Parallel work is intentional. **Shared contracts lead; independent implementations follow;
whole-product evidence gates integration.** It is not necessary to finish all of Memory before
starting Commander, nor to rewrite both against provisional private interfaces.

| Track | Can progress alongside | Shared checkpoint before integration |
|---|---|---|
| A: Memory extraction and submission | B, C, and HyperAgent boundary work | Accepted submission plus ownership/commit ADR and conformance cases |
| B: Menu/detail surface redesign | A and C | Joint menu/detail, IDs, disclosure, revisions and read-coverage contract |
| C: Independent Commander/Proactivity | A/B using a conforming Memory fake | Same published Memory contract; act/intent and action-projection agreements |
| D: Backend/Missions/Bridge extraction | A–C through agreed ports | Grants/routing/result/ownership contracts; no duplicate command authority |
| E: Packaging, migration and measurement | Every implementation slice | Clean artifacts, paired behavior/performance results, restart/rollback proof |

1. **Record the baseline:** pin source/model/environment/workloads and map current state/authority.
   Adopt superseding ownership/composition ADRs before changing the running invariants.
2. **Publish the shared contract slices:** submission is ready; menu/detail and action-status
   design are the next joint work. Make fixtures and consumer conformance reusable by both sides.
3. **Implement within the intended package:** keep source, tests and package-local docs with its
   owner. A temporary adapter can translate old boundaries, but must have a named removal step.
4. **Integrate vertical slices:** observation → receipt → committed menu/detail; then change →
   Commander decision → admitted intent → outcome → action status. Compare to the legacy behavior.
5. **Converge, migrate and cut over:** complete Linkie, then port and verify main's continuing
   developments through a final cutoff. Replace main only when capability parity, performance,
   compatibility and recovery are proven. Keep one authority per state/effect.

Use branch/PRs by package or bounded contract slice. Avoid simultaneous independent changes to
shared types: contract changes are versioned and reviewed with both consumer and provider cases.
Mocks must implement the actual accepted contract; passing against a convenient mock is not
integration evidence. Parallel development here is a delivery plan, not a claim work has run.

## 4. Preserve performance and behavior

**No deterioration is the objective, not an assumption.** Moving work behind TCP or shortening
a prompt can worsen overall latency, quality or total calls. Measure the complete task, including
menu/detail calls, follow-up model requests, retries, queueing, serialization and failures.

### 4.1 Baseline and comparison protocol

- [ ] Pin the current comparison SHA, fixture corpus/state, scenario IDs, model/provider/version,
  settings, hardware/runtime and cold/warm cache conditions. Use identical inputs and equivalent
  authoritative starting state for before/after runs.
- [ ] Preserve existing useful scenarios and their assertions; add cases for newly exposed
  boundaries. Do not improve numbers by removing hard cases, dropping evidence, shortening
  required work or weakening privacy/recovery/completion semantics.
- [ ] Use deterministic fake/replay comparisons for development. Real-provider quality and cost
  evidence belongs to the existing authorized, bounded live lanes, outside tests/PR CI.
- [ ] Record successful outcomes, required-fact coverage, accuracy, missed/duplicate effects and
  reliability alongside latency, total input/output tokens, physical calls, cost where known,
  queue throughput, CPU/RSS, startup and on-disk growth.
- [ ] Measure durable receipt separately from ingestion completion, menu read, details fetch,
  decision completion and verified external outcome. A fast receipt cannot hide slow ingestion.
- [ ] Measure menu+details end to end at small and large surface sizes; compare both total token
  usage and retrieval/decision quality. Include changed/retired IDs and concurrent ingestion.
- [ ] Retain immutable before/after results with provenance and declared samples. Noise or absent
  usage is uncertainty, not proof of improvement or a zero-cost result.

### 4.2 Required workload families

| Family | What must survive the refactor |
|---|---|
| Submission/reconciliation | Durability, duplicate handling, multi-source conflicts, source versions, PDF/JPEG extraction and correct memory |
| Retrieval/decision | Small/large menu, exact details, complete evidence, disclosure, stale basis, greeting/simple factual query and full proactive task |
| Proactivity/execution | No-op, ask/answer, act/plan, mission, cancellation, completed-but-unfulfilled work and action-status visibility |
| Integration/recovery | Native/bridged apps, model/connector outages, retries, process death, revoked authority, restart, upgrade and usable rollback |
| Load/resource | Concurrent reads/ingestion/wakes, backlog growth, bounded memory/storage, tail latency and shared model contention |

Start from existing `tests/api/test_system*.py`, `test_core_rules.py`, surface menu/detail tests,
mission/recovery tests and reviewed `tests/scenarios` capability coverage. Inventory the current
cases against these families before adding duplicates or claiming complete coverage.

### 4.3 Acceptance and tooling limits

The accepted [cadence performance standard](https://github.com/Jianyu010/PPMA/blob/064dca110677708de19ce113b95e8ff54818c286/docs/specs/regression-scenarios.md#173-performance-reference-and-budget)
remains authoritative: best verified historical reference, positive cost/token/latency bounds of
+5%, accuracy bound of -5% with required facts and absolute floors, and proper repeated cohorts
and independent confirmation. These are existing acceptance bounds, **not a target to spend
5% more**. Aim for equivalent or better behavior/performance and expose every measured regression.
Do not replace the historical reference with a slower recent run or a new package name.

Changed models/environments require a paired bridge on retained workloads, preserving inherited
bounds. Missing baseline/history/usage is `NO_BASELINE`/`BLOCKED`, not PASS. Tail P95 requires an
adequate declared load sample; three timings are not a tail-latency measurement. Report functional,
coverage, recovery and performance results separately. A material or out-of-bound regression
requires fixing or an explicit owner decision on the quantified trade-off; do not silently waive it.

[Internal profiling](https://github.com/Jianyu010/PPMA/blob/064dca110677708de19ce113b95e8ff54818c286/docs/specs/internal-profiling.md) already provides content-free stage/usage data,
but is currently process-local. Define cross-process correlation before attributing a complete
Linkie task, without logging private content or double-counting nested spans. The existing
`scripts/profile_benchmark.py` measures profiler overhead, not full refactor equivalence. Reuse
its measurement practices without claiming it establishes service or product performance.

For this code-free preparation branch, verify documentation links, status consistency, preserved
source integrity and absence of executable implementation. There is no `make check` here. When
implementation begins, establish package-level checks plus clean-wheel installation, black-box
service/client conformance, forbidden dependency/authority tests and real-process recovery. Run
the legacy gate on the source baseline as comparison evidence, not as a test of this scaffold.
Legacy report-only cadence mechanisms do not yet prove complete production assurance; the
roadmap does not upgrade those claims merely by naming a new release.

## 5. Migration and naming

**Linkie** is the product name from 2026-11-02. The owner chose to retain `ppma` technical
identifiers now. PPMA also names the Backend/Memory/Proactivity/Missions family. Product naming
is separate from distribution/import names, CLI commands and deployed resource identities.

- [ ] Reconcile proposed [dependency](protocols/package-dependencies.md)
  and [data-ownership](protocols/data-ownership.md) matrices with current
  [legacy invariants](https://github.com/Jianyu010/PPMA/blob/064dca110677708de19ce113b95e8ff54818c286/AGENTS.md). Accept superseding ADRs before per-owner commits, new reasoning
  entry points or local composition roots replace the current single Core authority.
- [ ] Inventory fields/records across memory, skeleton, plans, acts, grants, tasks, delivery,
  settings/credentials and monetary liabilities; specify owners, identifiers and migration order.
- [ ] Design quiescence/checkpoint, backup, replay, atomic handover and restartable migration.
  Never allow two paths to issue an effect or two owners to write the same authoritative record.
- [ ] Rehearse populated upgrades and useful rollback in an isolated installation. After new
  writes, rollback needs reverse migration or a defined restore/replay boundary; never run an
  old binary against an incompatible database or imply post-backup changes survive a restore.
- [ ] Inventory remaining product presentation in GUI/desktop/translations/help/installers;
  migrate technical names only with explicit compatibility and precedence rules. Cover package
  and CLI aliases, env/config/data paths, IPC/wire namespaces, service/bundle IDs, release tags,
  repository URLs and connector discovery. Preserve user settings and source identity.
- [ ] Keep versioned north contracts and existing consumers compatible; breaking public changes
  require version/changelog and consumer-upgrade work. Contract/client/schema/storage versions
  are distinct; a broad dependency range alone does not guarantee compatibility.
- [ ] Split frontend/shell and dashboard only against documented interfaces; neither gains
  private access to capability databases. Carry CI/install/release evidence through the cutover.

The current [Linkie ADRs](adr/README.md) record decisions for the target architecture; ADR-0001
accepts Memory submission v1. Legacy PPMA ADRs remain in the source branch/history and govern
that implementation. They are migration constraints to reconcile explicitly, not an inherited
monolithic runtime in this branch. Detailed matrices marked proposed are not accepted merely
because the documents now live at their canonical Linkie paths.

## 6. Checkpoint and next work

| Item | Current state |
|---|---|
| Branch | `codex/linkie-transition`, from local `main` at `064dca110677708de19ce113b95e8ff54818c286` |
| Workspace | Isolated worktree at `/Users/jianyulong/.codex/worktrees/linkie-transition/PPMA`; the shared checkout continues its separate CI work |
| Prior feature work | The separate CI feature branch is untouched; its original `439112fb5` checkpoint and subsequent work are outside this branch |
| Rename | Product/docs name is Linkie; future technical naming and installed-product migration remain planned |
| Working source | **None in this branch.** Legacy runtime, contracts implementation, tests, workflows, installers and build/dependency files removed from this tree; retained in source branches/history |
| Design material | Canonical Linkie docs plus immutable showcase snapshot/digests; package documentation at target paths; complete provisional directory inventory retained |
| Accepted contract | MEM-01 submission v1 design complete; standalone implementation/conformance pending |
| Other contracts | MEM-02/04/05 and Commander handoff have an interface draft; remaining acceptance and engineering tasks stay open |
| Verification claims | Documentation integrity and code-free tree only. The interrupted legacy test run establishes no Linkie runtime or performance claim |
| Publication | Branch push authorized; no deployment, remote repository rename, release or data migration |

**Next discussion:** review the [interface draft](specs/memory/commander-interface.md),
especially “read menu E → E changes or retires → fetch E” and “an action is queued when its
memory basis changes.” The committed-memory/pre-dispatch-recheck principle is owner-selected;
wire fields and mechanisms remain proposals. Keep submission closed except for implementation
questions or new evidence. Review MEM-05 jointly without folding it into submission.

**Next engineering preparation:** pin the performance/capability baseline and map authoritative
state; write the superseding ownership/dependency ADR and the first bounded implementation plans.
Then Memory/submission, menu/detail and Commander can develop in parallel against agreed
contracts. No full rewrite or application data move is needed to review those deliverables.

Update task checkboxes only with their actual design/implementation/verification status. Each
substantial change gets the repository's normal dated status entry. Milestones have no invented
dates; publish estimates after scope and dependencies are known.
