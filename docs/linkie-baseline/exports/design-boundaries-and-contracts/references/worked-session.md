# Worked session: extracting Memory from PPMA for Linkie and DM

## How to use this account

This reconstructs the consequential decisions and reversals in the owner's long
design discussion through 2026-11-02. It is a teaching example, not a verbatim
transcript or a current API authority. Early activity is reconstructed from the
conversation and retained design records; historical code inspections are not
newly rerun audits. Requirements and defaults here are **project-specific**.

The source project's canonical documents are `docs/specs/memory/observation-submission.md`,
`docs/adr/0001-memory-submission-v1.md`, `docs/architecture/memory-submission-design.md`,
`docs/architecture/proactivity-surface-interaction.md`, and the package protocols.
Consult current versions when working on Linkie. The portable skill does not
require access to that repository or the original conversation.

The useful pattern was not how long the session lasted. It was repeatedly asking:
what does this mean operationally, who knows it, who owns it, what happens if the
step fails, and which choice is actually accepted?

## 1. From reuse intention to bounded extraction

**Starting problem.** PPMA combined Ingestor, Commander, surfaces, skeleton,
Missions and runtime. Digital Mate needed its memory capability without importing
the whole product. One alternative was to copy/rebuild memory in DM, avoiding a
difficult extraction but accepting two evolving systems.

**Chosen direction.** Extract a reusable Memory package/service. Linkie and DM
share packages, not a deployment or database. The owner controls DM's memory work,
so compatibility with an imagined fixed DM implementation is not a constraint.
Maximally generic architecture is explicitly not the objective.

**Question that changed the design.** Which product responsibilities are hidden
inside the thing currently called Ingestor? A directory move cannot answer that.

**Transferable lesson.** Begin with the consuming workflow and sharing model.
Do not infer multi-tenancy, cross-product data sharing, or universal extensibility
from a second consumer. Preserve the option to change implementation while
specifying the behavior that consumers actually need.

## 2. Packages, processes and data ownership separated

The design explored Memory, Proactivity, Missions, Backend, Bridge/connectors and
HyperAgent. An early diagram treated too many packages as daemons. The owner
challenged why HyperAgent needed a process when callers could use a library.

The resulting direction was three default persistent processes: a Linkie host,
a Memory service and a Bridge host. HyperAgent is a library instantiated where
needed. The host assembles Backend, Proactivity and Missions management. Extra
execution children or model servers do not make the three-process default an
absolute process count.

The data plane belongs to Memory's data component and ships with its processing
capability. It does not inherently require a separate database daemon or binary.
Authoritative operational state belongs to its responsible packages; other
packages use public interfaces, not private imports or direct SQL.

**What remained unproven.** Shared versus separate physical databases, transitions
requiring atomicity, and extraction of legacy shared transactions. Package and
process diagrams alone do not decide them.

**Transferable lesson.** Draw dependency, ownership and deployment views separately
when combining them would imply false equivalence. Diagram peers must represent
the same level of entity. Choose process/database boundaries from responsibilities
and guarantees, not box counts.

## 3. The scaffold overreached

PPMA became the name of the capability grouping inside the proposed Linkie repo:
Backend, Memory, Proactivity and Missions. Connector/Bridge and HyperAgent sit at
the top level because they are reusable beyond PPMA. The showcase was explicitly
not a production migration. A redundant backend/backend level was flattened.

The user requested detailed directories. The agent over-expanded this to roughly
a thousand folders, including speculative adapters and repeated structures. It
later acknowledged that this made guesses look like settled architecture.

**Correction.** Empty directories are a discussion map, not an instruction to
instantiate every module. Keep meaningful boundaries; add depth as evidence and
real responsibilities emerge. Cleanup was agreed as future work, not demonstrated
as completed by the final submission decision.

**Transferable lesson.** Even an authorized scaffold request requires judgment.
Completeness of a tree is not completeness of a design.

## 4. Documentation became part of the architecture

The owner wanted a small, mostly static AGENTS.md and dynamic detail elsewhere.
An initial README/menu/updates scheme at every level was challenged as unnecessary
navigation. The settled convention used README itself as the menu, flat topical
protocols/lessons until categories were justified, a concise protected AGENTS.md,
and unified history with per-change entries.

The agent also inspected existing PPMA import rules rather than assuming there
were none. Passing import checks preserved useful boundaries, but did not stop
Ingestor/Commander coupling inside the old Core boundary. Those checks were evidence
about their configured scope, not proof of independent packaging or runtime authority.

**Transferable lesson.** Preserve useful established constraints; identify exactly
what they fail to express for the new design. A new organization should reduce
context/navigation cost and make acceptance state discoverable.

## 5. Start with submission, not the whole memory API

Consumer operations were separated into scenarios: submission; menu/detail
retrieval; correction/forgetting; change subscriptions/reconnect; and reconciliation.
The owner chose to finish submission first. Missions would receive
Commander-controlled work/context rather than become a direct Memory consumer.

The initial route `/v1/spaces/{space_id}/observations` drew two objections:
the name obscured the action, and spaces were being confused with sensitivity
categories such as health or finance.

