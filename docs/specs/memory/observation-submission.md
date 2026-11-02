# Scenario 1: memory event submission

**Status: owner-accepted submission v1 design, 2026-11-02; not implemented.**
The owner accepted the remaining defaults, with deduplication simplified to
source/event identity only and receipts retained indefinitely. This supersedes
the earlier payload-comparison/conflict proposal. No generated schema, executable
conformance suite or implementation exists. See [ADR-0001](../../adr/0001-memory-submission-v1.md).

Read [memory boundaries](../../protocols/memory-service.md) for the architectural
baseline and [design rationale](../../architecture/memory-submission-design.md)
for alternatives, internal implications and reasons behind these choices.

## 1. Operation and meaning

`POST /api/memory/v1/submit`, one event per request. Use `application/json`
without attachments; use `multipart/form-data` with one JSON event part and
binary file parts when attachments are included (section 2b).

One instance owns one isolated memory scope; there is no `space_id`. PPMA and DM
share packages, not instances/data. Multiple authorized callers may submit to the
same instance without implying multiple scopes. Authentication and source binding
remain necessary. A logical library operation would be `submit_event(event)`;
the HTTP route is its transport binding, not a requirement to expose internals.

The host selects events for submission. Memory validates authority, shape and
capacity, but has no second semantic admission/noise gate. Every accepted event
has a recoverable processing obligation. Processing may produce no surface change.
Receipt, processing completion and promotion to a surface are different states.

## 2. Envelope

| Field | Required | Meaning |
|---|---|---|
| `event_id` | Yes | Backend-assigned stable ingress-event identity, persisted before first memory submission and reused on retries. Not an ordering key. |
| `source_id` | Yes | Producer identity the authenticated host is permitted to represent. Not a credential or memory scope. |
| `content` | Yes | Nonempty JSON object describing the occurrence in text and/or structured data. |
| `event_time` | Conditional | Source-reported UTC occurrence time. May be absent when the complete observation pair is supplied. |
| `observation_time` | Conditional | UTC time an upstream party observed the event; must accompany observation_party. |
| `observation_party` | Conditional | Stable identifier of the upstream party that made that observation; must accompany observation_time. Not necessarily source_id or the immediate caller. |
| `item_id` | No | Stable object identifier local to the source. Distinct events can concern the same item. |
| `change_type` | No | `add`, `update`, `delete` or null; omission equals null. Reports a source-side change, not a memory command. |
| `item_version` | No | Source-issued item revision; only meaningful with `item_id` and the owner-agreed source-version profile below. |
| `attachments` | No | File descriptors linking this event to binary parts in the same multipart request; see section 2b. |

There is no required generic `type`. A source may preserve its descriptive event
type inside `content`. It does not select a privileged handler or authorize a
memory mutation. Known source payloads may be validated by the host without making
memory depend on Bridge manifests or PPMA's complete event/command envelope.

```json
{
  "event_id": "notification-843",
  "source_id": "eventkit",
  "item_id": "calendar-event-219",
  "change_type": "delete",
  "content": {
    "title": "Tennis on Friday",
    "description": "This calendar event was removed at the source."
  },
  "event_time": "2026-11-01T08:00:00Z"
}
```

`(source_id, item_id)` is a tuple, not a dot-concatenated string. The caller retains
its event ID and payload before first send. Relaying an unchanged upstream event
preserves its identity; aggregating source events creates a new occurrence with
recorded lineage. Reconnecting or rotating credentials does not change source identity.

Encoding profile: IDs are 1–128 case-sensitive ASCII
characters from letters, digits, `.`, `_`, `:`, `-`; UTF-8 JSON over
`application/json`; event JSON at most 1 MiB and nesting at most 32. In multipart
requests this bounds the JSON event part, not the files or total request. At most
8 files, each at most 20 MiB, with the entire multipart body including framing
at most 50 MiB. Limits reject rather than truncate input. No duplicate
object keys, unpaired surrogates, nonfinite numbers or compressed request bodies.
Integers fit ±(2^53−1); fractional numbers use finite binary64 semantics. Larger
exact numbers can be content strings. Time ends in `Z`, with at most six fractional
digits. Unknown envelope fields are rejected in this initial version; content
keys are open. Optional item/version/time fields are omitted when unknown; only
change_type admits explicit null. Responses permit additive fields.

