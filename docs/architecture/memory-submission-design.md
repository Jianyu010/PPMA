# Memory submission: decisions and reasoning

**Discussion record, updated 2026-11-02.** Submission v1 is now owner-accepted in
[ADR-0001](../adr/0001-memory-submission-v1.md); broader architecture is not frozen.
Earlier dated notes below preserve discussion history where explicitly superseded
by the final acceptance section. [Current contract](../specs/memory/observation-submission.md) is the source
for field names and behavior. This note preserves why; it does not duplicate a schema.

## Decisions leading to the current shape

| Decision | Reason / rejected alternative |
|---|---|
| One memory scope per instance | PPMA and DM deploy separately. Multi-consumer does not require multi-scope; no speculative space management API. |
| `submit`, with a received receipt | Describes handing over responsibility, without promising ingestion completion. A resource-oriented observations URL was less clear to the owner. |
| `event_id` and `source_id` | Existing event vocabulary; event identity survives transport retries. Text/time-window dedup can discard legitimate identical events or miss late retries. |
| No required open `type` | Without a schema/handler contract it was just mandatory descriptive content. Existing provider type names can remain inside content. |
| Optional `change_type` | Small explicit source-change vocabulary reduces guessing; does not grant direct memory write authority. Unknown producer capabilities are supported by null. |
| Optional `item_id` | Connects reports about the same source object without requiring the sender to know memory IDs. Distinct from occurrence identity. |
| Source version versus memory revision | Source ordering and committed memory state answer different questions. A locally assigned sequence cannot reconstruct unobserved source chronology. |
| Receipt persistence before acknowledgement | Process crashes must not silently lose responsibility already transferred by a success response. No model wait is required. |
| Revision advances on commits, not only reception | Asynchronous ingestion can change a surface after reception without any new input; receipt-only counters would mislabel changed state. |
| Private skeleton, public bounded origin summary | Explain where memory came from without exposing its internal provenance graph. Action explanation belongs to the action's owner. |

## Internal consequences, not implementation prescriptions

Memory's ingestion coordinator owns preprocessing, not Linkie's runtime. Otherwise
DM would need to reimplement the supposedly reusable behavior. Candidate flow:

1. Authenticate/validate and durably deduplicate by source/event identity.
2. Schedule recoverable ingestion.
3. With item identity, consult an internal `(source_id, item_id)` association index.
4. Retrieve associated memory entries and relevant linked context.
5. Apply source change/version evidence to reconciliation, using inference where needed.
6. Validate and commit memory effects with provenance and a new revision.

Suggested homes in the existing scaffold: `memory/backend/processing/` coordinates;
`data/entries/identity/` owns associations; `data/retrieval/` supplies context;
`engine/reconcile/` interprets; `data/commit/` enforces mutations. These are responsibility
assignments, not a requirement to instantiate every directory as a service/class.

Source item → memory entry is potentially many-to-many. One app record may support
several claims; several apps may report one real-world item. Item-directed retrieval
reduces irrelevant context but must not exclude needed contradictory or linked evidence.
Do not promise zero model calls, whole-surface scans, automatic coalescing or immediate
writes solely because change_type exists. Optimize deterministic cases only when their
semantics are established and tested.

Separate internal interfaces can expose prior source versions, association lookup,
read sets and commit preconditions. Those are not necessarily public API operations.
But the original source version, if used to establish source chronology, must enter
through a trusted producer/adapter input. Do not confuse its visibility with the
internal location of the code that compares it.

## What is outside memory

Product admission/noise filters, app installation/uninstallation and learned product
policy are outside memory: Proactivity decides/proposes, backend validates/adopts,
and the relevant executor (including Bridge) performs the work. Memory can maintain
its own representations, trimming and indexes. Sensitivity labels are flow policy,
not memory spaces. Source identity does not itself grant permission.

Missions listens only to Commander-controlled work/input. Host transport does not
create a second decision authority. Missions has no direct memory client/subscription;
its reports reach memory through the authorized host path.

## Explanation clarification from the current PPMA implementation