**Decision.** One memory scope per instance; no speculative space API. The direct
caller is Linkie or DM Backend. The operation is `POST /api/memory/v1/submit`.
Its response means durably received, not already processed. HTTP naming followed
the operation's meaning rather than deciding the domain model.

**Transferable lesson.** A URL is the last expression of a responsibility, not its
definition. Separate privacy labels, scopes and tenancy before adding path parameters.

## 6. Names exposed missing semantics

The owner questioned mandatory open `type`: what does a string do if no contract
defines its behavior? A descriptive provider type can remain inside content.

The replacement optional `change_type` has a bounded vocabulary: add, update,
delete or null. The connector normalizes explicit upstream declarations; it
does not infer addition versus update from historical state. Memory interprets
the report. A source deletion is not authority to erase all memory about an item.

`(source_id, item_id)` identifies an upstream object, not an internal memory entry.
One source object may support several memory claims and several sources may
support one claim. Directed lookup can reduce context without promising model-free
mutation or a one-to-one mapping.

**Transferable lesson.** Every field needs an operational purpose and an owner.
Similar names can conceal different identities or authorities. Normalization is
not inference; a declaration is not a command.

## 7. Delivery identity was separated from object chronology

The owner asked whether Memory should assign event IDs: separate sources could
reuse values, and the receiver seemed a more reliable authority.

A failure sequence changed the discussion: if Memory assigns the only usable ID,
commits, and loses the reply, how does the sender identify the retry? Therefore
the backend persists delivery identity before first Memory submission. Connectors
also need stable upstream delivery identity so duplicates are not recreated at
the earlier hop. `source_id` namespaces event IDs and identifies an actual source
instance/account/device, not merely a vendor brand.

An event ID is not an ordering key. Optional `item_version` comes from the source
and is meaningful only with item identity. The final profile is a nonnegative
monotonic decimal integer string, at most 39 digits. Unsupported ETags or absent
source chronology are not fabricated from arrival order. Memory's commit revision
answers a different question.

**Transferable lesson.** Trace identity across the whole path and across ambiguous
delivery. Do not let the receiver invent knowledge available only to the source.

## 8. Time attribution took several corrections

The owner preferred `event_time` to `occurred_at`, and required Memory to assign
its own receive time independently. A proposed basis enum was replaced by an
explicit observation pair.

Final request rule: `event_time` OR (`observation_time` AND `observation_party`).
Both branches may be supplied; an incomplete observation pair is invalid. The
first upstream observer supplies the pair only when no usable attribution exists;
later hops preserve it. Memory fabricates neither source occurrence nor upstream
observation time. It retains its original `event_receive_time` in the receipt.

A later reviewer called observer identity redundant. Counterexample: source is
a mailbox, observer is yesterday's polling connector, caller is Backend forwarding
today after an outage. Those actors and times are not interchangeable. The reviewer
withdrew that objection.

**Transferable lesson.** Counterexamples can justify a small metadata field without
inventing a broad provenance framework. Retry payloads must not get fresh timestamps
merely because they are resent. These exact names/rules are not universal defaults.

## 9. Durable receipt and asynchronous memory were distinguished

The owner initially asked why "received" needed durability. The useful distinction
was responsibility transfer: a success response should survive ordinary crashes,
although processing may produce no new surface content.

Lost network replies and missing database receipts are different. A committed
receipt can survive while its response never reaches the caller. Ordinary ingestion
failure must not erase it. Disk loss, explicit purge and old-backup restoration
have different assumptions.

Retrieval remains asynchronous and sees committed surface content. Pending raw
input discoverability was separately deferred; it does not expose intermediate
claims or the private skeleton. A memory revision advances for authoritative
commits, including receipt and later processing. Different revisions may show
the same surface; one revision must not describe different content for the same
permitted view/representation.

**Transferable lesson.** Translate words like received, done, durable and revision
into observable promises and exclusions. Do not make a receipt imply processing
completion, or a revision imply that a particular event has finished.

## 10. Explanation and self-evolution were split by responsibility

The discussion distinguished why an action was chosen from where a memory claim
came from. Action rationale belongs to Proactivity/backend and must refer to what
was actually used at decision time. Memory can expose bounded origin summaries
without exposing its private provenance graph.

Product filters, installation/uninstallation and product-policy evolution stay
outside the reusable Memory package. Memory still owns maintenance of its own
representations, indexes and consolidation.

**Transferable lesson.** A shared term such as explain or evolve can hide several
operations with different owners. Separate them before defining endpoints.

## 11. Independent review found real omissions and overreached

The review surfaced sensitivity propagation, source authority, attachments,
processing recovery, model-resource coordination and old atomic couplings such as
work claims, active work, expiry checks and worker lifecycle.

Those findings mattered, but several conclusions needed correction:

- A supposed contradictory revision quote was a paraphrase, not present in the
  current spec. A separate surface counter was an optimization, not a proven fix.
- Requiring one shared host database was not established by finding old shared
  transactions. First determine the owners and transitions that need ordering.
