# Review, acceptance and handoff

## Review findings independently

For each material finding, separate the diagnosis from its suggested fix:

1. Find the exact current document/code. Distinguish quotation from paraphrase;
   identify version/date when repository drift matters.
2. Reconstruct a concrete failure with actors, state transitions and observations.
3. Determine which agreed promise it violates. If no current promise is implicated,
   classify it as a later decision, optimization or preference.
4. Test the proposed fix against the same sequence and a competing event. A correct
   diagnosis can have an inadequate or unnecessarily coupled remedy.
5. State agree, partly agree, disagree or unverified, with reasons and the smallest
   useful correction. Name unresolved owner trade-offs rather than using consensus
   to make them disappear.

Do not infer safety from a method's location. An async validation callback might
run outside the database transaction and be protected by a later expected-version
check. Trace the actual read/build/commit path before claiming its guarantee.
Import rules prove encoded import constraints, not data authority, clean installs,
cross-process atomicity or behavioral substitution.

## Classify findings to prevent scope inflation

| Class | What to do |
|---|---|
| Current boundary promise is inconsistent or missing | Resolve before accepting that promise |
| Internal strategy can vary without affecting callers | Leave mechanism to implementation; preserve the outcome |
| Multiple deployments share a resource | Specify the coordination responsibility if the deployment requires it |
| Later consumer operation | Record under its scenario; do not block unrelated accepted operations |
| Optimization/convention | Require concrete value before adding machinery |

Examples: payload retention may be internal, but expiry of dedup knowledge changes
retry semantics. A worker backoff algorithm is internal, but indefinite silent
failure may matter if the caller was promised completion. Model orchestration is
not an event-envelope field; a shared spending cap still needs an explicit owner.

## Avoid agreement theatre

One response can resolve a clear factual disagreement. Ten responses can still
leave a design undefined. Do not count rounds as quality or deliberately prolong
discussion. Ask reviewers for remaining counterexamples and record what they
actually confirmed. Preserve dissent when it remains.

Keep three statements separate:

- Reviewers agree what needs to be discussed.
- Reviewers agree a proposed solution satisfies a stated requirement.
- An authorized owner accepts that solution for the specified scope.

None proves implementation correctness. Do not tell the user "fully agreed" when
only the amendment agenda is settled. Do not use external agent/chat access without
authorization; if no independent review ran, label the review as your own.

## Acceptance test for the design itself

Before calling an operation accepted, check whether a consumer implementer can
answer the following without reconstructing chat history:

- What operation, endpoint/transport and scope are agreed?
- Who creates each identity, timestamp and meaningful field?
- Which fields are required, optional, null, bounded or extensible?
- What does success guarantee, and what does it explicitly not guarantee?
- How do retries, duplicate keys, concurrency and ambiguous failures behave?
- Which authorization/content rules must be enforced at the boundary?
- What is the retention/restore scope of any durable promise?
- What observable behavior will eventual conformance tests exercise?
- Which exact decisions did the owner accept, and which remain elsewhere?

Do not demand design of all adjacent systems. Conversely, a critical current
decision cannot be hidden by calling it an implementation detail. If the user
requests defaults, recommend them explicitly. If the user accepts them, record
that acceptance without asking for redundant permission. Partial acceptance
must identify the part accepted; do not automatically freeze the whole API.

Freeze means changes are deliberate and governed, not that the document can never
change or that implementation will reveal no ambiguity. On later ambiguity,
explain its effect and make a scoped clarification; do not claim the accepted
design was already tested or silently change observable semantics.

## Documentation closure

Follow the repo's established homes and governance; do not install the Linkie
documentation layout into other repositories by default.

| Artifact | Purpose |
|---|---|
| Current specification/protocol | One authoritative account of current behavior |
| Decision record | Choice, alternatives, reasons, trade-offs, acceptance evidence |
| Lessons | Observed failures/successes and limits on generalization |
| Menus/status | Tell the next person which docs apply and their status |
| History | Preserve changes without overriding current behavior |

When a decision reverses, search the affected current docs, examples, error lists,
future tests and menus. Remove stale normative requirements, not merely add a
contradictory paragraph. Preserve old history with explicit supersession. Do not
mark every package accepted because one scenario was accepted. Do not edit stable
AGENTS instructions merely to publish a status change.

When an owner says "keep the receipt fields", preserve the actual public response,
not every field previously mentioned in storage prose. If the two are ambiguous,
identify that ambiguity rather than silently promoting internal bookkeeping into
an API commitment.

Check local links and anchors, structured examples, stale status labels and
consistency between requirements and proposed conformance cases. Scope checks
honestly: valid JSON does not prove a server obeys the contract. Mark APIs without
code as designed/accepted, never available, shipped or passing runtime tests.

## Compact handoff

Use this shape, adapted to the task:

> Accepted: __. Canonical spec: __; rationale: __. Reversed: __ because __.
> Caller owns __; provider owns __. Open/deferred: __, affecting __.
> Checked: __. Not implemented/verified: __. Next useful scenario: __.

For a teammate, include a meaningful entry task rather than "think for me":

> Read the applicable repo instructions and these current docs. Work through
> scenario __ with me. Start with the actors, required outcome and one concrete
> failure sequence. Offer the smallest sufficient alternatives; challenge weak
> assumptions. Preserve accepted decisions unless new evidence changes their
> guarantees. Record decisions and reasons in the established docs. Do not
> implement or declare acceptance beyond the authority I give you.
