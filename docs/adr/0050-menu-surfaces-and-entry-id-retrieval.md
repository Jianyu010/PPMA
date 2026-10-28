# ADR-0050: Menu surfaces, entry-ID search and on-demand detail lookup

- Status: Proposed
- Date: 2026-10-28
- Issues: #1887 (publish this proposal), #1403 (§6 items 3–4), #1767 (Stage A implementation; its scope is unchanged)
- Baseline: main `4910019cb0dd2422e97c0efe031b448eae428be7`, inspected on 2026-10-28.
- Proposed amendments: ADR-0025's model-facing surface representation; ADR-0026 decision 1's single Commander ask, limited to the bounded continuation below.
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

This ADR defines the model-facing projection, retrieval ownership, ID lookup, optional
continuation, consistency and permissions. It does not turn the authoritative store, the
owner's memory page or the north memory API into summaries.

## Decision

### 1. Keep complete authoritative Entries; render model-facing surfaces as menus

Existing Core rules continue to maintain each Entry's claim, data, origin, confidence, tier,
until, links, handles, holder, provenance and lifecycle. External/internal membership remains
derived by the existing rules. A menu is a projection, not a third kind of memory or a change
to whether an entry is active or believed.

When this policy is enabled, both small and large surfaces use menus. Complete content enters
separate details blocks only when selected. It must not be smuggled into another block,
attachment or initial session history after the menu has been shortened.

A row has four default fields:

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

Rows and previews are built deterministically, with no LLM summarization call. Previews are
cut by Unicode characters and rows have stable order. Versions, sensitivity and dependency
metadata stay in Core, rather than being repeated as long JSON on every row. Short challenge
or unplaced flags may be added within the menu allowance; their complete meaning is in details.
Neither a short preview nor a menu row counts as a complete read of data, links or permissions.

### 2. Search returns exact entry IDs; lookup reads those IDs without fuzzy replacement

The Core supplies two internal operations; these names describe the proposed interface:

```text
search_entries(query, allowed_view) -> EntryHit[]
lookup_entries(entry_ids, same_view) -> DetailsBundle
```

An `EntryHit` carries an entry ID, authoritative version and match reason; it may carry relevance
but not a long body. `DetailsBundle` carries selected entries' complete permitted rendering and
the actual read dependencies. A definite ID uniquely addresses a record; it does not prove
that the record is relevant or its claim true. Relevance is neither belief confidence nor a
local-model quality score.

| Reference | Resolution |
|---|---|
| Entry ID | Exact lookup within the space, task visibility and lifecycle rules |
| App item ID / handle | Resolve the actual `(app, item_id)` handle to an Entry ID first |
| Event / message ID | Use the existing event association; do not splice it into an Entry key |
| Work / command / plan ID | Resolve its existing type, bound entries and work content |
| Index key | Validate that it names an allowed Entry and recheck authoritative state |

Names, previews, hashes, vector similarity and menu positions do not create or replace entry
IDs. Two identical previews can name two entries; an edit keeps the Entry's existing ID.
Unknown, retired, out-of-scope or inconsistent IDs return an explicit unavailable result.
Lookup must not silently choose a similar entry or treat a replaced entry's ID as its successor.

Valid waking `user.request`, answered-ask and work references remain valid in their own types.
They do not need a fabricated Entry first. Complete-read checks distinguish full Entry details
from the actual event or work content already provided to the model.

### 3. Core searches and prefetches before the first ask

```mermaid
flowchart TD
    W[Commander wake] --> V[Read allowed Core view and versions]
    V --> M[Build compact menu]
    V --> S[Search references and related content]
    S --> I[Exact entry IDs]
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

Every allowed entry can produce a menu row. Show the full menu when it fits; otherwise show a
bounded window with its total, shown count and `menu_incomplete`. Search still ranges over the
entire authorized view, not just that window. An omitted row is not proof of absence.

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
  "entry_ids": ["<existing-entry-id>"]
}
```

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

Core records the IDs, versions and dependencies actually rendered in full. Menu IDs and model
claims of having read something are not proof. Clearance reduction removes the corresponding
coverage as well as the material.

### 7. Keep menu, hits and details consistent; recheck before commit

Menu rows, search hits and lookup results use the same consistent Core view. Initially, prefer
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
Commander reads only its permitted external view; jurisdiction retains its original two-surface
scope. Guessing an ID expands neither scope nor engine clearance.

HyperAgent rechecks each actual request's labels and capacity against its selected engine.
Newly read sensitive details require new labels, not the first ask's lower stamp. Existing
flow limits, limited argument reduction, plan provenance and send confirmation still apply.
Reading a detail grants no permission to disclose it or execute a tool.

### 9. Isolate old full-surface layouts from new menu sessions

Switching to menu-v1 or rolling back explicitly isolates incompatible layouts/sessions. Adding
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
| Core | Menu projection, selection, ID resolution, lookup, business continuation, read coverage, premises and permission checks |
| Pure `core.surface` | Deterministic rendering from supplied data, no I/O or other Core-module imports |
| HyperAgent | Ask transport, technical routing, shape checks/repair, engine clearance, usage and technical session management |
| Storage | Existing authoritative-state ports and rebuildable indices, not truth judgments |
| Runtime | Scheduling, queues, cancellation and existing business deadlines, not relevance inference before Core |
| Missions | Existing granted context and Host/Core boundary, no direct Core/Storage access or authoritative commit |

