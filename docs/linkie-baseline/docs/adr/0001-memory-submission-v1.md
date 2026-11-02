# ADR-0001: Memory submission v1

**Status: Accepted by the maintainer in discussion, 2026-11-02.**
This records the owner's acceptance of the proposed defaults and final correction
to identity-only deduplication. It is not agent self-approval. No implementation,
migration, deployment or package-wide architectural acceptance is authorized.

## Problem

Linkie and DM need the same independently usable Memory submission behavior,
without duplicating extraction or depending on each other's deployment. Delivery
can fail ambiguously even when Memory has already accepted responsibility.

## Decision

The [submission specification](../specs/memory/observation-submission.md) is the
canonical accepted design. It defines one scope per instance; one submit endpoint;
JSON events or multipart event-plus-file submissions; Memory-owned asynchronous
extraction; durable receipt; source/event and source/item identity; optional
producer-issued item_version; attributed times; revisions; and errors.

Initial files are PDF/JPEG. Limits are 1 MiB event JSON, 8 files, 20 MiB per file
and 50 MiB total multipart body including framing. Use the existing sensitivity
vocabulary inside content, with conservative handling of omitted marks and
propagation into derived material. Service-token configuration binds callers to
the sources they may represent. A received receipt is not extraction completion.

Deduplicate only by (source_id, event_id), indefinitely. The caller is responsible
for consistent event/file contents under an identity. An authorized existing key
returns the original receipt even if the submitted payload differs; it does not
overwrite or re-ingest. No payload hash/comparison or conflict error is required.
Minimal receipt information includes the key and original receive time/revision
already exposed by the response. Denied retries do not disclose historical
acceptance or falsely deny that an earlier attempt may have committed.

## Alternatives and reasons

- Payload equality and a 409 conflict response were previously proposed. The
  owner explicitly replaced them with a clearer responsibility boundary: caller
  owns consistent identity reuse; Memory owns atomic dedup and durable receipt.
  Accidental ID reuse will therefore suppress changed content, not diagnose it.
- Time-window dedup cannot distinguish legitimate repeated occurrences from
  retries. Automatic receipt expiry is excluded until demonstrated storage cost
  justifies an explicit change to the retry guarantee.
- Upload-first references add a second public lifecycle. One multipart operation
  is simpler initially, at the cost of retransmitting files on ambiguous delivery.
- Caller-owned extraction duplicates work across Linkie and DM. Memory owns it;
  callers still obtain original bytes using their source access.

## Compatibility and recovery

This supersedes draft payload-fingerprint/equality requirements; no deployed
Linkie implementation exists to migrate. Ordinary crash/restart and upgrade must
preserve acknowledged receipts and pending work. Lost replies are recovered by
retrying the key. Full purge, disk loss/corruption and restoring older backups
have separate recovery assumptions; no dedup guarantee spans erased history.
Content/file retention and full forgetting are not decided by indefinite receipt
retention. No new forgetting or restore API is introduced.

## Validation and change control

The canonical specification lists future conformance cases: crash/lost-reply
recovery, concurrent repeat keys, ignored changed payloads, durable file retention,
limits, permissions, time attribution and revision behavior. None has run against
an implementation. This change verifies documentation links and JSON examples
only. Future semantic changes, including expiry or reintroducing payload conflict
checks, require a superseding decision and compatibility/recovery consideration.

Internal retry mechanics, retrieval, Proactivity–surface interaction and shared
model-resource coordination remain separate design topics.