Authentication uses a service bearer token configured at launch. Configuration
binds the authenticated caller to the source IDs it may represent; a trusted
instance backend may be authorized for all its sources. No account-management
API is introduced. A source_id string is not itself authorization.

The reserved optional content.sensitivity mark is one of general, personal,
health or financial. It applies to the event and attachments; derived material
retains the restrictions of every contributing source. Omission means unknown,
handled conservatively as requiring health, financial and personal clearance,
without asserting that the content is known to belong to all those categories.
general is not a public-sharing grant. User processing and destination-exposure
choices remain authoritative. Invalid supplied marks are validation errors.

## 2a. Field ownership and propagation

The usual Linkie path is source app → connector → backend → memory. The backend
is memory's direct caller; the originating app/account/device is the source. DM's
backend plays the same caller role without requiring Linkie connectors.

- Connector/backend binds source_id to the actual source instance, not merely
  a provider brand. Distinct accounts/devices have distinct namespaces. The
  backend propagates the authenticated source identity rather than replacing it
  with its own identity as a transport caller.
- Backend assigns event_id once to a durably recorded ingress event. It maps
  connector retries to that same record using the connector's stable upstream
  event/delivery identity. A connector without a native delivery ID must persist
  one before sending. Otherwise duplicates originate before memory can detect them.
  Faithfully preserving a suitable upstream ID is also possible; generating new
  IDs on each hop or retry is not.
- Source supplies item_id and, if available, meaningful item_version. Connector
  normalizes their representation without inventing source history; backend
  propagates them. Omit unsupported versions instead of using reception order.
- Connector only maps an explicitly declared source change to change_type:
  `modify` → `update`, `append` → `add`, for example. It does not infer add versus
  update from stored history, item existence or content. No declaration means
  null. The backend preserves this distinction; memory owns reconciliation.

### Conditional time validation and propagation

The three request fields are individually optional, with these joint constraints:

- At least one valid time branch: event_time OR (observation_time AND observation_party).
- observation_time and observation_party must always appear together, even when
  event_time is also provided. Both complete branches may be present.
- Explicit null, malformed timestamps and empty party identifiers are invalid;
  missing optional fields are omitted. An otherwise valid branch does not excuse
  an invalid supplied field. Invalid combinations return 422 invalid_event.

| event_time | observation_time | observation_party | Result |
|---|---|---|---|
| Present | Absent | Absent | Valid: reported occurrence time |
| Absent | Present | Present | Valid: attributed observation time |
| Present | Present | Present | Valid: both meanings retained |
| Absent | Absent | Absent | Reject: no time branch |
| Either | Present | Absent | Reject: incomplete observation pair |
| Either | Absent | Present | Reject: incomplete observation pair |

observation_party names the actual observer (for example connector-eventkit-1 or
linkie-backend-1), not merely a role label. It uses the ID syntax above.
It is provenance supplied under the caller's authorization, not a credential,
permission grant, replacement source_id or claim of verified clock accuracy.
Memory does not need a new observer-registration API to store this attribution.

Every upstream layer checks whether usable time attribution is present. Preserve
existing event_time and any complete observation pair. If neither branch exists,
the first observing layer supplies its observation_time and its own
observation_party, then persists the complete event before forwarding. It never
fills event_time with a guessed occurrence time. Later layers do not overwrite
the pair with their own arrival time. An incomplete/malformed supplied branch is
an explicit validation problem, not permission to silently replace it. Adding
attribution under the same event_id after ambiguous delivery is unsafe; freeze
all supplied fields for retry identity before first send.

Memory supplies none of these three request fields. It rejects a request without
valid upstream time attribution. Independently, it samples event_receive_time
when the successfully accepted request enters memory and persists it with the
receipt; acknowledgement waits for durable commit. This is not commit-completion
or model-completion time and cannot satisfy the request's time constraint.
Authorized retries with the same key return the original receipt time. Failed attempts may have
separate diagnostic arrival times but do not establish a successful receipt.