No public HTTP/MCP query route, vendor tool protocol or new task is required. Any later south-port
change follows ADR-0028's Core review and conformance requirements rather than adapter-owned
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

1. **Commander menu and Core prefetch:** implement search IDs, exact lookup, one business ask,
   coverage, labels, version checks and session isolation. Keep the old representation only for
   development rollback, not as another local-participation control.
2. **Bounded NeedMore:** after acceptance and the ADR-0026 references, answer shape and prompt
   spec are aligned, permit one continuation. Do not substitute a shape repair beforehand.
3. **Jurisdiction/intake:** prove full-read and implicit-redirect guards before menu adoption.
   Keep gate's existing slice and extract's no-surface boundary; evaluate other tasks separately.

Implementation files, parameter experiments, migrations and detailed tests belong in the
implementation specs. Link implementation work to #1403 without closing that whole discussion
merely because Stage A is done; #1767's current scope remains unchanged.

## Example: Can the dinner move to Saturday?

This synthetic example abbreviates real IDs as E101, etc.; production uses existing entry IDs,
not row numbers. The model sees:

| ID | category | app | preview |
|---|---|---|---|
| E101 | fact | `["calendar", "mail"]` | Arrangements for this Friday's project dinner |
| E102 | fact | `["chat"]` | Alex's availability this week |
| E103 | fact | `["mail"]` | The restaurant's change notice for the dinner |
| E104 | goal | `["notes"]` | Required revisions to thesis chapter three |
| E105 | fact | `["calendar"]` | Next week's dental appointment |

E101 demonstrates ADR-0046: both Calendar and Mail have handles for the same dinner. Neither
app is silently chosen as primary. An entry with no `source_app` or handles would instead have
`"app": []`, with its sensitivity still derived from its actual provenance.

The owner asks: "Can the dinner move to Saturday?" Core searches the dinner's real references,
participant associations and existing links and selects:

```json
["E101", "E102", "E103"]
```

`lookup_entries(["E101", "E102", "E103"], same_view)` reads exactly those details:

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

## Consequences

- Unrelated bodies need not recur in every ask, potentially lowering paid input and local context
  pressure. Measure against current slices; historical ninefold character reduction is not a
  promised present-day cost result.
- Entries remain complete. The first version needs no database schema migration, memory reimport,
  second summary truth store or vector service.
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
| Compact menu | Four default fields, deterministic previews, stable real IDs; no unselected bodies in hidden blocks or initial history |
| Several/no apps | `app` is always a sorted unique string array from source_app/handles; multi-app entries retain all IDs; no-app is `[]`, with no inferred permission or general label |
| Exact references | Same names do not merge IDs; namespaced item IDs do not collide; missing IDs are not replaced fuzzily |
| Search vs lookup | Search returns IDs; lookup expands only selected IDs; candidate and expansion counts are independently bounded |
| Critical constraints | Negation beyond character 100, actual object relations, corrections and conflicts reach necessary details |
| Required material | `must` details are not cut by a soft allowance; capacity failure is explicit |
| Continuation | Stop after one continuation; mixed NeedMore/effects have no side effects; account separately for business/technical retries |
| Existing-entry writes | Check actual targets including implicit redirects; preserve deterministic fixed Core rules |
| Reference types | Waking requests, answered asks and work refs are not rejected for lacking a full Entry ID |
| Concurrent changes | Edits, changed authority and new relevant facts invalidate stale conclusions; no write transaction spans inference |
| Privacy | Correct labels cover menu, details and history; IDs grant no cross-space/internal/arbitrary-key access |
| Cache transition | New menu sessions do not inherit a full-surface base; compatible reuse and history costs remain bounded |
| Functionality | Enough information still yields appropriate positive action, not always noop/ask |
| Whole-work cost | Compare current slicing and menu/details including cache, continuation, retries and fallback; do not invent savings when usage/prices are unavailable |

These are requirements to be verified, not claims that implementation has passed. This ADR is Proposed.

## References

- [ADR-0025: Entries and surfaces](0025-entries-and-surfaces-replace-items-and-hubs.md)
- [ADR-0026: Ingestor, Commander and ask](0026-ingestor-commander-and-ask-replace-deliberation.md)
- [ADR-0028: HyperAgent scope and failures](0028-hyperagent-scope-ports-and-failures.md)
- [ADR-0033: Labels, flow and engine clearance](0033-flow-policy-labels-clearances-engine-trust.md)
- [ADR-0046: One entry with several apps' handles](0046-one-item-several-apps-entry-keeps-each-apps-handle.md)
- [Current prompt/cache behavior](../specs/prompt-cache.md)
- [Commander context reads](../../src/ppma/core/commander/call.py)
- [Storage read ports](../../src/ppma/storage/ports/read.py)
