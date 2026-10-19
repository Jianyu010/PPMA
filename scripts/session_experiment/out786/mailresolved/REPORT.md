# REPORT — how Gmail should report a mail thread resolved, so PPMA can retire a Worker (#786, job `mailresolved`)

## Question

How should the Gmail connector report that a mail thread (a Worker's work item) is resolved, so
PPMA can retire the Worker (ADR-0041 point 8: "a mail thread the app reports as resolved or
archived")?

## Method

Code and docs reading only; no model probes, no measurements (token cap n/a). Read:
`docs/adr/0039-who-holds-the-work.md`, `docs/contract.md`, all of `connectors/gmail/`
(`api.py`, `models.py`, `connector.py`, `__init__.py`, `pyproject.toml`, `tests/`), the reference
pattern in `connectors/code/` (`manifest.py`, `sensor.py`, `changes.py`, `holders.py`, `claiming.py`,
`app.py`, `README.md`, `tests/test_holders.py`), `src/ppma/core/ingestor/holding.py`,
`src/ppma/core/commander/holding.py`, plus supporting files
(`contracts/src/ppma_contracts/standard.py`, `src/ppma/core/surface/identity.py`,
`src/ppma/core/surface/categories.py`, `src/ppma/core/ingestor/runner.py`,
`bridge/src/ppma_bridge/sdk/runtime.py`, `bridge/src/ppma_bridge/google/http.py`,
`bridge/src/ppma_bridge/google/auth.py`, `bridge/src/ppma_bridge/connector_specs.py`,
`conformance/src/ppma_conformance/fake_gmail.py`).

ADR-0041 is **not in this repo** (docs/adr/ ends at 0040); the Workers design it describes comes
from the job brief. Everything below about Workers is therefore (inference) from the brief; every
claim about existing code carries a file:line reference. Gmail-API details I could not verify
against the code are flagged (unverified).

---

## 1. What the Gmail connector emits today

- **One event type**: `gmail.message_received`, "An incoming message was observed"
  (connectors/gmail/src/ppma_gmail/models.py:82-88), the only entry in the manifest's `emits`
  (models.py:82-88) with `tools=[]` (models.py:89) — the connector is read-only by design
  (models.py:77, api.py:1, and the tests assert it: `not manifest().tools` and every request is
  GET, connectors/gmail/tests/test_gmail.py:94-95). The OAuth scope is `gmail.readonly`
  (bridge/src/ppma_bridge/google/auth.py:16).
- **Payload** (`Mail.fact()`, models.py:40-46): `upstream_id` (the Gmail message id, models.py:41),
  **`thread_id`** (models.py:42), `received_at`, `snippet`, and `headers` limited to
  subject/from/to/date (models.py:34-39). So **yes, it carries a thread ID** — but **no work URI**:
  the only URI form anywhere is the message resource `gmail://message/{id}`
  (models.py:90-97; registered at connector.py:38; attached to each event at connector.py:140).
  There is no `gmail://thread/…` resource, no `app.holder` report, and no thread-level state.
- **How it imports**: a first full snapshot via `users.messages.list` with the query
  `-in:sent -in:draft -in:spam -in:trash newer_than:{window}d` (default 30 days,
  connectors/gmail/src/ppma_gmail/api.py:9,21-34), then incremental sync via
  `users.history.list` with **`historyTypes: "messageAdded"` only** (api.py:43-51, esp. line 46);
  the connector parses only `messagesAdded` records (connector.py:199-207). Messages labelled
  SENT/DRAFT/TRASH/SPAM are never emitted (connector.py:134), so sent mail, archived-then-read
  state and trash are invisible today. Each message id is emitted at most once ever
  (`gmail_seen` table, connector.py:34,129-133) with a stable id
  `stable_id(instance, mail.id, "received", occurred_at)` (connector.py:142). On history-cursor
  expiry (404) it resyncs fully but keeps the seen ids (connector.py:163-170). Unlike `code`
  (connectors/code/src/ppma_code/app.py:237-246), gmail uses **no import session**: everything is
  individual `gmail.message_received` events queued through `runtime.queue_event`
  (connector.py:136-143). The host polls `sync()` on an interval (default 30 s,
  bridge/src/ppma_bridge/connector_specs.py:35).

## 2. Candidate "resolved" signals

| Signal | How the connector would observe it | False positives | Fact or judgement |
|---|---|---|---|
| **INBOX removed (archived)** | `history.list` with `historyTypes` including `labelRemoved` (today only `messageAdded` is requested, api.py:46, and only `messagesAdded` parsed, connector.py:199-207). A `labelsRemoved` history record is expected to carry the affected message and `labelIds` incl. `INBOX` (unverified: exact `History` record field layout). Labels are per message; the UI archives a whole thread, so the connector must see INBOX gone from the thread's messages (unverified: whether the API reports one record per message or per thread). | Filters auto-archiving (indistinguishable from a user archive in the history record, I believe — unverified); user archives without replying (for a reply-owed thread that is "abandoned", which the contract still calls closed, see below); a new inbound message re-adds INBOX → must be treated as a reopen. | Label removal is a **Gmail fact**; "archived ⇒ resolved" is the connector's mapping — but a mechanical, app-authoritative one, exactly the "archived" of ADR-0041 point 8. |
| **A user-applied label** (e.g. a personal "Done"/"Replied" label) | `historyTypes=labelAdded` records plus `users.labels.list` to map label names to ids (unverified), or polling labelIds. | Labels used for organisation, not completion ("needs-reply", "waiting"); filter-applied labels; labels set by other clients. | "Label X applied" is a **fact**; "X means resolved" is a user convention the connector must be told (mirroring `code`'s `status/claimed` / `agent/ok` constants, connectors/code/src/ppma_code/holders.py:31-34). Default: no label configured. |
| **The user's own reply is the last message** | Not observable today: the snapshot excludes sent mail (api.py:22) and SENT-labelled messages are skipped (connector.py:134). Would need thread tracking: `users.threads.get` (unverified shape) or reading SENT messagesAdded from history (unverified: whether `history.list` reports mail the user sends as `messagesAdded`), remembering the last message's sender per thread. | A reply that still expects an answer (negotiation); a reply sent from another account/device; auto-replies and forwards; any later inbound message reopens the thread. | "Last message is the user's" is a **fact**; "nothing more is owed" is a **judgement** → delta / soft hold, never closure on its own. |
| **Thread trashed** | `labelsAdded` with `TRASH` via `historyTypes=labelAdded` (unverified exact transitions: trashing adds TRASH and removes INBOX); today invisible (api.py:22 excludes `in:trash`; connector.py:134 skips TRASH). `messageDeleted` records appear when trash auto-purges (~30 days, unverified). | Unread mail trashed as junk (was never work); trash as "later". | Trashed is a **fact**; closed-as-abandoned is a mapping — justified by the payload's own words: `closed` means "finished **or abandoned**" (contracts/src/ppma_contracts/standard.py:81). |
| **Gmail's Done / Mark-as-done action** | (unverified) whether current Gmail's "done" affordance is a distinct label or just archive + mark-read. If it is only INBOX/UNREAD label changes it collapses into the first signal and UNREAD-removal; there is no separate `DONE` system label I can confirm. | — | Collapses into signal 1 (unverified). |
| **No reply for N days** | No Gmail event exists for silence. The connector would compute it on a timer from its own thread state (last message time and sender). | Mail that needed no reply (newsletters, notifications — arguably not work items at all); a counterpart who is away; the user deliberately waiting. | Pure **judgement**. The app can report the mechanical fact ("no change for N days, last message not the user's"), but "resolved" is PPMA's conclusion → delta / soft expiry only, never `closed: true`. |

Bonus soft signal worth naming: **UNREAD removed** (the user read the thread) via `labelRemoved`
(unverified that read state is reported per message) — the mail analogue of `code`'s soft row
"a local branch or worktree named for the issue … or a comment of the user, in the last 24 h"
(holders.py:118-122).

## 3. Proposal, mirroring connectors/code

The contract **already has the generic app-level "work closed" fact**: `app.holder` with
`closed: true` (docs/contract.md:91; `AppHolderPayload.closed`, "The work is finished or
abandoned", standard.py:81; ADR-0039 point 1, docs/adr/0039-who-holds-the-work.md:61, and point 2:
"`closed: true` retires the entry", adr/0039:75). `code` is the reference implementation:

- one `app.holder` per watched open item whenever its payload changes, and one with `closed: true`
  once when a reported item closes or merges (connectors/code/src/ppma_code/holders.py:126-159,
  `report()`; README.md:115-118), remembered per item (sensor state `holders`,
  connectors/code/src/ppma_code/sensor.py:74-75) and queued as plain events after each poll
  (connectors/code/src/ppma_code/app.py:253-261);
- the work URI is `code://github/<owner>/<repo>/issues/<n>` (holders.py:49-52; the ADR's own
  example, adr/0039:55);
- closure is *additionally* a domain event (`issue_closed`, `pr_merged`, `pr_reopened` —
  connectors/code/src/ppma_code/changes.py:82-84) so the fact itself is on the surface;
- `app.holder` is a **standard event, not declared in the manifest** (connectors/code/src/ppma_code/manifest.py:8);
  the SDK validates it against the standard payload model and refuses only undeclared *app* types
  (bridge/src/ppma_bridge/sdk/runtime.py:426-449, "Raises ValueError for an undeclared event type",
  runtime.py:308-309);
- one guard in the mapping is "an item **first seen closed gets none**" (holders.py:139-146), which
  keeps the initial import from flooding closures.

**For gmail:**

1. **Work URI**: `gmail://thread/{threadId}` — the app id is its resource URI scheme
   (docs/contract.md:169-171, "An app id is also its resource URI scheme (`notes://`)"), and the
   message resource is already `gmail://message/{id}` (models.py:92); the thread id is already
   carried in every event payload (models.py:42). Add a `ResourceDecl` for it so PPMA can read a
   thread's mail on demand.
2. **Adopt `app.holder` per thread** (no manifest declaration needed, as above). Fields exactly
   `AppHolderPayload` (standard.py:61-96): `work`, `title` (thread subject), `holder`, `strength`,
   `closed`, `until`, `since`; `who` is unused (no other-holder notion in a personal mailbox) and
   `offered` stays `false` (gmail has no in-app hand-over affordance; the hand-over path is a
   `user.request` naming the work, ingestor/holding.py:158-170, or the rule-15 ask). First match
   wins, mirroring holders.py:81-123:

   | Thread state | `app.holder` |
   |---|---|
   | trashed | `closed: true` |
   | archived (INBOX removed on the thread) | `closed: true` |
   | configured "resolved" label present | `closed: true` (default: none configured) |
   | last message from the user, within 24 h | `holder: user`, `strength: soft`, `until` +24 h |
   | read (UNREAD removed), within 24 h | `holder: user`, `strength: soft`, `until` +24 h (inference: mail's analogue of code's soft row) |
   | otherwise (open inbound thread, unread/unanswered) | `holder: none` |

   Report on change only, remembering the last payload per work URI (the `sensor.holders` pattern,
   sensor.py:74-75; holders.py:126-159); a thread first seen already archived/trashed gets no
   report (holders.py:139-146). A new message in a closed thread re-adds INBOX → report again
   without `closed` (code's `issue_reopened`, changes.py:83); the intake then finds no active
   entry (`_same_work` requires `entry.active`, src/ppma/core/ingestor/holding.py:53-60) and
   creates a fresh commitment (holding.py:107-118) — the reopen is new work, which for ADR-0041
   means a new Worker on the same work URI (inference).
3. **Domain events for the deltas** (these *must* be declared in `emits`, runtime.py:308-309):
   `gmail.thread_archived` and `gmail.thread_trashed`, each with
   `{thread_id, work, last_message_at}` — mirroring `code.issue_closed` beside the holder report
   so the closure is also an observable fact with evidence. Optional further deltas:
   `gmail.thread_replied`, `gmail.thread_reopened`. Keep `gmail.message_received` unchanged
   (additive only, docs/contract.md §3 tolerant reader). Minimum viable for Worker retirement is
   just `app.holder{closed: true}` — it alone retires the commitment
   (ingestor/holding.py:122-124: `retire(entries, actor, found.entry_id, f"{report.work} closed in {app}")`).
4. **Which signals retire a Worker vs only become a delta**:
   - **Retire (`closed: true`)**: archived, trashed, configured resolved label. These are the
     "resolved or archived" typed, terminal actions on the thread of ADR-0041 point 8.
   - **Delta only**: the user's reply (soft `user` hold, 24 h), the read (soft `user` hold),
     N-days silence (at most a soft-hold expiry; ADR-0039: "a `soft` hold past its `until` reads
     as `unknown`", adr/0039:77), and a new message in a closed thread (reopen: new work, not a
     delta on the retired one).
   - Guard: because a filter archive is (I believe) indistinguishable from a user archive in the
     history record (unverified), the reopen rule is the safety net: anything that re-lands in
     INBOX becomes work again.
5. **Claims**: keep gmail read-only — no `claim`/`release` tools. ADR-0039 point 6 already covers
   this: "An app with no claim tool gets an internal claim only (holder `ppma` committed by the
   Core), and the user is told the work was taken" (adr/0039:142-143); the Core's claim/release
   machinery keys on the work URI either way (src/ppma/core/commander/holding.py:216-231 and
   333-345 issue `{"work": hold.work}` args; rule-15 binding matches work URIs in args and goals,
   commander/holding.py:106-109,156-165). A real Gmail claim tool (e.g. applying a label) would
   need a write scope — today's is `gmail.readonly` (auth.py:16) — and is a separate decision,
   not needed for Worker retirement. Note also that under `take_open` (teammate, the default,
   adr/0039:152-157) gmail threads reported `holder: none` would become claimable by PPMA; if
   mail should stay a "delegate" app, the owner sets `take_open` off for gmail (ADR-0039 point 7)
   — worth deciding when gmail adopts holders (inference).

## 4. What would have to change (checklist)

**Connector (connectors/gmail/)**
- [ ] `api.py`: request label history — add `labelRemoved` (and `labelAdded`) to `historyTypes`
      (api.py:46). This needs repeated query parameters: `GoogleHTTP.request` types params as
      `dict[str, str | int]` (bridge/src/ppma_bridge/google/http.py:126), so either widen that or
      pre-encode (unverified whether Gmail accepts a comma-joined single value; repeated params
      are the documented form). Optionally add `users.threads.get` / `users.labels.list` reads
      (unverified shapes).
- [ ] `connector.py`: parse `labelsAdded`/`labelsRemoved` history records (today only
      `messagesAdded`, connector.py:199-207); keep per-thread state — reported holder payload per
      work URI and last-seen labels — in a table beside `gmail_seen`/`gmail_pending`
      (connector.py:34-37); queue `app.holder` and the new `gmail.thread_*` events in the same
      transaction as the cursor/state commit (`queue_event` supports `causation_id`,
      bridge/src/ppma_bridge/sdk/runtime.py:287-298); handle reopen (INBOX re-added on a reported
      thread); make closures idempotent across a history-expiry resync (the seen-table pattern,
      connector.py:32-34 — never re-report a closure already reported).
- [ ] `models.py` manifest: declare `gmail.thread_archived` / `gmail.thread_trashed` (+
      optional replied/reopened) in `emits` with payload schemas; add the
      `gmail://thread/{threadId}` `ResourceDecl` and a reader. Sensitivity: keep `gmail.*`
      unlabelled, as it is today on purpose ("a mailbox mixes financial, health and personal mail
      and a manifest carries one label", AGENTS.md §2 #813). Note `app.holder.title` will carry
      the thread subject into the commitment entry; standard events carry no manifest label, and
      I found no per-type flow label for them (no `APP_HOLDER` handling in `src/ppma/runtime/` or
      `src/ppma/api/`) — same-app flow needs no clearance (contract.md:235), other apps' is the
      owner's (check when implementing) (inference).
- [ ] Tests + conformance fake: `conformance/src/ppma_conformance/fake_gmail.py` models only
      `messagesAdded` history records (fake_gmail.py:93-97); add `labelsAdded`/`labelsRemoved`.
      New tests: archive → `closed: true`, trash → `closed: true`, reply → soft, read → soft,
      reopen after close, first-seen-closed gets no report, closure not re-emitted after resync.

**Manifest / contract docs**
- [ ] `docs/contract.md`: **no schema change needed** — `app.holder` and `closed` already exist
      (contract.md:91); new gmail event types live in gmail's own manifest, not the contract.
      Doc-only: use `gmail://thread/<id>` as an example work URI where `code://…` is shown
      (contract.md:91; adr/0039:55), and note that mail threads are the gmail app's work — ADR-0039
      already anticipates it ("The same rule covers mail ('you already replied')",
      adr/0039:172-173). A repo layout note: gmail is a bridge-hosted connector (ADR-0037,
      docs/adr/0037-standalone-connectors-install-and-login.md:7).
- [ ] ADR-0041 (when written, out of this job's scope): key Worker retirement on the typed fact
      `app.holder{closed: true}` from the work's app — the same fact that retires the commitment
      today (ingestor/holding.py:122-124; adr/0039:75) — and name the gmail mapping (archived /
      trashed / configured label ⇒ closed; reply, read, silence ⇒ deltas).

**Core (for Workers, none needed for the connector itself)**
- [ ] Nothing in the holding path changes: intake already retires the commitment on `closed`
      (holding.py:122-124), ignores `closed` for work it never saw (holding.py:103-104), and the
      SDK already validates standard `app.holder` payloads (runtime.py:439-449). Worker
      retirement (ADR-0041) hooks the same commit where the entry retires (inference).

---

## What the reading supports

- The contract needs **no change**: `app.holder{work, holder, strength, closed, until, since}`
  (contract.md:91, standard.py:61-96) is the generic "work closed" fact, and the Core already
  retires the commitment on it, model-free (ingestor/holding.py:122-124; runner.py:161-171).
- `connectors/code` is a complete, working reference for the whole pattern: per-item holder state
  (sensor.py:74-75), report-on-change with `closed: true` once (holders.py:126-159), standard
  event without manifest declaration (manifest.py:8), work-URI-keyed claim/release tools
  (manifest.py:235-256), and the "first seen closed gets none" import guard (holders.py:139-146).
- Gmail today carries `thread_id` in every event (models.py:42) but nothing else a Worker could
  key on: no work URI, no holder, no label state; its history use is `messageAdded`-only
  (api.py:46) and sent/trashed/archived-then-removed state is invisible (api.py:22,
  connector.py:134).

## What it does not support

- Gmail-API specifics are from memory, not verified against the API docs (network fetch failed):
  the `labelsAdded`/`labelsRemoved` history record shape, whether `history.list` reports sent
  mail, whether `historyTypes` accepts a comma-joined value, per-message vs per-thread label
  records, "Mark as done" semantics, `users.threads.get`/`users.labels.list` shapes — all marked
  (unverified) above.
- Whether a filter archive is distinguishable from a user archive (I believe not — unverified).
- The memory/noise cost of one commitment per thread (Tier.SITUATION entries,
  holding.py:114; categories.py:86-95) is not measured here — no probes in this job. Whether
  *every* inbound thread should be work, or only some mechanically identifiable subset (no
  newsletter detection exists in the connector today), is an open product choice (inference).

## Recommended default for ADR-0041

Retire a Worker when its app reports `app.holder{closed: true}` for its work URI — for gmail,
work `gmail://thread/<threadId>`, closed on archive (INBOX removed) or trash (plus an optional
configured label), while the user's reply, a read, and N-days silence stay deltas (soft holds with
`until`) — because closure must be a typed, app-authoritative fact exactly as a closed issue is
for `code`, and archive and trash are the only Gmail signals that are terminal, user-taken actions
on a thread; everything softer is evidence, not an ending.
