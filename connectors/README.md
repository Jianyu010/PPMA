# Connectors

A connector is a separate process on the user's machine that lets PPMA read an app it knows
nothing about. PPMA never talks to Google, Feishu or a Markdown vault: it talks to connectors, and
connectors talk to apps.

- **Pull, upstream.** A connector calls the app (or reads its local store) on a timer, with an
  incremental cursor.
- **Push, into PPMA.** It posts *facts* to the one ingestion endpoint.
- **Pull, from PPMA.** It holds an SSE stream open and receives *commands*, executing each at most
  once and reporting exactly one outcome.

```mermaid
flowchart LR
    App["Real app"]
    Conn["Connector"]
    PPMA["PPMA kernel"]

    App -->|"pull: Sensor.sync()<br/>every poll_interval"| Conn
    Conn -->|"push: facts only<br/>POST /messages"| PPMA
    PPMA -->|"pull: commands<br/>GET /stream"| Conn
```

## 1. Getting facts: `Sensor.sync()`

Each connector supplies a `Sensor` with one method:

```python
class Sensor(Protocol):
    """Polling and webhooks both request this same cursor-based synchronization."""

    async def sync(self) -> bool: ...
```

The host calls it from `ConnectorHost._poll()`
(`bridge/src/ppma_bridge/connector_host.py:164-203`) every `ConnectorSpec.poll_interval` — default
30 s, bounded 1–3600 s (`connector_specs.py:35`). There is no other driver: a webhook, when an
upstream offers one, only shortens the wait.

The connector learns what is new from the upstream's own cursor, never by diffing a snapshot. Each
`sync()` must advance its cursor in the **same transaction** as the facts the cursor implies, so a
crash re-reads rather than skips (`connectors/gcal/src/ppma_gcal/connector.py:540-590`):

```python
cursor = read_value(conn, "gcal/cursor") or None
await self._pages(cursor, retry_records)
...
except ProviderError as exc:
    if exc.status != 410 or cursor is None:
        raise
    write_value(conn, "gcal/cursor", "")   # expired token: re-sync once, never loop
```

## 2. Reporting health

A failed sync is a fact too. `_poll()` reports it as `app.status` and changes the next delay
(`connector_host.py:177-201`):

| Raised | State | Next poll |
|---|---|---|
| `IncompleteSync` (healthy page progress, bad records retained) | `degraded` | normal interval |
| `ProxyConfigError` | `degraded` | ≥30 s |
| `AuthorizationError` | `disconnected` | ≥30 s |
| `ProviderError` 429 | `degraded` | doubling from 5 s, capped at 300 s |
| other `ProviderError` | `degraded` | normal interval |
| anything else | `degraded` | normal interval |

`_status()` writes only when the `(state, reason)` signature changes, so a healthy connector does
not enqueue an event per poll.

## 3. Pushing facts: the doorbell decides

Every fact goes to `POST /v0/spaces/{space}/messages` as a `MessageBatch`. The doorbell
(`src/ppma/runtime/ingress/doorbell.py:80-131`) validates the whole batch before recording any of
it:

| Rule | Failure |
|---|---|
| every `source.app` equals the token's app | 403 `forbidden` |
| the batch contains no `kind: command` | `commands_not_accepted` |
| every `message.space` equals the path's space | `space_mismatch` |
| every message passes `check_inbound` | `validation` |

A rejected batch records nothing. Accepted messages are recorded through the ledger (dedupe on
`id`), then routed and submitted to a lane fire-and-forget — the doorbell never awaits a model, so
`POST /messages` latency is independent of inference.

**Apps report facts; PPMA decides.** A connector never sends a command, and cannot: a batch with a
command in it is rejected whole.

## 4. Receiving commands

Commands are read from `GET /v0/spaces/{space}/stream?app=` as SSE. The resume cursor is the
**ledger sequence** in the `id:` field, not the message id; `AppRuntime` persists it and resumes
with `Last-Event-ID`. PPMA refuses a malformed cursor with 422 rather than replaying the stream.

`AppRuntime` (`bridge/src/ppma_bridge/sdk/runtime.py`) is the shared engine behind every connector:

