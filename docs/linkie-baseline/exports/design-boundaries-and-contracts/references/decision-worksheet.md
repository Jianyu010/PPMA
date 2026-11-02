# Decision worksheet

Use the relevant sections as working notes, not a questionnaire to dump on the user.
Do not create empty docs just to satisfy this outline. A small decision can take
one paragraph; a cross-service contract normally needs explicit tables and timelines.

## 1. Establish purpose and scope

Write a brief scope statement:

> Consumer ___ needs to perform ___ using package/service ___. The acceptance
> unit is ___. We are deciding ___ and deliberately deferring ___. Existing
> constraints ___ are accepted; assumptions ___ still need evidence.

Identify direct caller, upstream source, state owner, operator and downstream reader.
They need not be the same actor. Trace one actual path from input to externally
observable result, including who authorizes each transition.

When no actual example was supplied, offer a labelled illustrative scenario and
identify what it assumes. Do not infer a new operation from your own example:
"submit a note" does not alone require an indexing-status endpoint, semantic search,
or a task dashboard. Propose such additions only against a stated consumer need;
otherwise defer them without expanding the acceptance unit.

For extraction/refactoring, inspect a representative production path, not just
directory names. Look for hidden reads/writes, callbacks, vendor imports, shared
transactions, configuration, recovery and policy dependencies. Existing behavior
is migration evidence, not a mandate to preserve every coupling.

## 2. Map boundaries on separate axes

| Axis | Question |
|---|---|
| Package | What can be installed/replaced independently? What public interfaces can it depend on? |
| Component/module | Which cohesive responsibility lives inside that package? |
| Process | Which runtime needs independent lifecycle, isolation or scaling? |
| Authority | Which owner can accept a state transition? Who may propose it? |
| Persistence | Which records must survive failure together? Does one owner need a transaction? |
| Projection | Who else needs to see a scoped representation of that state, with what freshness? |

One package does not imply one process or database. Same-process packages do not
automatically share authority. A shared database does not permit private-table access.
Private operational authority does not imply that operational status must be hidden
from other readers. Show package and deployment views separately when a single
diagram would mix levels. Group peer boxes by the same kind of entity.

Do not promise drop-in substitution merely because signatures match. Identify
observable semantics a replacement must preserve and later validate them independently.

## 3. Design the consumer operation

Start with what the caller needs to accomplish, not a REST noun or the old internal
function name. Explain the operation in one sentence and distinguish its receipt
from downstream completion or side effects.

| Field | Producer | Meaning and namespace | Required/default | Preserved by | Validator/authority | Why the consumer needs it |
|---|---|---|---|---|---|---|

Only fill real fields. Ask whether each field changes behavior, provides required
provenance, or names a meaningful entity. A mandatory free string without defined
semantics may be descriptive payload, not a contract discriminator.

Separate public request/response fields from internal bookkeeping. A column or
stored digest is not automatically part of the receipt schema. When preserving
compatibility, identify the actual exposed fields; do not invent a public field
to justify retaining an obsolete implementation detail.

Keep these distinctions explicit where relevant:

- Caller identity, originating source, and observer identity.
- Delivery identity, source-object identity and source-object version.
- Producer occurrence time, observed time and service receipt time.
- Source chronology versus internal commit revision; IDs do not imply order.
- Declared change versus command authority; a hint is not automatic mutation.
- Origin, entitlement to correct a claim, and factual confidence.
- Sensitive-data classification versus access scope or tenancy.
- Durable acceptance, processing completion, derived-state publication and action execution.

Missing, null and invalid are different unless explicitly equated. Attribute
fallback metadata to whoever actually knows it. Never fabricate source chronology
from arrival order or refresh retry identity on each hop.

## 4. Assign guarantees and responsibilities

For each relevant guarantee, record:

| Observable promise | Responsible owner | Preconditions | Failure result | Consumer response | Future conformance example |
|---|---|---|---|---|---|

Consumer/provider allocation is a design choice. For idempotency, for example,
identity-only dedup and identity-plus-payload validation are different valid contracts.
Explain the trade-off, obtain acceptance, and do not silently replace one with the other.
Likewise, a caller's source ID may be unique only within a caller/source namespace;
never infer global uniqueness from a field name.

Walk selected failure timelines, rather than requesting every conceivable guarantee:

1. Request fails before acceptance: who may retry, and with which identity?
2. Service commits, reply is lost: which durable record resolves ambiguity?
3. Caller restarts after success but before saving the receipt: what is replayed?
4. Two requests race: what orders them, and what does each caller observe?
5. Background processing fails: who retains the obligation, and must anyone else act?
6. Authority changes after acceptance: deny a new attempt without inventing history.
7. Retention/purge/restore changes knowledge of old requests: what guarantee ends?

Select only relevant cases. A regular process crash is different from corrupted
storage, deliberate purge or restoration to an older state. Record exclusions
honestly without turning them into speculative implementation projects.

## 5. Check concurrency claims

Draw the sequence and place a competing write between every pair of steps.

> Read R → reason → validate R → competing commit → release action.

Revalidation catches changes before the check, not automatically after it. A
pending record does not fix this merely by being written before the check.
Specify the decision's ordering point, conditional commit/coordination behavior,
and recovery, or explicitly accept a weaker guarantee. Do not label a window
bounded unless a mechanism actually bounds it.

Similarly, two readers of "no action underway" can both start an action. A status
projection helps awareness; atomic claims, fencing or downstream idempotency solve
different coordination problems. Do not attach those mechanisms without first
establishing the needed guarantee.

## 6. Evaluate the smallest adequate alternatives

For a meaningful fork, compare two or three plausible choices:

| Choice | Satisfies which need | New responsibilities/cost | Concrete failure or limitation | Recommendation |
|---|---|---|---|---|

Example: one multipart submission versus upload-first references. Compare retry
bandwidth with a second public lifecycle, identities, expiry and recovery. Model
support alone does not define file support; parsing, permissions and resource
bounds also matter. Keep extraction implementation private when consumers only
need a durable handoff.

Use evidence to justify complexity. Do not add multi-tenancy because multiple
products share code, or add an API because an internal function exists.

## 7. Keep a compact decision ledger

| Decision | State | Evidence/reason | Accepted by | Consequence | Rejected/superseded alternative | Reopen trigger |
|---|---|---|---|---|---|---|

States: observed, required, proposed, accepted, superseded, deferred, implemented,
verified. Implementation and verification should name their evidence rather than
overloading the word accepted. A deferred item needs an owner/scenario and the
condition that would make it affect today's scope. It need not become a new issue
or external message unless that action is authorized.

For each turn, use a small conversational move:

> My recommendation is __ because __. With the alternative, this sequence __
> causes __. The trade-off is __. Existing decisions __ remain intact. The next
> choice that changes this design is __.

Adapt tone and length. Do not require a meeting, approval ceremony or a fixed
number of review rounds for routine clarification.
