# ADR-0050: Menu surfaces, fact/act work and verified act outcomes

- Status: Proposed
- Date: 2026-10-28
- Updated: 2026-10-28, in-place fact/act and act-outcome revision (#1903); no new ADR number.
- Issues: #1887/#1888 (initial publication), #1903 (this revision), #1403 (§6 items 3–4), #1767 (Stage A implementation; its scope is unchanged)
- Baseline: main `0010b47e183834e08415122e685553377d1101e9`, inspected on 2026-10-28; the original menu proposal inspected `4910019cb0dd2422e97c0efe031b448eae428be7`.
- Proposed amendments: ADR-0025's model-facing surface representation and top-level information/work taxonomy; ADR-0026's actionable Commander outputs as acts and decision 1's single ask, limited to the bounded continuation below.
- Preserves: authoritative Entries and their lifecycle, external/internal membership, the single Core entry point, the Committer's exclusive write authority, the `ask` boundary, provenance and permission rules, and ADR-0046's per-app handles.

This records a proposal, not acceptance or implementation. Existing Accepted ADR statuses remain unchanged.

## Context

PPMA stores memory as Entries and asks models over surfaces to propose ingestion changes or actions.
As memory grows, repeatedly carrying complete entry bodies consumes input, cached-read cost and
local-model context even when most entries are unrelated to the current work.

The inspected main already slices large surfaces: `command.decide` and jurisdiction-type asks
have a soft allowance of 32,000 Core-counted tokens. They carry complete entries when small and
select related entries when larger. This is useful, but does not separate a compact directory,
search hits and exact detail reads.

#1403 proposes a menu first for Commander: short rows naming entries, followed by full details
for the few IDs the Core selects from wake references, app handles and links. A further read is
a fallback. Jurisdiction follows only with a rule that it cannot change an existing entry it
has not been shown in full. ADR-0046 also allows one entry to carry several apps' handles, so
the menu must represent several associated apps without inventing a primary one.

This ADR defines the model-facing projection, retrieval ownership, typed ID lookup, optional
continuation, consistency and permissions. The owner further requests two top-level concepts,
**fact** and **act**, and a distinction between issuing a command and finishing the work it serves.
This is a revision of ADR-0050 itself, not a separate lifecycle ADR. It does not turn the
authoritative store, the owner's memory page or the north memory API into summaries.

The inspected main still has ten built-in Entry categories (`fact`, `goal`, `preference`,
`pattern`, `relation`, `commitment`, `episode`, `decision`, `procedure`, `concept`). Its technical
`WorkRecord.status` values are `open`, `answered`, `silent`, `settled`; MissionTask also has its
own execution lifecycle. Neither the two-kind projection nor the act lifecycle below is claimed
to be implemented by this documentation change.

## Decision

Decisions 0 and 13–14 and the two-kind examples describe the **target fact/act stage** (stage 4
in decision 12). Stage A/#1767 is a separately deployable, Entry-only menu projection. Its exact
row is `id`, **`category = Entry.category` (the existing fine category)**, `app`, `preview`, with
no act rows or lifecycle fields. It keeps the existing Commander answer/category interpretation
and fact-only Entry-ID helper operations. It does not implement the target taxonomy early.
The Stage A layout and the later fact/act layout are incompatible versions and must be isolated;
examples of the target are not permission to change #1767's schema or scope.

### 0. Use fact and act as the two top-level information/work kinds

| Kind | Meaning | Authority |
|---|---|---|
| `fact` | Declarative information PPMA holds: observations, constraints, preferences, known goals, relations, policies and past outcomes, subject to their provenance and confidence | Ingestor reconciles information; Core fixed rules and Committer retain their existing authority |
| `act` | Work PPMA has decided to undertake, with declared completion criteria and a lifecycle; may issue several commands or delegate to Missions | Commander proposes the work/authorization; Core validates and commits its authoritative record |

`fact` here is broader than main's current narrow `fact` category. It does not assert certainty:
inferred or disputed information retains its confidence, origin, sensitivity and external/internal
rules. A stored statement "the owner wants a weekly report" is information; accepting responsibility
to produce that report is an act. A goal is therefore not a third top-level kind, and mentioning a
goal does not silently authorize its execution. Legacy fine categories may survive as detail/plugin
metadata during migration; the top-level menu and model classification do not require ten choices.

All **actionable work** proposed by Commander is represented as an act: commands, dispatches,
plans, approvals sought and lifecycle changes have an attributable act. A command is an execution
instruction belonging to an act, not a third peer kind. A decision to noop or withhold action remains
a decision audit; do not manufacture ongoing work for every reasoning step. Routine Core transitions
of an already authorized act do not require a fresh Commander model call.

This is not a two-value replacement for raw event/message types. One incoming message may carry
both new information and a request. The existing Core entry point routes new facts through Ingestor
and commits dependencies before Commander decides using them, as in ADR-0044. A schema-only status
change can use fixed Core validation. Neither Missions' proxy nor a shared gate can grant itself
commit authority. A direct decision wake cannot assume an earlier, still-uncommitted ingestion has
already updated the surface; it must wait/revalidate its required dependencies.

The taxonomy covers the user-facing information/work projection, not every ledger envelope,
manifest, configuration record or audit row. Preserve those protocols and scopes.

### 1. Keep complete authoritative Entries; render model-facing surfaces as menus

Existing Core rules continue to maintain each Entry's claim, data, origin, confidence, tier,
until, links, handles, holder, provenance and lifecycle. External/internal membership remains
derived by the existing rules. A menu is a projection, not a third kind of memory or a change
to whether an entry is active or believed.

When this policy is enabled, both small and large surfaces use menus. Complete content enters
separate details blocks only when selected. It must not be smuggled into another block,
attachment or initial session history after the menu has been shortened.

In the target fact/act layout, a fact row has four default fields; `category` is the top-level kind, not the legacy fine category:

```json
{
  "id": "<existing-entry-id>",
  "category": "fact",
  "app": ["calendar", "mail"],
  "preview": "<first up to 100 Unicode characters of claim.text>"
}
```

`app` is **always an array of canonical app ID strings**. It is the lexically sorted,
deduplicated union of non-empty `Entry.source_app` and `Entry.handles[*].app`, as held by the
Core. One associated app is `["calendar"]`; no associated app is `[]`, never `null`, an omitted
field or an empty string. No arbitrary primary app is chosen. Updating one app's handle must
not erase another app from the row while it remains associated under this rule.

The array identifies associated apps, not a new origin, a permission grant or a replacement
for ADR-0046's full handles. Details retain the full handle identities, containers and
changeability. Search resolves an external item by its actual `(app, item_id)` handle, not by
guessing from this array. An empty array does not imply general sensitivity or missing provenance.

An act row adds its required lifecycle fields so a reader does not have to fetch its body to
learn whether work is still open:

```json
{
  "id": "<existing-act-id>",
  "category": "act",
  "app": ["code"],
  "preview": "Publish the ADR revision to main",
  "status": "ongoing",
  "result": null
}
```

An act in the target layout uses its actual stable Core identity, not a fabricated Entry ID or the ID of one command.
Its preview is the first up to 100 Unicode characters of its committed work description. Its `app`
is likewise a sorted unique array, derived only from Core-bound facts whose entries **and app
associations are readable in this reader's permitted view**, plus validated committed command
targets whose app association is readable there. Internal, cross-space or otherwise hidden
bindings contribute no exposed app ID. With no permitted association, use `[]`; if the work
description or remaining row still reveals forbidden information, omit the row. Filtering a
projection does not erase the underlying binding or grant access. Never guess apps from text. Failure stage, reasons, criteria, evidence and full
bindings stay in details. Fact rows do not gain fake act states.

Rows and previews are built deterministically, with no LLM summarization call. Previews are
cut by Unicode characters and rows have stable order. Versions, sensitivity and dependency
metadata stay in Core, rather than being repeated as long JSON on every row. Short challenge
or unplaced flags may be added within the menu allowance; their complete meaning is in details.
Neither a short preview nor a menu row counts as a complete read of data, links or permissions.

### 2. Search returns typed exact IDs; lookup reads those records without fuzzy replacement

The Core supplies two internal operations; these names describe the proposed interface:

```text
search_surface(query, allowed_view) -> SurfaceHit[]
lookup_surface(refs, same_view) -> DetailsBundle
# ref = {"category": "fact" | "act", "id": "<actual stable record ID>"}
```

A `SurfaceHit` carries the closed typed reference, authoritative version and match reason; it may
carry relevance but not a long body. A fact reference resolves to the actual existing Entry; an
act reference resolves to the Core-owned act record. An act ID is not an Entry ID, even if their
strings happen to coincide. `DetailsBundle` carries selected records' complete permitted rendering
and the actual read dependencies. Stage A may retain `search_entries`/`lookup_entries` as fact-only
helpers; it must not pretend an act is already supported or cast arbitrary work IDs into Entries.
A definite ID uniquely addresses a record; it does not prove that the record is relevant or its
claim true. Relevance is neither belief confidence nor a
local-model quality score.

| Reference | Resolution |
|---|---|
| Fact / Entry ID | Exact Entry lookup within the space, task visibility and lifecycle rules |
| Act ID | Exact Core act lookup with its own type, revision and permitted visibility |
| App item ID / handle | Resolve the actual `(app, item_id)` handle to an Entry ID first |
| Event / message ID | Use the existing event association; do not splice it into an Entry key |
| Work / command / plan ID | Resolve its existing type, bound entries and work content |
| Index key | Validate that it names an allowed Entry and recheck authoritative state |

Names, previews, hashes, vector similarity and menu positions do not create or replace record
IDs. The kind is validated before lookup; an unknown kind or a work/command ID presented as an
act ID is rejected rather than tried against another store. Two identical previews can name two
entries; an edit keeps the Entry's existing ID.
Unknown, retired, out-of-scope or inconsistent IDs return an explicit unavailable result.
Lookup must not silently choose a similar entry or treat a replaced entry's ID as its successor.

Valid waking `user.request`, answered-ask and work references remain valid in their own types.
They do not need a fabricated Entry first. Complete-read checks distinguish full Entry details
from full act details and the actual event or work content already provided to the model.

### 3. Core searches and prefetches before the first ask

```mermaid
flowchart TD
    W[Commander wake] --> V[Read allowed Core view and versions]
    V --> M[Build compact menu]
    V --> S[Search references and related content]
    S --> I[Typed exact fact or act IDs]
    I --> L[Lookup selected details]
    M --> A[Ask with Menu and selected Details]
    L --> A
    A --> D{Answer type}
    D -->|Final| G[Validate premises and permissions]
    D -->|Need more| R[Core checks and reads requested details]
    R --> B[One continuation ask]
    B --> G
    G --> C[Recheck versions and commit through Committer]
```

Search uses explicit wake entry references, namespaced app item IDs and handles, existing
Entry/skeleton links, open-work bindings, already available gate selections, and matching over
complete claim/data fields through existing rules such as `closeness`. It does not spend an
extra model call to choose from the menu.

The first ask prefetches entries the wake requires, existing protected open-work/holder entries,
and known conflict or correction links that change their meaning. Existing `must` protection
must survive final allowance packing. Only a few related optional hits are expanded; candidate
count, expansion count, menu size and optional detail size are separate limits. Do not expand
irrelevant bodies merely to fill a token allowance.

Search must not operate only on the first 100 preview characters: a later negation such as
"cannot attend Saturday" must remain discoverable through full fields and real object links.
The first implementation can use the current Core view and existing matching functions; it
requires no vector service. Storage Index hits are only candidates, not authoritative snippets.
Scanning local state in Core does not consume model input tokens; only carried content does.

### 4. Bound menus and optional details without truncating required content

Every allowed fact or act can produce a menu row. **Both kinds share one menu allowance**, one
stable ordering and one omission-accounting scheme. Stage A applies the same rule to its allowed
Entries only. Count `total` as the number of rows authorized for this reader before budget
packing, `shown` as the number actually rendered, and `menu_incomplete = (shown < total)`.
The counts include both kinds once the target layout is enabled, exclude forbidden records,
and do not disclose hidden-binding counts. Act lifecycle fields count against the same byte/token
allowance as fact fields; there is no unbounded second act menu.

Select required wake/open-work rows first, then optional candidates with deterministic relevance
and typed-ID tie breaks; render the selected set in a stable `(kind, actual ID)` order. The fact
`must` full-detail protection still applies independently. If required rows themselves exceed the
allowance, use the explicit capacity/failure path rather than silently dropping them or overflowing.
Show all authorized rows when they fit, otherwise show the bounded selection with the counts
above. Search still ranges over the entire authorized view, not just that selection. An omitted
row is not proof of absence.

Reduce optional details before required full content. If required material still exceeds every
allowed engine's capacity, use the existing explicit capability/failure path; do not remove
critical fields or lower sensitivity to squeeze the request into a model.

Details use the complete surface renderer permitted to this task, not `Entry.model_dump`,
replicas, raw ledger records or internal evidence. Allowances and top-k values are configuration
and measurement choices, not fixed savings promised by this ADR. A menu can itself exceed the
current slice and must be measured against that real baseline.

### 5. Permit one bounded Commander continuation for missing details

This explicitly proposes an exception to ADR-0026's single Commander ask. **Do not enable this
business loop before the proposal is accepted and implemented.** It applies only to
`command.decide`. Later jurisdiction/intake menu adoption does not gain multi-round permission;
that would require a separate amendment if prefetch within its existing asks is insufficient.

The normal path remains one business ask. A model missing necessary information may return
typed `NeedMore`, mutually exclusive with a final proposal:

```json
{
  "kind": "need_more",
  "refs": [{"category": "fact", "id": "<existing-entry-id>"}]
}
```

Before stage 4, the entry-only stage-2 continuation uses `entry_ids` for actual existing Entries,
with no act references or category reinterpretation. The typed `refs` example above is the target
stage-4 form; switching to it requires the aligned answer/prompt and layout version, not an
implicit upgrade of Stage A/#1767. Neither form is implemented or enabled by this publication.
A bounded `search_query` variant can be defined when no specific ID is known: Core searches,
selects IDs and looks up necessary details. It does not grant arbitrary database, file or network
query access. The following rules apply:

- A mixed NeedMore and commands/dispatch/plans/filters/Mission-operation answer is structurally
  invalid and has no effects.
- Core validates scope, IDs, versions, bytes and count, reads the details, recomputes labels and
  continues through the same `ask` boundary.
- One consistent-view attempt has at most one detail continuation: normally at most two business
  asks. If the second still lacks information, stop and record insufficient context or ask the
  owner; do not keep requesting details indefinitely.
- Existing bounded stale retries still apply. For three facade attempts and two business asks
  per attempt, a logical wake can have at most six business asks. Smaller caller budgets prevail;
  cumulative cost never resets between attempts. Transport retries and shape repairs keep their
  existing limits and are included in usage.
- Detail reads perform no authoritative writes or tool effects. The final proposal still uses
  the existing Committer, with no second reasoning or write entry point.
- A business information gap is not a malformed-answer repair. Core owns the answer shape and
  continuation state; HyperAgent retains technical validation and transport responsibilities.

Continuation helps discover omissions but does not prove complete recall. "No conflict was
retrieved" is not evidence that no conflict exists.

### 6. Require complete-read coverage for model-driven changes to existing memory

Commander validates actual premises before proposing effects, dispatches, plans or grants and
keeps existing permission, holder, flow, send-confirmation and command-calibration rules.

When jurisdiction/intake adopts menus, a model cannot modify an existing entry from its menu
row alone through reinforce, replace, contradict, supersede, promote, link, resolve, deactivate
or other verbs. Check the actual existing targets and necessary premises in the full-visible set.
This includes implicit identity/handle/holder redirects, where `observe` can modify an existing
entry even without an explicit target ID in the model answer.

Existing deterministic rules for typed holder/app facts and explicit user corrections remain
effective; lack of a model read must not disable fixed Core rules authorized by Accepted ADRs.
The new coverage guard concerns model-driven judgments.

Model-driven revisions to an existing act likewise require its full permitted details, completion
criteria and relevant authority/evidence dependencies; a short status row is insufficient. Core
fixed receipt checks may advance an already authorized act without a model read.

Core records the typed IDs, versions and dependencies actually rendered in full. Menu IDs and model
claims of having read something are not proof. Clearance reduction removes the corresponding
coverage as well as the material.

### 7. Keep menu, hits and details consistent; recheck before commit

Menu rows, search hits and lookup results use the same consistent Core view, including act
revisions and completion-evidence dependencies when acts are enabled. Initially, prefer
exact lookup in existing `SpaceView` data rather than a new authoritative store. Dependencies
include Entry versions and app changeability reports, manifests, flow, holders and open work
as `(space, key, version)`. The current Commander applies the newest app reports to its view,
so an unchanged stored Entry version is not enough to prove its rendered content unchanged.

`StateReader.list/get` is not a transaction snapshot across calls. Use existing facade reads,
version checks and bounded reconstruction; hold no database write transaction across inference.
Existing dependency checks and CAS must reject stale proposals after relevant facts or authority
change, rebuilding the view and invalidating old full-read coverage.

Negative conclusions such as "no conflict" also depend on the searched set. Detect new relevant
entries created during inference, not only edits to IDs that existed at search time. An initial
conservative set revision/fingerprint is acceptable and must be measured.

An event appended to the ledger but not yet ingested is not already an authoritative Entry.
Retrieval does not ingest it secretly or replace pending-event scheduling, and does not claim to
solve all synchronization involving uncommitted facts.

### 8. Label menus, details and actual session history

Previews and app associations can themselves be sensitive. Include their sources with details,
fixed blocks, attachments and linked provenance; lack of a body does not make a row general.
Act rows/details derive labels from every actually carried field and its derivation sources,
including app associations, work descriptions and evidence. Bound facts/associations are projected
only within this reader's permitted view as in decision 1; a Core-internal binding does not make
its app or existence public. Details likewise do not expand hidden bindings. Omit a row if its
remaining content cannot be disclosed safely. Apply this filtering before computing authorized
menu totals; a guessed act ID expands neither visibility nor engine clearance.
Commander reads only its permitted external view; jurisdiction retains its original two-surface
scope. Guessing an ID expands neither scope nor engine clearance.

HyperAgent rechecks each actual request's labels and capacity against its selected engine.
Newly read sensitive details require new labels, not the first ask's lower stamp. Existing
flow limits, limited argument reduction, plan provenance and send confirmation still apply.
Reading a detail grants no permission to disclose it or execute a tool.

### 9. Isolate old full-surface layouts from new menu sessions

Switching from the legacy full surface to Stage A's Entry menu, then to the target fact/act
menu, or rolling back explicitly isolates incompatible layouts/sessions. Adding
a menu after an old full base does not save its context cost. Initially render bounded menus
and selected details directly rather than adding another unbounded append-only log.

Adapters may manage technical representation/session compatibility, never memory selection.
Same-format requests may reuse caches. Previously permitted details retained in history remain
bounded and counted in actual input and labels; an old historical version is not a current full
read. Reordering every task's instructions and surfaces for cross-task caching is a separate
experiment, not part of this ADR.

### 10. Keep component responsibilities unchanged

| Component | Responsibility |
|---|---|
| Core | Menu projection, selection, typed ID resolution, lookup, business continuation, read coverage, premises/permission checks, authoritative act transitions and completion verification |
| Pure `core.surface` | Deterministic rendering from supplied data, no I/O or other Core-module imports |
| HyperAgent | Ask transport, technical routing, shape checks/repair, engine clearance, usage and technical session management |
| Storage | Existing authoritative-state ports and rebuildable indices, not truth judgments |
| Runtime | Scheduling, queues, cancellation and existing business deadlines, not relevance inference before Core |
| Missions | Existing granted context and Host/Core boundary, no direct Core/Storage access or authoritative commit |

The menu-only stage requires no public HTTP/MCP query route, vendor tool protocol or new task.
The later taxonomy/lifecycle stage must audit compatibility as specified in decision 12. Any
south-port change follows ADR-0028's Core review and conformance requirements rather than adapter-owned
business extensions.

### 11. Keep this independent of local-model preference and grading

Core material has the same semantics for local and API engines; menu savings apply in API-only
mode too. The owner separately requested a local-first switch, API-only when off, and no local
quality grading, score-based routing or local/API parallel comparisons. This ADR reintroduces
none of them and does not turn retrieval relevance into model grading.

Do not add an artificial API response timeout; explicit business deadlines, budgets, cancellation
and final authority checks still apply. Continuation count/byte limits bound business work,
not API response duration.

### 12. Roll out in stages

The proposal contains separate deployable parts. Publishing this revision accepts none of them
implicitly. In particular, #1767 remains the already scoped Commander menu work, not an instruction
to expand its assignee's implementation into a taxonomy/storage migration.

1. **Commander Entry menu and Core prefetch (Stage A/#1767):** render exactly the four fields
   `id`, `category = Entry.category`, `app`, `preview`; preserve legacy fine categories such as
   `goal` and the current Commander interpretation. No act rows, act lifecycle fields or two-kind
   classifier change belongs here. Implement Entry-ID search/lookup, one business ask, coverage,
   labels, version checks and session isolation. Keep the old representation only for development
   rollback, not as another local-participation control.
2. **Bounded NeedMore:** after acceptance and the ADR-0026 references, answer shape and prompt
   spec are aligned, permit one continuation. Do not substitute a shape repair beforehand.
3. **Jurisdiction/intake:** prove full-read and implicit-redirect guards before menu adoption.
   Keep gate's existing slice and extract's no-surface boundary; evaluate other tasks separately.
4. **Fact/act and lifecycle:** after acceptance, align the Core schema, Commander answer/prompt
   specs, typed retrieval and persistence/recovery. This stage changes menu `category` to only
   `fact|act`, maps legacy declarative Entries to fact, adds act rows/status/result, and upgrades
   Entry-only references to typed fact/act references under a new layout version. Preserve Entry
   IDs, provenance, confidence,
   handles, existing links and history. Keep compatible legacy category metadata where consumers
   need it; do not replace the category registry and drop old entries. Audit north memory/event
   contracts and plugin compatibility explicitly; a breaking public change requires the existing
   version/CHANGELOG process. Derive legacy work outcomes only from sufficient evidence; an old
   `answered`/`settled` record cannot be bulk-migrated to `acted/succeed`. Unresolved old work stays
   unresolved with its legacy references. No unreviewed database layout or public endpoint is
   introduced by this ADR publication.

Implementation files, parameter experiments, migrations and detailed tests belong in the
implementation specs. Link implementation work to #1403 without closing that whole discussion
merely because Stage A is done; #1767's current scope remains unchanged.

### 13. An act closes on its outcome, not on command delivery

The Core owns one authoritative business act record. Missions may cache committed state and report
execution evidence, never write a second authoritative act lifecycle. An act can bind multiple
commands, technical work records, plans and Mission tasks; none of those identities is its ID.
The lifecycle is:

```mermaid
stateDiagram-v2
    [*] --> ongoing: Core commits authorized work
    ongoing --> ongoing: send / accept / progress / partial completion
    ongoing --> acted: Core verifies completion or final failure
    acted --> [*]
```

| `status` | `result` | Meaning |
|---|---|---|
| `ongoing` | `null` | Accepted work remains open, including while waiting for approval, delivery, execution, evidence or reconciliation |
| `acted` | `succeed` | All required completion criteria of this act are actually satisfied and Core has committed the supporting evidence |
| `acted` | `fail` | Core has committed confirmed send failure, execution failure, or another explicit terminal reason such as cancellation/deadline |

No other combination is valid. Use exactly `ongoing`, `acted`, `succeed`, `fail`. `acted` alone
means closed, not successful. At dispatch, commit the act/binding before permitting its effects
through the existing delivery mechanism. This adds no claim of exactly-once physical execution;
retain idempotency and restart reconciliation.

Act details must retain the actual ID and revision, parent/occurrence bindings if any, work
description, **completion criteria fixed before dispatch**, authority/provenance, current status
and result, command/dispatch/attempt references, evidence references, terminal reason and
`failure_stage: null | send | execute`. **Status, result, failure_stage, reason, evidence and
revision are committed atomically as one validated transition**; a crash exposes either the old
complete state or the new complete state, never a mixed pair. Changing the requested outcome requires an authorized revision, never an executor
weakening its criteria to declare success. A proposed schema must encode these invariants before
implementation; the field list is not a new public API or a chosen storage key. `failure_stage`
is `null` for ongoing/succeed, `send` or `execute` for the corresponding confirmed failure,
and `null` for other terminal reasons without a proven send/execution failure.

Act progress is not belief confidence. Neither memory trimming, omission from a menu nor a
confidence change closes an act or deletes the authority/evidence needed to reconcile open work.

- **Confirmed send failure:** `acted/fail`, stage `send`. The work instruction is definitively
  rejected/not delivered and there is no unresolved possibility of it being accepted. A transient
  retry before any final send outcome is known is not a hidden failed-then-successful act.
- **Confirmed execution failure:** `acted/fail`, stage `execute`, even if transport and command
  acceptance succeeded. A proven failure of a required part closes that act when its declared
  policy has no authorized recovery path. Preserve partial effects and their evidence.
- **Successful delivery/processing:** an ACK, `SubmitReceipt` recorded/committed status, opened
  PR, or completed subordinate command leaves the encompassing act `ongoing`. It may prove one
  criterion, not every criterion. A trustworthy atomic tool result may immediately prove all
  criteria of a small act; no redundant second callback or model judge is required.
- **Completion evidence:** validate the reporting source, exact act revision, command/attempt,
  owner epoch and resource identity/version as applicable. Core reconciles new evidence-bearing
  facts through the existing ingestion/review path, then rechecks criteria and permissions at
  commit. An executor's bare "done" is not sufficient. Mechanical checks use Core rules; any
  judgment that needs a model stays behind the existing `ask`/review boundary. This is not local
  answer scoring and adds no mandatory extra paid judging call.
- **Ambiguity:** timeout, missing ACK or disconnected API is not proof that a command was not
  executed. Keep `ongoing` with a reconciliation reason, use stable delivery/attempt identities
  and query existing evidence before resending. If an explicit business deadline itself closes
  the act, use `acted/fail`, reason `deadline_exceeded`, stage `null` unless a send/execution
  failure is also proven. An artificial API timeout must not be added to force this outcome.
- **Retries and composite work:** preserve a terminal failed act; recovery is a separately linked
  child/successor act or an already authorized ongoing parent workflow, not an unrecorded flip
  from fail to succeed. Failed child work can coexist with an ongoing parent whose criteria and
  recovery policy permit another child. Parent success concerns the required final outcome, not
  whether every historical attempt succeeded. A failed required branch without such recovery
  makes the parent fail. Do not keep a directly failed atomic act ongoing just to hide its error.
- **Cancellation and stopping:** for an open act with no already proven send/execution failure,
  cancellation can close business work as `acted/fail`, reason `cancelled`, stage `null`. If such
  a failure is already proven at closure, retain its failure reason and `send`/`execute` stage
  and audit the cancellation separately. The first successful terminal commit wins; later
  cancellation does not rewrite an already failed/successful act. Concurrent requests use the
  expected revision/CAS and reconcile with that committed result. This does not prove execution stopped. Preserve ADR-0044's
  pause/revoke/stop reconciliation, ownership and conflict locks until termination is confirmed.
  The same applies when a failed composite act has other effects in flight. A separate "stop the
  task" act succeeds only when the required stop confirmation exists, not when stop is requested.
- **Repeated/late reports:** deduplicate evidence and reject wrong-kind, wrong-revision,
  wrong-attempt or wrong-owner transitions. Ordinary callbacks cannot reopen a terminal act or
  overwrite a newer attempt. If contradictory evidence requires correcting an earlier terminal
  judgment, use an explicit audited Core correction retaining the original result/evidence; do
  not silently resurrect it or discard the late evidence from the factual record.

Existing technical states remain separate:

| Record/result | What it can establish | What it cannot establish by itself |
|---|---|---|
| Delivery ACK / Mission submission receipt | Delivery or acceptance at its declared boundary | Agent processing, external effect or whole-act success |
| `command.outcome` (`executed`, `rejected`, `modified`, `expired`, `failed`, `dismissed`) | That command's reported execution result, after verification | Completion of a broader multi-command/recurring act |
| `WorkRecord` (`open`, `answered`, `silent`, `settled`) | Per-command response/bookkeeping state | The new act result; `answered` is not inherently successful |
| MissionTask (`running`, `waiting`, `paused`, `completed`, `failed`, etc.) | Its technical execution lifecycle under ADR-0044 | Authority to close the Core business act or claim stopped execution from an ACK |

An explicit rejection/dismissal/expiry is evaluated against this act's declared criteria and
failure policy; a user declining required execution does not become success merely because
an approval dialog was successfully shown. An act whose sole purpose is obtaining an answer
can complete once that actual answer is obtained. Model/provider availability before any act
has been committed retains existing pending-event semantics; do not fabricate a failed act for
an unconsumed event.

### 14. Recurring work has an ongoing parent and identified occurrences

"Send a report every Monday" is one standing act plus one child act per due occurrence, with a
stable `(parent act, schedule revision, occurrence)` binding for deduplication. While the schedule
is active, the parent stays `ongoing/null`. A child's actual report completion becomes
`acted/succeed`; a confirmed send/execution failure becomes `acted/fail`. Finishing this Monday's
report does not finish future Mondays. An unbounded parent does not succeed merely because its
schedule was installed. A finite schedule closes only under its declared end/completion criteria.
The authorized failure policy defines whether an occurrence failure ends the parent or permits
later/recovery occurrences; cancellation closes the parent with the explicit reason above.

Core commits the schedule and authority; Runtime fires committed timers. Existing Plan steps
remain `effect` (preapproved command when due) or `review` (wake Commander to decide). A fixed
approved effect can materialize its identified child without a new LLM decision on each firing;
a review step still calls Commander. Missions executes delegated work within the committed scope;
its continuing watch is not an independent cron or authority to invent the next week's action.
Disabling/cancelling a schedule prevents new occurrence authorization and reconciles in-flight
work under ADR-0044. Neither a recurring schedule nor this lifecycle bypasses send confirmation.

## Example: Can the dinner move to Saturday?

This synthetic example abbreviates real IDs as E101, etc.; production uses existing entry IDs,
not row numbers. The model sees:

| ID | category | app | preview |
|---|---|---|---|
| E101 | fact | `["calendar", "mail"]` | Arrangements for this Friday's project dinner |
| E102 | fact | `["chat"]` | Alex's availability this week |
| E103 | fact | `["mail"]` | The restaurant's change notice for the dinner |
| E104 | fact | `["notes"]` | Required revisions to thesis chapter three |
| E105 | fact | `["calendar"]` | Next week's dental appointment |

E101 demonstrates ADR-0046: both Calendar and Mail have handles for the same dinner. Neither
app is silently chosen as primary. An entry with no `source_app` or handles would instead have
`"app": []`, with its sensitivity still derived from its actual provenance.

The owner asks: "Can the dinner move to Saturday?" Core searches the dinner's real references,
participant associations and existing links and selects:

```json
[{"category":"fact","id":"E101"}, {"category":"fact","id":"E102"}, {"category":"fact","id":"E103"}]
```

`lookup_surface(refs, same_view)` reads exactly those fact details:

| ID | Complete content relevant to this example |
|---|---|
| E101 | Friday at 18:00, six attendees including Alex; both Calendar and Mail handles |
| E102 | Alex cannot attend at any time on Saturday, but can on Sunday evening |
| E103 | The restaurant cancelled Friday's room; Saturday has space but is not booked |

This table explains the content to the reader; actual details keep the complete permitted
surface renderer, not a second model summary. All are read from one consistent view. With them
prefetched, one Commander business ask can answer:

> The restaurant has space on Saturday, but Alex cannot attend. Confirm a different time or an
> attendee change before proceeding.

If E102 was not prefetched, its preview does not prove Saturday works. Once the continuation
proposal is accepted and implemented, Commander can request E102 and decide after reading it.
E104/E105 contribute only short menu rows, not their bodies. Savings come from omitting those
unrelated bodies, not from a claimed fixed token or cost ratio; the menu itself remains labelled.

## Example: Publish the ADR to main

A committed act says "Publish this reviewed ADR revision to main"; its required outcome names
the target repository/branch and expected document revision. These are illustrative business
criteria, not a new GitHub-specific Core module.

| Observation | Parent act state |
|---|---|
| Send accepted; branch pushed | `ongoing/null` |
| PR opened; create-PR command succeeded | `ongoing/null` |
| CI/review green but PR still open | `ongoing/null` |
| Trusted merge event plus readback proves the required revision is on main | `acted/succeed` |
| Command definitively could not be sent | `acted/fail`, stage `send` |
| Execution failed and this act has no authorized recovery path | `acted/fail`, stage `execute` |
| Send timed out, remote acceptance unknown | `ongoing/null`, reconcile before retry |

The failed create-PR act, if separately represented, remains failed even when a linked recovery
act later succeeds. An authorized broader publication workflow may remain ongoing through that
recovery. Similarly, a weekly report parent stays ongoing while its first occurrence is succeed
and a later failed occurrence is recorded according to the parent's declared failure policy.

## Consequences

- Unrelated bodies need not recur in every ask, potentially lowering paid input and local context
  pressure. Measure against current slices; historical ninefold character reduction is not a
  promised present-day cost result.
- Entries remain complete. Menu-only Stage A needs no database schema migration, memory reimport,
  second summary truth store or vector service. The later fact/act lifecycle requires an explicit
  compatible persistence/contract migration; this ADR does not claim that part is schema-free.
- Command acceptance and whole-work success become separately inspectable. Core owns additional
  act/evidence dependencies; retrieving an act must not duplicate every bound fact body by default.
- Recall becomes a correctness concern: test late negations, distinct people with the same name,
  corrections/conflicts, holders and open work, while retaining positive actions when justified.
- NeedMore adds bounded calls and delay. Total usage includes details, repairs, technical fallback,
  stale retries and cached session history. Conservative set checks may increase retries under
  frequent changes; measure rather than bypass them.
- Full-read coverage proves that explicit material was supplied, not that every relevant fact was
  found or that an action was authorized.
- Rollback restores the old input projection and isolates incompatible sessions, without deleting
  authoritative memory or uninstalling a local model.

## Alternatives considered

| Alternative | Assessment |
|---|---|
| Only lower the 32K/6K full-text allowance | Existing slicing remains useful but does not provide the menu/ID-lookup contract |
| Send all entry bodies and rely on cache | Cached reads still cost and consume context |
| Replace Entries with model-generated summaries | Adds generation cost and factual-loss risk to authoritative memory |
| Ask a model to choose a menu on every event | Adds a serial paid call; prefer Core prefetch with continuation only as fallback |
| Let HyperAgent select or discard memories | Crosses ADR-0028's context-selection boundary |
| Treat index snippets as authoritative details | Can be stale or omit negation, permissions and provenance |
| Require vectors and embeddings first | Not needed initially; later search improvements must preserve the same scope/ID contract |

## Verification

Default checks use fake Agent/Storage/Clock. They do not grade local answers by running a
parallel API/local production comparison.

| Case | Required evidence |
|---|---|
| Compact menu | Four fact fields and two required act lifecycle fields, deterministic previews, stable real IDs; no unselected bodies in hidden blocks or initial history |
| Stage boundary | Stage A retains Entry.category and has no act fields; stage 4 introduces fact/act category, typed references and act rows with session isolation; #1767 is not silently expanded |
| Shared menu bound | Facts and acts share total/shown/menu_incomplete, stable order and one allowance; forbidden rows/associations do not leak through counts; required-row overflow is explicit |
| Two kinds | Legacy goal/preference/constraint information is fact in the top-level view; accepted work is act; a mixed message can yield both; mentioning a goal grants no action authority |
| Several/no apps | `app` is always a sorted unique string array: facts use source_app/handles; acts use validated bound-fact/command-target associations. Retain all associated IDs; no-app is `[]`, with no inferred permission or general label |
| Exact references | Same names do not merge IDs; namespaced item IDs do not collide; missing IDs are not replaced fuzzily |
| Search vs lookup | Search returns typed IDs; lookup expands only selected IDs; candidate and expansion counts are independently bounded |
| Critical constraints | Negation beyond character 100, actual object relations, corrections and conflicts reach necessary details |
| Required material | `must` details are not cut by a soft allowance; capacity failure is explicit |
| Continuation | Stop after one continuation; mixed NeedMore/effects have no side effects; account separately for business/technical retries |
| Existing-entry writes | Check actual targets including implicit redirects; preserve deterministic fixed Core rules |
| Reference types | Waking requests, answered asks and work refs are not rejected for lacking a full Entry ID |
| Concurrent changes | Edits, changed authority and new relevant facts invalidate stale conclusions; no write transaction spans inference |
| Privacy | Correct labels cover menu, details and history; IDs grant no cross-space/internal/arbitrary-key access |
| Cache transition | New menu sessions do not inherit a full-surface base; compatible reuse and history costs remain bounded |
| Functionality | Enough information still yields appropriate positive action, not always noop/ask |
| Typed act identity | An act ID cannot read an Entry or arbitrary state key; colliding ID strings remain distinct by kind and space; unknown kinds fail closed |
| State invariants | Accept only ongoing/null, acted/succeed or acted/fail; status/result/failure_stage/reason/evidence/revision are one atomic transition; crash injection leaves the complete old or new state, never a mixed pair |
| Send and execution failure | Confirmed non-delivery is fail/send; accepted command followed by execution failure is fail/execute; partial effects remain recorded |
| Command vs act success | Push/PR/ACK/answered/settled alone cannot complete publication-to-main; verified final merge/readback can; an atomic proven task can succeed immediately |
| Ambiguous timeout | Lost ACK or API disconnect does not prove failure, success or permission to resend; reconcile with the stable attempt identity |
| Stale and repeated evidence | Duplicates are idempotent; wrong revision/attempt/epoch/source cannot close current work; terminal corrections retain the original audit |
| Retry and partial completion | Failed child stays failed; a recovery-capable parent remains ongoing; failed composite work retains stop/lock obligations for other in-flight effects |
| Cancellation/deadline | First terminal commit wins; proven failure reason/stage takes precedence over cancellation at closure; late cancellation cannot rewrite it; stop request/ACK does not release running work as stopped |
| Recurrence | Parent stays ongoing after one child's success; duplicate timer does not create duplicate work; revision/cancel blocks new occurrences; finite completion and failure policies are honored |
| Migration | Preserve old Entry IDs/handles/history/plugin interpretation; do not relabel settled as succeed; legacy ten categories are not required as top-level menu kinds |
| Whole-work cost | Compare current slicing and menu/details including cache, continuation, retries and fallback; do not invent savings when usage/prices are unavailable |

These are requirements to be verified, not claims that implementation has passed. This ADR is Proposed.

## References

- [ADR-0025: Entries and surfaces](0025-entries-and-surfaces-replace-items-and-hubs.md)
- [ADR-0026: Ingestor, Commander and ask](0026-ingestor-commander-and-ask-replace-deliberation.md)
- [ADR-0028: HyperAgent scope and failures](0028-hyperagent-scope-ports-and-failures.md)
- [ADR-0033: Labels, flow and engine clearance](0033-flow-policy-labels-clearances-engine-trust.md)
- [ADR-0044: Missions scoped routes and confirmed lifecycle](0044-missions-scoped-routes-and-confirmed-lifecycle.md)
- [ADR-0046: One entry with several apps' handles](0046-one-item-several-apps-entry-keeps-each-apps-handle.md)
- [Current prompt/cache behavior](../specs/prompt-cache.md)
- [Current Entry categories](../../src/ppma/core/surface/categories.py)
- [Commander context reads](../../src/ppma/core/commander/call.py)
- [Storage read ports](../../src/ppma/storage/ports/read.py)