The inspected PPMA feed Why panel (`src/ppma/api/gui_assets/js/feed.js`, whyPanel)
shows recorded decision rationale and basis, not a fresh reconstruction of current
surface entries. `src/ppma/core/skeleton/explain.py` can additionally build summary
and steps from one hop of skeleton provenance. `surface/render.py` omits evidence
replicas while exposing selected source information and counts. This records the
code inspected during this discussion, not a promise of the new public contract.

Therefore distinguish: action explanation (rationale and versions actually used,
owned by Proactivity/backend) from memory origin (bounded, permission-filtered
summary supplied by memory details). An inferred claim must be described as inferred,
not falsely attributed to a single source. Source-item deletion does not equal an
owner's privacy/forgetting request. Those later APIs remain to be designed.

## Scope and deferred work

Pending original-event discoverability is tracked in
[#2219](https://github.com/Jianyu010/PPMA/issues/2219). It must not turn pending
input or intermediate reasoning into accepted surface content. Retrieval will
start from the complete permitted surface menu plus exact-ID details; general
semantic search and raw skeleton traversal are not implied.

Next scenarios settle retrieval consistency, correction/forgetting, subscriptions
and conflicting/out-of-order evidence. Retention and restore semantics cross those
scenarios; do not quietly promise permanent retry safety across a destructive reset.

## Field provenance refinement (owner clarification, 2026-11-01)

Consumer/caller means backend at the memory API; source means the originating
app/account/device. Backend owns stable ingress-event identity and durable retry
mapping. Connector owns faithful capture/normalization and its own delivery identity,
not semantic reconciliation. Memory owns durable receipt and memory commit revisions.

Connector maps explicit source vocabulary (modify/update, append/add); it does
not infer what changed from long-term history. Unknown change_type stays null.
This corrects the ambiguous earlier phrase “connector derives the change”.

The latest owner clarification separates occurrence from observation explicitly:
optional event_time means source-reported occurrence time; optional observation_time
and observation_party form an inseparable pair. At least one complete branch is
required; both are allowed. This supersedes the earlier event_time_basis design
and the temporary rule requiring event_time on every request.

If neither branch is present, an upstream layer supplies its first observation
time and identity, persisting both before forwarding. Later layers preserve them.
Memory rejects missing/incomplete attribution rather than inventing time or a party.
It assigns only event_receive_time at its own entrance and persists it with the
successful receipt. Retries do not change the original payload or receipt time.
An observer need not be the source or immediate API caller; observation_party is
provenance, never a permission grant. Clock correctness is not implied.

These refinements replace optional occurred_at and received_at names in the draft.
No implementation, source-version profile acceptance or full protocol freeze follows
from that clarification alone; the later final acceptance section records what
was subsequently settled.

## Review scope clarification (2026-11-02)

The owner rejects treating every migration or operational concern as a blocker
to the event reception contract. The review agenda is narrowed as follows:

- Sensitivity: retain the owner's intended existing behavior: a content mark,
  user-controlled processing/exposure, and propagation to derived materials.
  Do not introduce a new policy registry or classification framework without a
  concrete need. The exact machine-readable mark and its enforcement must remain
  interpretable across the boundary; placement inside content does not make it
  arbitrary prose. This records intended behavior, not a fresh equivalence audit
  of every current PPMA sensitivity mechanism.
- Delivery retries remain deduplicated by (source_id, event_id). Memory owns
  internal processing retries and recovery; a duplicate does not start another
  ingestion. Retry scheduling and worker states need not enter the submit API.
  Failure reporting requiring caller/operator action and ambiguity of historical
  acceptance after revoked retries are separate operational/error-contract topics;
  this note does not add endpoints or promise successful processing of all inputs.
- Operational authority outside Memory does not imply operational invisibility
  in Memory. Record and defer the owner's requested
  [action-status surface region](proactivity-surface-interaction.md), through a
  dedicated interaction contract rather than expanding event submission.
- HyperAgent's local execution mechanics belong inside its service/library use.
  Coordination is a deployment concern only when distinct processes actually
  share model resources or budgets; it is not an event-envelope requirement.
- Clean speculative scaffold as work progresses; do not populate or deploy
  directories merely because they exist. This clarification performs no cleanup
  or deployment and does not change AGENTS.md.

The attachment decision below settles extraction ownership and initial transport.
The source-version profile was subsequently accepted below. Dedup retention and
explicitly open wire choices remain separate acceptance decisions.

## Attachments: one request, Memory-owned extraction (2026-11-02)

The owner accepted event metadata and original attachment bytes in one submission.
JSON-only events keep their existing transport; events with files use multipart
on the same submit endpoint. The [contract's attachment section](../specs/memory/observation-submission.md#2b-attachments-in-the-same-submission)
defines the shape and distinguishes agreed direction from proposed wire details.

Reasons and trade-offs:

- Memory owns decoding/extraction and resulting provenance so DM can reuse the
  capability rather than implementing the same pipeline outside the package.
- Connectors/hosts fetch original material using their existing source access.
  Transporting bytes does not make them responsible for interpreting those bytes.
  Memory need not know Bridge manifests, app-specific URI schemes, remote source
  credentials or caller-local filesystem paths.
- One request produces one durable receipt covering the event and all files.
  Uploading files first would add public attachment identities, upload receipts,
  expiry/reuse rules and recovery between two operations before a demonstrated need.
- Multipart keeps binary files out of base64 JSON and allows separate JSON/file
  limits. Request-local part names link metadata to bytes without a persistent ID.
- Retries retransmit files. This is an explicit simplicity trade-off; a future
  upload-reference mechanism needs evidence from large-file retries or reuse.
- Receipt waits for durable bytes and recoverable work, not extraction. Internal
  staging must not expose a committed event backed by missing temporary files.
- Dedup compares event metadata and file contents independently of multipart
  encoding. The sender retains the same bytes for retries, even if the source
  resource subsequently changes. Digests remain an internal technique.
- Existing event sensitivity marks apply to files and derived material. Model
  processing still requires applicable permission; upload is not that permission.

No extraction implementation, separate upload endpoint, resource-fetch API,
raw-attachment retrieval API or full contract freeze follows from this decision.

## Source-version and initial format acceptance (2026-11-02)

The owner accepts the optional source-issued monotonic item_version profile in
the contract, including its dependence on item_id and its distinction from Memory
commit revisions. The version must not be invented from arrival order.

Initial attachment support is PDF and JPEG (.jpg/.jpeg). Keep media-type-based
descriptors extensible so later supported formats need no new submission shape.
Model capability is necessary for some extraction paths but is not the entire
format contract: Memory still owns parsing/decoding, bounded processing and the
adaptation from original bytes to its configured extractor/model.

This settles format scope, not exact upload limits or an assurance that every
PDF/JPEG can be extracted. Dedup lifetime and remaining wire details are still
proposals; the owner's request for explanations/defaults is not their acceptance.

## Final reception acceptance and simplified deduplication (2026-11-02)

The owner's subsequent response accepts the remaining proposed defaults, with an
explicit correction: Memory deduplicates by (source_id, event_id) alone. Payload
consistency is the caller's obligation. This supersedes earlier discussion of
payload equality, fingerprints, file-digest comparison and 409 identity conflicts.
Changed content under an accepted key is ignored and receives the original receipt;
it cannot update the accepted event. Caller ID mistakes will not be diagnosed by
Memory. That trade-off is deliberate, not an accidental missing check.

Receipts are retained indefinitely. Reconsider expiry only if actual disk pressure
warrants changing the observable guarantee. The key is enough to recognize a repeat;
the original receive time and receipt revision are also retained to reproduce the
already-agreed response. No full payload/hash is needed solely for dedup. Data
needed for ingestion, evidence or file extraction has its own purpose and lifetime.

A reply lost after durable commit is an expected delivery ambiguity, not a missing
database receipt. Memory may crash before replying, the connection may break, or
the caller may crash before recording the answer. A retry finds the durable record.
Ordinary internal processing failure must not erase it. Disk corruption/loss,
explicit purge and older-backup restoration are outside that normal guarantee.

The accepted defaults are recorded in the canonical specification, including
limits, existing sensitivity vocabulary, service-token source authorization,
multipart fields and receipt/error/revision representation. Processing internals
and action-surface interaction do not block this acceptance. There is no executable
implementation or conformance evidence yet.
