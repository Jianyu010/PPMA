# How PPMA gets facts from apps — the information path, read from the code

- Date: 2026-10-29
- Status: Explainer (no behaviour change); describes `main` as of this date
- Scope: the route a fact takes from a real app to PPMA, and the route a command takes back

## 1. The question, and the short answer

Which side initiates? Is an app calling PPMA's API to push (the contract says apps never send
commands, so this sounds unlikely), or does PPMA pull — and if it pulls, with what mechanism, and
what must an app be able to do to be readable at all?

The code answers **both, in opposite directions, at different boundaries**:

- **Real app → connector: pull.** A connector process on the user's machine calls its upstream API
  (or reads a local store) on a timer, with an incremental cursor.
- **Connector → PPMA kernel: push.** The connector posts *facts* to the single ingestion endpoint.
- **PPMA kernel → connector: pull.** The connector holds an SSE stream open and receives commands.

The PPMA kernel never touches a real app. It has exactly one information entry: an HTTP endpoint.
Everything that "reads the filesystem" or "calls Google" happens in the connector, which is our own
process on the user's machine.

## 2. Three processes, three loops

```mermaid
flowchart LR
    App["① Real app"]
    Conn["② Connector process"]
    Kernel["③ PPMA kernel"]

    App -->|"pull: Sensor.sync()<br/>with a cursor"| Conn
    Conn -->|"push: facts only<br/>POST /messages"| Kernel
    Kernel -->|"pull: commands (SSE)<br/>GET /stream?app="| Conn
```

The loop that drives everything is `ConnectorHost._poll()`
(`bridge/src/ppma_bridge/connector_host.py:164-203`): clear the wake event, call
`await self.sensor.sync()`, set `app.status`, then wait up to the poll interval (or until a webhook
sets the wake event).

## 3. Pull: `Sensor.sync()` is the only driver

`Sensor` states its own contract: "Polling and webhooks both request this same cursor-based
synchronization." The interval is `ConnectorSpec.poll_interval`, default 30 s, bounded 1–3600 s
(`connector_specs.py:35`).

Two timing details matter:

- **Pairing gates the cadence.** An unpaired connector — or one whose command stream has dropped —
  polls every 1 s instead of the configured interval (`connector_host.py:169-170`), so a connector
  that starts before PPMA catches up quickly once it is paired.
