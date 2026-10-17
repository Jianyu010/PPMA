# ADR-0034: Bridge host, connectors and the App SDK

- Status: Proposed
- Date: 2026-10-17
- Tracking: #391 step 1; #137; #290; #177

## Context

Native pairing (#379) runs inside PPMA and knows no third-party credentials. Existing
apps need a connector to speak the same north contract. Sharing the suite's transport
and executor avoids two implementations of policy, expiry and outcomes. Hosting OAuth
inside PPMA would expose third-party credentials to the process that runs model agents.

## Decision

The bridge epic owns connector lifecycle; each app adapter is an independently installed package beside `bridge/`. The generic host discovers installed entry points and contains no Google or domain-specific implementation. A connector depends on the north contract and shared App SDK, never PPMA or another connector. Provider-specific credentials are scoped to one connector/account.

1. **One local host.** `ppma-bridge serve` runs on loopback in its own process, in the
   `bridge/` package of this repository. PPMA's owner-only, same-origin `/_local/apps*`
   routes proxy to its authenticated management API. The proxy forwards only explicit
   routes and sanitized response shapes, never arbitrary upstream URLs or OAuth tokens.
   Native pairing may remain in-process during migration, but the process split and an
   import-linter rule forbidding `ppma` from importing `ppma_bridge` must land before
   the vault. The reciprocal prohibition already holds: Bridge imports `ppma_contracts`,
   never PPMA implementation modules. Generic launch supervision belongs in this repo.
2. **App-side duties, one library.** The App SDK lives in `bridge/`: the contract HTTP/SSE
   client, native pairing, durable outbox, execution policy, at-most-once executor and
   outcomes/expiry handling. Native apps and connectors use that same code. Connectors
   adapt one upstream's facts and tools; domain computations use only that app's data.
   The suite retains app adapters and scenario resources, not a second SDK. This amends
   ADR-0001/0012's repository arrangement; app independence and ADR-0013 still hold.
3. **Credentials and ownership.** The Bridge owns discovery, link metadata, sync cursors
   and an encrypted vault, outside PPMA's data directory. It holds one PPMA app token per
   connector (ADR-0030), not a token authorized for all apps. Owner authorization is used
   transiently for manifest registration and token mint/revoke, never retained by a
   connector. Third-party credentials, refresh and OAuth callbacks terminate at Bridge;
   they never enter PPMA, its proxy payloads, event ledger or agent environments. PPMA
   owns committed manifests, credential hashes and observations, not the vault.
4. **Two independent liveness observations.** PPMA observes authenticated stream presence
   per `(space, app)`; loss of the last stream beyond a grace period records a PPMA-origin
   event identifying the app. Reconnect records recovery; repeated probes do not create
   repeated transitions. Connectors independently post `app.status {state: ok | degraded
   | disconnected, reason, since}` for upstream token, rate-limit or sync failures. A live
   stream does not erase a degraded upstream observation. Both use the existing ingress
   and Core commit path, with source provenance preserved. The GUI reads PPMA's observed
   view; it does not perform a separate health probe to infer sensor availability.
5. **Public versus local.** Manifests, app tokens, events, commands, outcomes, `app.status`
   and their validation belong to the versioned north contract; the additive status type
   gets the minor release required by #391. Discovery records, pairing protocol, link
   cards, host configuration and `/_local/apps*` are local management APIs, not north
   contract additions. Pairing declares its protocol and package contract version;
   compatibility is checked centrally, not by duplicated version literals. The initial
   space remains `me`, behind one default constant. Bridge never gains a memory-write
   API: facts and outcomes enter `POST /v0/spaces/{space}/messages`; Core alone commits.

## Consequences

The host adds process supervision and an authenticated loopback hop. Startup and shutdown
must not affect unrelated processes. Offline HTTP conformance covers linking, liveness and
unlinking for a native app and a fake connector. The shared executor and fake Calendar
upstream cover restart dedupe, stable event identities and correlation of write echoes to
outcomes. Real Calendar and read-only Gmail acceptance needs explicitly authorized test
accounts (#177); fake tests do not satisfy it. Shared inbox (#286), connector distribution
and user-facing connector distribution remain separate; real personal data waits for flow policy.