Clock skew can reverse apparent timestamp order; neither time branch establishes
source version order or exact network latency. Both can be present without a
required chronological comparison. The distinction preserves occurrence versus
observation honestly, while responsibility remains with the timestamp supplier.

## 2b. Attachments in the same submission

**Owner-agreed direction, 2026-11-02:** send event metadata and original file
bytes in one request. Memory owns extraction, including model-assisted extraction
where appropriate. Callers fetch and transport resources; DM does not reproduce
Memory's extraction pipeline. No separate upload API or upload-reference lifecycle
is introduced in this version.

The multipart request contains one part named `event` with media type
`application/json`. Its body is the usual event envelope, for example:

```json
{
  "event_id": "event-843",
  "source_id": "course-app",
  "event_time": "2026-11-02T08:00:00Z",
  "content": {"text": "The course syllabus was updated."},
  "attachments": [
    {
      "part": "syllabus",
      "filename": "syllabus.pdf",
      "media_type": "application/pdf"
    }
  ]
}
```

The request also contains a binary part named `syllabus` holding the PDF bytes.
`part` associates metadata and bytes within this request; it is not a persistent
attachment ID or a new deduplication namespace. `filename` is descriptive, never
a path Memory should open. `media_type` describes the supplied file; it does not
prove that the bytes are valid or extractable.

Multipart profile:

- Each descriptor has required `part` and `media_type`; `filename` is optional.
  Optional filename is omitted when unknown, not null. Reject unknown descriptor
  keys. Part identifiers use the ID syntax above; `event` is reserved.
- Omit attachments when there are none. When present, attachments is a nonempty
  ordered array with unique part identifiers, and the request must be multipart.
  The existing required nonempty content object still supplies event context.
- Each descriptor matches exactly one file part. Reject missing, duplicate or
  unlisted parts and duplicate event parts. Physical multipart part order is
  immaterial; descriptor array order is retained as event context, not a dedup key.
- Descriptor metadata is canonical application metadata. Transport filename or
  content-type headers, if supplied, must agree with the descriptor; they cannot
  override it. Binary bytes are sent directly, not base64 inside event JSON.
- Caller-supplied paths, remote URLs and app-specific resource references are not
  substitutes for file bytes. Ordinary links may remain descriptive content;
  they do not instruct Memory to fetch resources. Existing PPMA resource references
  must be resolved by the authorized connector/host before this submission.

The receipt covers the complete event and all attached bytes. Memory must ensure
that all bytes are durably retained before publishing the accepted event, its
attachment associations, receipt and recoverable processing obligation. No
acknowledged event may depend on an unfinished upload or a caller's temporary file.
This does not prescribe one database/filesystem transaction: staged-file handling
and cleanup of abandoned uploads are internal implementation responsibilities.
An interrupted first upload creates no accepted event; an earlier successful
attempt may still exist when a retry is interrupted.

Extraction starts asynchronously after acceptance and applicable processing
authorization. Receipt means neither successful decoding nor surface promotion.
Malformed multipart input, missing files and exceeded transport bounds are
reception failures. A structurally accepted file that later fails extraction
uses Memory's existing internal recovery/failure handling; it does not change
the original receipt.

Owner-agreed initial formats: PDF (`application/pdf`) and JPEG (`image/jpeg`,
commonly named .jpg or .jpeg). No other image formats are initially promised.
The descriptor remains a media-type string so a later release can add supported
formats without a new submission shape. Format support requires a working Memory
extraction path as well as any necessary model capability; receipt alone does not
promise extraction success. Validate declared type against the bytes; filename alone does not establish
format. Reject unsupported types or obvious type mismatches before acceptance.
Deep decoding/extraction failures discovered later follow internal failure handling.
Receipt never promises arbitrary-format support or successful extraction of every
PDF/JPEG. Memory selects the extraction path; callers need not choose a model.

The event's sensitivity mark applies to its files and extracted derivatives.
Staging bytes does not authorize exposing them to a model. No per-file sensitivity
override is introduced here. Derived material retains its source-event and file
association internally; this does not add a public raw-file retrieval operation.