- Current async build/validation runs before the SQLite write and is protected
  through expected-version conditional commit; it is not all inside the transaction.
- Check revision, then release still allows a write between the two. Staging a
  pending action does not by itself prove strict serializability.
- JCS/payload comparison and uniform null rules were not mandatory remedies.
- Shared configuration alone does not coordinate model draining, preemption or
  spending limits; those matter when resources are actually shared.

The owner authorized direct CUA conversation with the other agent. One new exchange,
after earlier relayed reviews, produced agreement on an amendment agenda. The agent
overstated this as final agreement; the owner challenged it. It was corrected to
agreement on needed amendments, not fully resolved mechanisms.

**Transferable lesson.** Verify both findings and fixes. Count neither citations nor
review rounds as proof. Preserve the distinction between an agenda, a solution,
owner acceptance and implementation evidence.

## 12. The owner restored scope and action visibility

The owner rejected unnecessary expansion of the submission discussion:

- Keep the simple sensitivity-mark approach and existing user-controlled processing
  and exposure semantics, rather than invent a policy registry without evidence.
- Memory's internal processing retries do not need new submit operations.
- HyperAgent's internal mechanics are not event-envelope fields; cross-process
  resource sharing is a separate deployment concern.

The owner also corrected a false dichotomy: Proactivity can own operational state
while Memory exposes a dedicated action-status region. Commander and other readers
need to see work already underway. This was recorded as a deferred Proactivity–surface
interaction contract. Visibility helps avoid repeated work but cannot alone prevent
two concurrent readers from both starting it.

**Transferable lesson.** Deferring the mechanism is legitimate when the responsibility
and dependency are recorded. Authoritative ownership does not imply exclusive
visibility. A concern is not a submission blocker merely because it affects Memory.

## 13. Attachments closed a real consumer-boundary gap

The owner chose Memory-owned extraction so DM would not duplicate it. The alternatives
were event-plus-files in one request or upload files first and reference their IDs.

**Decision.** Keep JSON-only submission. Use multipart on the same endpoint for an
event JSON part plus named binary parts. Names connect bytes to descriptors within
the request, not persistent attachment identities. Callers fetch original bytes;
Memory extracts them. Local paths and app-specific resource URLs are not portable
substitutes for bytes.

One durable receipt covers event and files; extraction remains asynchronous.
Staging must not publish an accepted event whose files are missing. Initial support
is PDF/JPEG, with extensible media-type descriptors. Accepted initial limits were
1 MiB JSON, 8 files, 20 MiB per file and 50 MiB total multipart body. These are
chosen project bounds, not measured universal model limits.

The simplicity cost is retransmission on retry. Upload-first lifecycle, expiry,
reuse and public file IDs remain unjustified until a real use case warrants them.

**Transferable lesson.** Distinguish obtaining bytes from interpreting them. Choose
the smallest protocol that transfers the actual responsibility completely.

## 14. The final dedup reversal clarified the boundary

The earlier proposal compared normalized payloads and file bytes, storing fingerprints
and returning 409 for different contents under the same key. It was defensible as
error detection, but it was not the owner's preferred responsibility split.

The owner explicitly chose identity-only dedup: callers preserve payload consistency;
Memory only recognizes `(source_id, event_id)`. An authorized repeated key returns
the original receipt, even with changed content, and never overwrites or re-ingests.
Accidental ID reuse silently suppresses changed content: a deliberate trade-off
that must be stated, not hidden by claiming all errors are detected.

Receipts remain indefinitely, with no expiry until actual storage pressure justifies
a contract change. The minimal logical receipt contains the key and original receive
time/revision already in its response. Full event/file storage serves processing
and provenance, not dedup comparison. Normal restart is covered; erased history
after purge/old restore is not.

**Transferable lesson.** More validation is not automatically a better contract.
When responsibility allocation changes, remove obsolete error codes, examples,
tests and normative text. Do not leave incompatible versions in current docs.

## 15. The precise finale

The owner accepted remaining defaults: service-token source binding, sensitivity
vocabulary and conservative missing-mark behavior, wire limits, optional-source-version
profile, receipt/error handling, times, revisions and multipart rules. ADR-0001
records submission v1 as accepted. Canonical spec, rationale, current status and
menus were aligned; stale proposal-only navigation was corrected in a final pass.

This is **design acceptance only**. No Memory service, schemas, SDK, runtime tests
or independently installable release was delivered by this discussion. Retrieval,
forgetting, subscriptions, action-status interaction, migration and shared-resource
coordination remain separate work. Future implementation may expose a real ambiguity;
that calls for an explicit clarification, not pretending the design was verified.

## What to imitate and what not to copy

Imitate the chain of consumer need, ownership, alternatives, failure sequence,
explicit decision and maintained evidence. Imitate the owner's willingness to
challenge elegant but unsupported abstractions and the agent's duty to correct itself.

Do not copy the exact process count, route, retention policy, formats, numeric limits,
metadata names or documentation layout into another product without its requirements.
Do not reproduce the initial over-scaffolding, repeatedly reopen settled choices,
or make every internal failure mechanism a mandatory public API.
