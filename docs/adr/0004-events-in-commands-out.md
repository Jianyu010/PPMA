# ADR-0004: North contract: events in, commands out

- Status: Accepted
- Date: 2026-10-08

## Context
Apps are actuators + sensors; PPMA is the decision core and initiator. Early drafts had seven
API groups (events, blobs, query, state, surface, domain packages, jobs). Most collapsed into
events once examined: blobs are "file added" events, surface items are commands to UI tools,
command outcomes and corrections are events.

## Decision
- One message envelope for both directions with `kind: event | command`.
  Event = fact (may be ignored, dedupe-safe, broadcast). Command = intent (targeted, needs an
  outcome, execute-at-most-once, carries confidence/rationale/expiry).
- One ingestion path: all app→PPMA traffic is events on `POST /messages`. Apps never command PPMA.
- PPMA→App: one SSE stream of events + commands.
- Synchronous extras only where someone is waiting or cold-starting: `converse` (streamed chat),
  snapshot reads of memory views, job status, `explain`.
- Inside PPMA everything is an event on the ledger (an issued command is a "command issued" event).
- Domain Packages split: app vocabulary → App Manifest (contract); domain logic → PPMA-side
  domain modules (internal).
  *Domain-logic half refined by ADR-0013: domain logic lives in apps; PPMA has no domain modules.*
- Silence v0: only `expired` command outcomes and PPMA's own deadline timers. General silence
  handling is deferred.

## Consequences
- Apps need only: PUT manifest, POST messages, GET stream, plus a few reads.
- State/topology are internal; apps see rendered memory views, so memory design can evolve freely.