On ambiguous delivery, retry the same event and file bytes. The caller must keep
a retryable copy until receipt is established; it must not refetch a mutable file
and silently replace the payload under the same event ID. Retransmission cost is
the accepted initial trade-off. Payload consistency is the caller's responsibility;
Memory deduplicates only by source/event identity and does not compare file bytes
on retries. No caller-supplied hash or persistent attachment handle is required.

## 3. Source change and version semantics

| Report | Interpretation, not automatic mutation |
|---|---|
| `add` | An item was added at the source; memory may already know it from another source. |
| `update` | The source item changed; memory may never have received its prior state. |
| `delete` | The source item was removed; not authorization to erase memory history or other sources' evidence. |
| null | No explicit classification; interpret the supplied content. |

Change type improves evidence specificity, not trust or certainty of a resulting
memory mutation. Missing item identity means matching remains contextual; a title
must not be assumed unique. Item identity enables directed lookup but does not
promise model-free processing or one source item mapping to one memory entry.

**Owner-agreed optional source-version profile (2026-11-02):** item_version is a nonnegative decimal
integer string without leading zeros except `0`, at most 39 digits. It denotes a
monotonically increasing source-issued revision within `(source_id, item_id)`;
compare numerically, not lexicographically. It requires item_id. A provider ETag
or arbitrary version string is not ordered by this profile; omit item_version if
the host cannot faithfully supply the promised sequence. Do not invent it from
arrival order. Sources that reset their counters cannot reuse the same item identity
without a separately defined generation/reset protocol.

A delayed event with an older item_version is still a distinct accepted event and
may contribute historical evidence. It must not roll back the known current source
item merely because it arrived later. A newer version does not authorize bypassing
memory validation. Equal versions on distinct event IDs are not transport duplicates;
contradictory reports at the same version must remain explicit ambiguity rather
than silently overwriting each other. Source version orders reports; it does not
mean content is a complete snapshot. Unknown or missing versions have no promised
source-order guarantee. Detailed reconciliation belongs to scenario 5.

Memory assigns its own commit revision independently. It cannot manufacture a
source version that proves chronology it never observed.

## 4. Durable acknowledgement

HTTP mapping: **202** for first receipt; **200** for an authorized repeat key.
Both mean `received`, never processed. The original receipt remains immutable.

```json
{
  "status": "received",
  "duplicate": false,
  "receipt": {
    "source_id": "eventkit",
    "event_id": "notification-843",
    "event_receive_time": "2026-11-01T08:00:02Z",
    "receipt_revision": {
      "epoch": "9b7de990-24db-4acd-a2ba-d60f551ec092",
      "sequence": "42"
    }
  }
}
```

Only acknowledge after all attachments are durably retained and the event,
attachment associations, trusted provenance, deduplication record, receipt and
recoverable pending-work marker are atomically published. A crash/restart
must not lose acknowledged work under the storage durability assumptions. Disk
loss, deliberate deletion and restoring an older backup are separate guarantees.

An authorized repeat key sets duplicate=true and returns the same receipt, even after
processing completes or fails. It does not create work or restart failed ingestion.
Provider outage can leave accepted work pending. Internal terminal failure must be
recorded explicitly; no public progress/status operation is promised here.