- **Failures change the next delay, not the data.** `IncompleteSync` and generic exceptions report
  `degraded` at the normal interval; `ProxyConfigError` and `AuthorizationError` report at
  ≥30 s (`disconnected` for the latter, with the provider's own safe reason so a disabled API is
  not reported as "sign in again", #741); `ProviderError 429` backs off from 5 s, doubling to
  ≤300 s.

`_status()` (`connector_host.py:148-162`) de-duplicates: it writes `app.status` only when the
`[state, reason]` signature changes, so a healthy connector does not enqueue one event per poll.

### Upstream cursors

The connector knows what is new because the upstream tells it, not because it compares snapshots:

| Connector | Read | Increment |
|---|---|---|
| Google Calendar | Calendar REST | `syncToken`; HTTP 410 clears the cursor and re-syncs once |
| Gmail | Gmail REST | `historyId` |
| Outlook | Microsoft Graph | `calendarView` time window (no deltaLink) |
| Feishu | tenant token, chat history | polling; explicitly no inbound webhook |
| EventKit | macOS event store via PyObjC | OS permission (TCC) prompt |
| Obsidian | filesystem scan of selected vaults | "deliberately filesystem-only"; read-only by default |
| Anki | AnkiConnect JSON | `http://127.0.0.1:8765` |
| code | git reflog, file changes, GitHub polling | local scan + remote poll |

The cursor is advanced in the **same transaction** as the facts it implies
(`connectors/gcal/src/ppma_gcal/connector.py:540-590`), and the 410 reset is capped at two attempts
so an expired token can never turn into an unbounded full-sync loop.

## 4. Push: the doorbell rejects anything that is not a fact

`Doorbell.ingest` (`src/ppma/runtime/ingress/doorbell.py:80-131`) validates the whole batch, then
records it. Each check is a boundary:

| Check | Lines | Failure |
|---|---|---|
| `source.app` equals the token's app | 89-98 | 403 `forbidden` |
| no `kind: command` in the batch | 99-105 | `commands_not_accepted` |
| `message.space` equals the path's space | 106-112 | `space_mismatch` |
| per-message `check_inbound` | 114-122 | `validation` |
| dedupe on `id` (idempotent ledger append) | 124-131 | recorded as duplicate |

**A rejected batch records nothing.** That is what makes push safe: a partial batch cannot leave
half a fact behind.

Recording and reasoning are decoupled on purpose: accepted messages are routed, screened by intake
filters, and submitted fire-and-forget to a lane (`:145-153`), so the doorbell *never awaits a
model* and `POST /messages` latency is independent of inference.

## 5. Downstream: SSE is a pure ledger read

`Delivery` (`src/ppma/runtime/delivery.py`) backs `GET /stream`. Its docstring is explicit: "There
is **no separate outbox**: every issued command and projection event is already a ledger entry."
It filters to `source.app == "ppma"`, then by `target`, then keeps commands plus only standard
types whose direction is `PPMA_TO_APP` (`:70-79`). Internal records such as `converse.turn` never
reach an app.

The resume cursor is the **ledger sequence**, not the message id (`client.py:43-51`). A malformed
`Last-Event-ID` is refused with 422 rather than replaying the stream
(`app.py:280-299`, #1481/#1500).

## 6. Exactly-once is assembled from three pieces

- **Stable ids on retry.** `queue_event` mints one ULID inside the caller's transaction; the outbox
  redelivers that same id until a POST succeeds (`sdk/runtime.py:350-384`, `:795-817`). Batches are
  ≤100 and bounded by the starting sequence; one lock keeps a later batch from overtaking a retry.
- **Inbound dedupe.** The ledger is idempotent on `id` (`doorbell.py:124-142`).
- **No re-run after a crash.** `_recover()` (`sdk/runtime.py:739-793`) resolves commands left
  `started`: local effects become `failed` (the transaction rolled back), remote effects go to a
  `reconcile` hook or `failed` with an "interrupted" detail — a command is never executed twice.

The result is the contract's promise: one durable `command.outcome` per command.

## 7. A webhook is a doorbell, never a data path

`POST /_upstream/changed` (`connector_host.py:87-95`) does three things: compare
`X-Goog-Channel-Token` to the webhook key with `hmac.compare_digest`, `self.wake.set()`, return 202.
It never parses the notification body. The comment states the rule:

> A webhook is only a doorbell. Pull and authenticate the data from upstream; never turn an HTTP
> notification body into a fact about the user.

So a provider *can* ring the bell, but the bell only wakes the next pull. The data still has to be
fetched and authenticated by the connector.

## 8. What an app must be able to do

| Level | Requirement | Where it applies |
|---|---|---|
| Required | A data source a connector can read as a client, plus explicit user authorisation | every connector |
| Preferred | HTTP API with an incremental cursor (`syncToken`, `historyId`, `since`) | Google Calendar, Gmail |
| Degraded | API without a cursor — windowed polling plus de-duplication | Outlook, Feishu |
| Local substitute | Readable files or local store plus an OS permission | Obsidian, EventKit, git |
| Local interface | A loopback HTTP endpoint | Anki (AnkiConnect) |
| Optional | A webhook to shorten the poll interval | Google family only |

Not required: changing the app's code, or having the app push to PPMA. Real apps never push; the
connector plays the role of an authorised client on the user's machine, which is why this design
works with apps that know nothing about PPMA.

## 9. What is deliberately *not* the case

- The kernel does not read app files or call provider APIs; only connectors do.
- An app cannot send a command. The doorbell rejects the whole batch (`doorbell.py:99-105`).
- The outbox id changes on retry: never. A retry re-sends the same envelope.
- A webhook body becomes a fact: never.
- A command re-runs after a crash: never; it is reported or reconciled.
- A stream cursor is a message id: no; it is a ledger sequence.

## 10. Code map

| Concern | File |
|---|---|
| Ingest validation and recording | `src/ppma/runtime/ingress/doorbell.py` |
| App-facing routes (`manifest`, `messages`, `stream`) | `src/ppma/api/app.py:214-351` |
| Downstream ledger read for `GET /stream` | `src/ppma/runtime/delivery.py` |
| App-side HTTP client and SSE parsing | `bridge/src/ppma_bridge/client/client.py` |
| Manifest, outbox, command execution, crash recovery | `bridge/src/ppma_bridge/sdk/runtime.py` |
| Poll loop, status, webhook doorbell | `bridge/src/ppma_bridge/connector_host.py` |
| Connector interval and `Sensor` contract | `bridge/src/ppma_bridge/connector_specs.py` |
| Cursor example (410 reset, transactional advance) | `connectors/gcal/src/ppma_gcal/connector.py` |
| Authority for the rules above | `docs/contract.md` §1, §4, §8; ADR-0004, ADR-0005 |
