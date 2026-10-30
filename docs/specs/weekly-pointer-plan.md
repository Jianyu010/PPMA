# #1284 — safe `latest-weekly-pass` design, report-only

## Inventory and gap matrix (2026-10-26)

| Surface | Implemented | Still missing / must not infer |
| --- | --- | --- |
| `.github/workflows/nightly.yml`, `scripts/ci_nightly.py`, `make nightly/soak/live` | Existing real nightly check/soak/live; nightly tagger (#1303) | This is **not** a full weekly scenario suite |
| `scripts/ci_cadence_actions.py`, `.github/workflows/cadence-evidence.yml` | Authenticated read-only Nightly Actions/ZIP audit and redacted report | Real successful cadence audit run; full Weekly receipts and artifact retention |
| `scripts/ci_cadence_refs.py` | Create-only immutable `weekly-YYYY-MM-DD` helper (called by `weekly-checkpoint.yml`), plus a create-only annotated `biweekly-candidate-YYYY-MM-DD` helper (called by `biweekly-candidate.yml`) carrying the canonical frozen-candidate manifest | Real tag evidence; a mutable pointer still needs an atomic expected-old-SHA primitive |
| `scripts/ci_cadence.py` | Pure Weekly/candidate/matrix decision predicates and the canonical candidate manifest | #1288 real matrix/manual receipts |
| `scripts/ci_release.py`, `.github/workflows/release-ppma.yml` | Existing #527 newest-green-nightly release PR path | Owner-approved exact frozen candidate/Thursday-Friday release binding and real failing-candidate zero-stable-tag audit |
| `scripts/ci_cadence_pointer.py` | New disconnected monotonic **read-only** pointer planner | A real server-atomic expected-old-SHA update primitive; no mutable write permitted yet |

## Why a plain GitHub REST PATCH is unsafe

GitHub REST `PATCH /git/refs/{ref}` accepts a desired SHA and `force`, but **does not
accept an expected old SHA**. Two independently running workflows can both read
pointer A, then a later completion can overwrite a newer B with an older C.
A workflow-level concurrency group reduces overlap among cooperating jobs but
is not a cross-writer, cross-token atomic compare-and-swap. A GET before and
after PATCH does not repair the window. The planner therefore **does not write**
`latest-weekly-pass` and returns BLOCKED for every proposed mutation.

Its `PASS` is only an *already-correct, no-write observation*; never interpret
it as release authorization. Callers must independently authenticate a fully
paginated tag listing **before filtering**, normalize `refs/tags/weekly-YYYY-MM-DD`
to `weekly-YYYY-MM-DD`, and pass only those checkpoint refs into the planner.
Nightly/release tags and the `latest-weekly-pass` alias must not be passed as
checkpoint entries. Exact lightweight tag SHA, candidate artifact digests, and
GitHub compare ancestry also require independent authentication. Any
missing/ambiguous value blocks.

## Next steps after #1283 owner decision

Choose and implement an atomic expected-old-SHA mechanism (for example, a
trusted serialized writer with an enforceable exclusive lease covering **all**
writers, not merely one Actions concurrency group), or explicitly replace the
mutable alias with a read-only newest-immutable-checkpoint view. Test competing
writers, lost replies, duplicate events, out-of-order completion, and process
crash recovery before enabling any pointer update. Preserve #527 and existing
`merge-gate`/Gate Queue until the owner approves the full release policy.

Run the focused offline suite with:

```sh
python3 -m pytest -q tests/ci/test_ci_cadence_pointer.py
```

This is not a claim of a real Weekly PASS or a complete `make check`.

## Candidate freeze ref (not a pointer)

The Tuesday candidate needs no mutable pointer: a date-named annotated tag is
already immutable and self-identifying. `create_biweekly_candidate` writes
`refs/tags/biweekly-candidate-YYYY-MM-DD` once (`POST /git/tags`, then one
`POST /git/refs`, never `PATCH`/`DELETE`, never an automatic retry) and stores
the canonical frozen-candidate text as the tag message, so the candidate SHA,
cutoff and all seven pinned inputs (fixtures, scenarios, dependencies, backend,
model, judge and the test specification revision) are readable from the ref
alone and a later `main` merge cannot alter them. A re-run is idempotent only
for identical bytes; a differing SHA or pin set is `BLOCKED`, as is a
lightweight tag that cannot prove any pins.

Its production caller is `.github/workflows/biweekly-candidate.yml`, which observes a completed
`cadence-evidence.yml` run and calls `scripts/ci_cadence_candidate_freeze.py`; that module
re-authenticates the Nightly and the run through the Actions API before it passes the literal
`--policy-approved` (#1283 D11). It writes nothing on a Weekly Tuesday, on a dispatch, or when
the published receipt and the API disagree. The **mutable** `latest-weekly-pass` pointer is
still disconnected: `policy_approved` is fail-closed and no atomic expected-old-SHA primitive
exists.

## Atomic GraphQL CAS adapter (not connected to a workflow)

GitHub's GraphQL `updateRefs` mutation accepts a `RefUpdate.beforeOid`
precondition and applies the update atomically. The all-zero SHA means
"the ref must not exist". This differs from REST `PATCH /git/refs`, which
does not support an expected-old-SHA condition. Official schema:
https://docs.github.com/en/graphql/reference/git#updaterefs

`scripts/ci_cadence_pointer_cas.py` now constructs the exact one-ref
`updateRefs` request, requires the existing monotonic proof planner to
accept the candidate, attempts at most one mutation, and re-reads both the
pointer and the complete immutable checkpoint namespace even for duplicate
no-write events. A newer checkpoint appearing during CAS yields BLOCKED,
not a false claim that the alias names the newest rollback point. The adapter has no HTTP transport
or production caller and **does not move `latest-weekly-pass`**.
The read callbacks now return the authenticated repository node ID **with each** pointer and checkpoint observation. The adapter rejects cross-repository reads, invalid IDs, changed pre-write snapshots, and post-write identity mismatch. Only explicit `TransportError`, `OSError`, or `HTTPException` are treated as ambiguous transport outcomes; callback signature/payload bugs and unrelated programming errors are not hidden. The production transport must implement this identity-and-error contract before wiring a writer.

A CAS race, incomplete tag listing, unproved ancestry, stale checkpoint,
missing approval, or unverifiable result is BLOCKED. A confirmed pointer
is a rollback alias only, never release authorization.

Before enabling a writer, bind the adapter to an authenticated, trusted
`weekly-checkpoint.yml` receipt, verify the repository node ID, complete
immutable checkpoint namespace and commit ancestry through GitHub, use
the workflow's `contents: write` token only in the observer, and test
the real GraphQL schema/permission against a non-release disposable ref.
Keep the current create-only checkpoint and release path unchanged until
that evidence and the full remote checks are accepted.

## Read-only alias audit consistency (2026-10-30)

The `promotion.json` alias field is **not** a server-atomic snapshot or a
promotion verdict. The observer reads the newest complete immutable Weekly
ref, samples `latest-weekly-pass` twice, then reads the newest Weekly ref
again. A rollover invalidates **both** the immutable checkpoint snapshot and
the mutable alias observation: neither can retain an old
`RECORDED_UNVERIFIED` value. An invalid ref, API failure or lost access
likewise blocks the affected observation. A pointer 404 is ambiguous between
absence and access loss, even if access recovers before the next read, so
the audit reports "not observed; unverified", never definite absence.
The audit now hashes the sorted, validated **entire** Weekly ref namespace
(name, object type, object SHA), including non-newest tags. A change to an
older checkpoint therefore blocks both observations as well. If the first
inventory fails but the second succeeds, the report records an initial-read
failure, not a fabricated rollover. Only two stable matching inventories
permit `RECORDED_UNVERIFIED`; neither proves CAS provenance or release eligibility.

The prospective GraphQL `updateRefs` writer targets a **lightweight**
`refs/tags/latest-weekly-pass` pointing directly to a commit. Annotated
aliases are outside that writer contract and remain `BLOCKED` in the
read-only audit, rather than silently dereferencing an unsupported form.
The immutable dated Weekly checkpoint may still be annotated and is
validated/dereferenced separately. No production pointer write is enabled.

## CAS confirmation namespace race guard (2026-10-30)

The disconnected GraphQL adapter now reads the complete Weekly checkpoint
namespace **twice** during post-CAS confirmation, around its final pointer
read. A new or changed checkpoint between those reads returns `BLOCKED`,
including an idempotent no-write retry. Both namespace reads must have the
same authenticated repository identity and completeness. This closes a
read-window where a newer immutable checkpoint could appear after the sole
post-CAS namespace sample while the pointer still named the old checkpoint.
These separate API reads remain observations, not a server-atomic snapshot;
they do not authorize a production pointer write or a release.