The skeleton stays private. Surface retrieval remains asynchronous and sees only
committed surface content. Pending original-event visibility is deferred under
[#2219](https://github.com/Jianyu010/PPMA/issues/2219); intermediate reasoning and
uncommitted derived claims remain invisible.

## 5. Deduplication

The delivery key is (source_id, event_id) in this instance's retained identity
namespace. Authenticate and authorize before disclosing a receipt. Memory treats
an existing key as a repeat regardless of changed event content, timestamps,
item/version hints, metadata or attachment bytes. It neither compares the old
payload nor overwrites it. There is no event_id_conflict response in this contract.

| Case | Result |
|---|---|
| New key, valid authorized input | Persist once; received acknowledgement |
| Existing key, authorized repeat | Original receipt; no new ingestion, overwrite or revision |
| Existing key with changed payload/files | Same duplicate result; caller violated its identity obligation; changes are ignored |
| Same content, different event IDs | Separate occurrences, even milliseconds apart |
| Concurrent submissions with the same key | One atomic acceptance wins; other authorized submissions return its receipt |
| Previously received event, authority now revoked | Denied with acceptance unknown; no prior-receipt disclosure |

Callers must retain a stable event identity and payload before first send. Memory
relies on that boundary rather than policing consistency with hashes, canonical
payload equality or retained copies solely for comparison. A new occurrence gets
a new event ID; a retry does not. A mistaken reused ID cannot update the accepted
event. Accepted fact correction or forgetting remains a separate operation.

Transport/framing, identity parsing and authorization errors can still reject a
request before a duplicate can be recognized; identity-only dedup is not an
unauthenticated or malformed-request bypass. Repeat-key resolution needs no new
processing capacity. No separate partial-body retry operation is introduced.

**Retention:** keep deduplication receipts indefinitely, with no automatic expiry.
Ordinary restart and upgrade preserve them; source IDs are not silently reassigned.
Expiry may be reconsidered if actual storage pressure warrants it, but it changes
the externally observable retry guarantee and requires an explicit contract change.
Keeping a receipt does not itself require retaining original files indefinitely.
Explicit full purge or restoring a backup predating an acceptance may erase that
knowledge: deduplication is not guaranteed across those operations. Detailed
forgetting/restore protocols remain separate work; no new purge API is introduced.

Minimal logical receipt data is the source/event key plus the original
event_receive_time and receipt_revision already returned by section 4. The latter
fields preserve the immutable response on retries; they are not comparison keys.
No payload digest or full payload is required for deduplication. Event/file data,
processing checkpoints and provenance exist for Memory's actual work, separately
from the minimal receipt bookkeeping. Physical storage need not duplicate fields.

A lost reply is distinct from a lost stored receipt: Memory may commit acceptance,
then lose the connection or crash before the caller receives the response; the
caller may also crash before saving it. The stored receipt survives and a retry
recovers it. A failure before commit leaves no acceptance; a retry may accept it.
Losing a committed receipt during ordinary processing/restart is a durability
violation, not an expected ingestion-retry outcome. Disk loss/corruption, explicit
purge or backup rollback have different recovery assumptions.

One logical acceptance does not promise one model invocation. Internal recovery
may retry work; commit/checkpoint rules prevent double-applying its memory effects.

## 6. Revision behavior

Memory revision token is `{epoch, sequence}`, scoped to this one memory
instance. Sequence is a monotonically increasing positive decimal string per
authoritative transaction, including receipt and later ingestion state changes.
Reads and duplicate delivery do not advance it. It is not an event ID/count,
source item_version, timestamp or content hash.

Receipt at 42 can coexist with the previous surface. Ingestion may change that
surface at 43. Another event's receipt can advance to 44 with no surface change.
A later revision does not prove a particular event has finished ingestion.

For a fixed permitted view and representation, different committed surface
content cannot carry the same revision. Changes to visible metadata, permissions
or expiry effects must not evade that guarantee. Different revisions may show
the same surface. Read content and revision consistently; caller scope and view
format also matter for caching. Historical-version retrieval is not promised.

Skeleton changes use the same commit sequence; no public skeleton revision API is
needed. Revisions do not correspond one-to-one to distinct skeleton contents.
Normal restart/upgrade preserves the epoch. Restore/rollback or namespace reset
that could reuse revision numbers changes it. Cross-epoch ordering and recovery
need the later lifecycle contract; do not assume old dedup records survive a restore
that predates them. Reconcile delivery state explicitly.

## 7. Errors and retry obligations

Error envelope: stable code, safe message, diagnostic request_id and
`acceptance: not_accepted | unknown`. No content, credentials or inaccessible-source existence is disclosed.
not_accepted describes this attempt, not proof that no earlier attempt committed.
Authentication/authorization denials use unknown for historical acceptance, even
if Memory internally knows a prior receipt. They create no new work. A caller
with an earlier ambiguous outcome must not erase that uncertainty based on a
later rejected attempt.

| HTTP | Code | Meaning / action |
|---|---|---|
| 400 | `invalid_json` | Malformed JSON/encoding or duplicate keys; fix request |
| 400 | `invalid_multipart` | Malformed multipart framing; fix request |
| 401 | `unauthenticated` | Supply valid credentials; retain identity; acceptance unknown |
| 403 | `submission_forbidden` | Caller lacks permission; acceptance unknown, no receipt disclosed |
| 413 | `event_too_large` | Exceeds event JSON, file, file-count or total-upload bound; do not retry unchanged |
| 415 | `unsupported_media_type` | Unsupported request/file media type; fix input |
| 422 | `invalid_event` | Invalid fields, descriptors, missing/duplicate/unlisted parts, IDs, depth or version profile |
| 429 | `capacity_exceeded` | No receipt committed; honor Retry-After |
| 503 | `storage_unavailable` | Known not committed; retry unchanged with backoff |
| 500/503 | `submission_outcome_unknown` | Could have committed; retry unchanged |

Known validation/authority/capacity rejections create no work. An authorized,
valid existing key is resolved without requiring new-work capacity, though the
transport may be independently overloaded. If storage cannot establish whether a
commit happened, use unknown rather than claim rejection. Lost responses and
unstructured proxy errors are ambiguous to the caller. Use bounded backoff/jitter;
retry does not promise progress while authority or storage remains unavailable.

## 8. Acceptance and deferred scope

The owner accepted this submission v1 design on 2026-11-02, including the optional
source-version profile, PDF/JPEG multipart input, limits, sensitivity mark,
service-token/source binding, receipt/error conventions and revision representation.
The final clarification supersedes payload comparison with identity-only dedup
and indefinite receipt retention. See ADR-0001 for alternatives and trade-offs.

This locks the submission design, not an implemented or published API. Schema
export and conformance implementation must follow the accepted behavior; any
externally observable change follows change control rather than quietly changing
the receipt, retention or identity semantics.

Internal retry algorithms, new progress/reprocessing endpoints, action-status
surface interaction, extraction implementation, full forgetting/restore workflows
and shared-model coordination retain their separately documented scope. Accepting
submission does not accept all package matrices or authorize implementation.

## 9. Eventual conformance cases

- New event acknowledges only after durable receipt, without waiting for inference.
- Lost reply plus restart plus retry returns the original receipt and creates no duplicate evidence.
- Concurrent submissions sharing a key resolve to one acceptance; later payloads never overwrite it.
- Identical text under distinct event IDs remains distinct; IDs never determine event chronology.
- Repeat keys return the original receipt even with changed content, item/version hints
  or files; Memory does not compare payloads or start another ingestion.
- JSON-only submission remains available; multipart binds exactly one event to
  all listed files, with no missing, duplicate or unlisted parts.
- A receipt survives restart with every attachment intact; interrupted uploads
  cannot create accepted events with missing bytes.
- A retry with different multipart boundaries/part order and identical logical
  event/file contents returns the original receipt; changed file bytes under the same
  key also return the original receipt and are ignored.
- Event JSON, individual files, count and total-upload limits are checked independently.
- Extraction failure after acceptance does not retract the receipt or let a
  duplicate event trigger another ingestion obligation.
- Sensitivity carries into attachments and derivatives; byte upload alone does
  not grant model exposure, and referenced URLs/paths are not fetched as files.
- Known item update/delete focuses context but does not bypass validation; unknown
  item update remains valid; source deletion never implies global forgetting.
- Older source versions cannot blindly replace known newer item state; absent or
  incompatible source versions are not guessed from receipt order.
- Validate every time-field combination in the table, plus null/malformed fields.
  Upstream fallback supplies the observation pair only when both branches are
  absent. Attribution survives forwarding and retries; memory never fabricates it
  and records an independent immutable event_receive_time.
- Explicit source change labels are normalized; missing labels never trigger
  connector-side classification or invented item versions.
- Revocation prevents receipt disclosure and processing admission; storage ambiguity
  remains explicit; retries reuse identities.
- Receipt, ingestion and duplicate delivery exhibit the specified revision behavior;
  no-change processing invents no fact and still satisfies the receipt obligation.
- No automatic dedup eviction occurs; normal restart/upgrade preserves original receipts.
- No raw skeleton, intermediate claims or uncommitted semantic results escape.

These are required future conformance cases, not executed checks or implementation evidence.