1. register the manifest (`PUT /v0/apps/{app}/manifest`);
2. recover commands left `started` by a crash — never re-run them;
3. stream commands, route each through the manifest's tool policy (auto / asked / refused);
4. execute at most once, then report exactly one durable `command.outcome`;
5. deliver queued events from a durable outbox, retrying each batch with its original ids.

Exactly-once is assembled from three pieces: stable ids on retry, ledger dedupe on `id`, and
`_recover()` resolving interrupted commands instead of executing them again.

## 5. Writes are scoped to PPMA's own space

A connector declares tools, and PPMA applies the execution policy the manifest seeds
(`docs/contract.md` §5–§6). Connectors deliberately keep their write surface small:

| Connector | Read | Write |
|---|---|---|
| `eventkit` | every calendar and list | PPMA's own calendar and list; events also on calendars the owner enables |
| `obsidian` | selected Markdown vaults | read-only by default |
| `gmail` | mail | none — no write tools |
| `code` | git reflog, files, GitHub | drafts only |
| `gcal`, `outlook` | calendars | PPMA-owned items |
| `feishu` | chat history | as its own bot identity (`acts_as: own_account`) |
| `anki` | decks | read-only by default |

## 6. A webhook is only a doorbell

`POST /_upstream/changed` (`connector_host.py:87-95`) compares `X-Goog-Channel-Token` with the
webhook key in constant time, sets a wake event and returns 202. It never parses the body:

> A webhook is only a doorbell. Pull and authenticate the data from upstream; never turn an HTTP
> notification body into a fact about the user.

Providers can ring the bell; the data still has to be fetched and authenticated by the connector.

## 7. Writing a connector

A connector is a Python package that registers one entry point and returns a
`ConnectorDefinition` (`bridge/src/ppma_bridge/connector_specs.py:40-48`):

```toml
[project.entry-points."ppma.connectors"]
myapp = "ppma_myapp:definition"
```

```python
def definition() -> ConnectorDefinition:
    return ConnectorDefinition(manifest, SCOPE, "/v1", "https://api.example.com/v1", build)
```

- `manifest` — what the app emits, the tools it accepts, its resources, policy defaults.
- `build(runtime, http, options)` — constructs the `Sensor`; `runtime` is where facts are queued.
- `scope` / `api_url` — what the user authorises; credentials never live in configuration.

What the upstream needs, in order of preference:

| Level | Requirement | Examples |
|---|---|---|
| Best | HTTP API with an incremental cursor | Google Calendar (`syncToken`), Gmail (`historyId`) |
| Good | API without a cursor — windowed polling plus de-duplication | Outlook (`calendarView`), Feishu |
| Local | Readable files or a local store, plus an OS permission | Obsidian, EventKit, git reflog |
| Local | A loopback HTTP endpoint | Anki (AnkiConnect, `127.0.0.1:8765`) |
| Optional | A webhook to shorten the poll interval | Google family |

Not required: changing the app's code, or having the app push to PPMA. Real apps never push; the
connector plays the part of an authorised client on the user's machine.

## 8. The connectors in this directory

`anki`, `code`, `eventkit`, `feishu`, `gcal`, `gmail`, `obsidian`, `outlook`. Each has its own
`README.md` with its scopes, registration steps and limits; `feishu`'s, for example, records that it
has no inbound webhook and posts as its own bot identity.

## 9. Code map

| Concern | File |
|---|---|
| Ingest validation and recording | `src/ppma/runtime/ingress/doorbell.py` |
| App-facing routes (`manifest`, `messages`, `stream`) | `src/ppma/api/app.py:214-351` |
| Downstream ledger read for `GET /stream` | `src/ppma/runtime/delivery.py` |
| App-side HTTP client and SSE parsing | `bridge/src/ppma_bridge/client/client.py` |
| Manifest, outbox, policy, command execution, recovery | `bridge/src/ppma_bridge/sdk/runtime.py` |
| Poll loop, status, webhook doorbell | `bridge/src/ppma_bridge/connector_host.py` |
| `Sensor`, `ConnectorSpec`, `ConnectorDefinition` | `bridge/src/ppma_bridge/connector_specs.py` |
| Authority | `docs/contract.md` §1, §4, §8; ADR-0004, ADR-0005 |

A longer walk-through with file/line evidence is in
`docs/specs/2026-10-29-app-information-path.md`.
