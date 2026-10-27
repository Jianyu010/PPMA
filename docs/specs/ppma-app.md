# PPMA app: the GUI shell and the seams it expects

Model availability (#679) is separate from HTTP connectivity. The home screen reads the existing
non-generating engine health endpoint, uses the main slot's readiness, and shows an orange static
dot with "PPMA is waiting for its model" when it is disconnected. Optional System-1 failure does
not disable main. Unknown health and preview use explicit text and a static gray dot; preview
never promises event recording. Saved model changes refresh the indicator immediately.

For configured engines, ingress continues recording while main is disconnected or a provider
reports a connection, authentication or execution failure. Runtime workers wait for configuration
or retry an unavailable trigger every 30 seconds. A fresh Core view is used on resumption; its
existing ledger/wake/timer recovery survives a restart. Format, clearance and per-ask budget
failures still follow the normal failure rules. This uses the existing event path and does not
open an import session or change the north contract.

Status: shell built (feed, model setup, linked apps, privacy, import, backup and export); import
(#354), privacy (#433) and backup and export (#464) are live, the other backends are pending.
Tracker #283.
Screens: #286 feed, #287 model setup, #288 apps, #345 import. Backends: #289 HyperAgent v0 (PR #325),
#290 bridge v0, #137 bridge inbox. Shell decision: ADR-0027. Install: #284 (`scripts/install.sh`).

This page is the target for the developers wiring HyperAgent and the bridge into the app: **make
these routes answer with these shapes, and the GUI works with no GUI change.**

## 1. What the user sees

| Screen | How you get there | What it does |
|---|---|---|
| **Feed** (home) | opening PPMA | PPMA's notices, questions and briefs, newest first, questions that need you on top. Answer, dismiss, "Why?". Under the greeting, a request box (*Ask PPMA to do something…*, #653): the text goes in as a `user.request` from the PPMA app, and PPMA's acknowledgement and replies come back as cards. Empty state on day one: "PPMA is listening" + *Configure app*. Once an app is linked (#480), the home splits: left, the listening dot with each linked app floating around it on a line (dashed and flowing when connected, red with a cross when not; a new app grows out of the dot, an unlinked one sinks into it, the rest glide to new places); right, the feed. Below 900 px the orbit stacks above the feed; reduced motion keeps the apps still. Under the greeting, *PPMA set some things aside* (#530) shows while an engine is still not cleared for a label it refused (`/_local/status` `flow.refused.recent`: the tally's last 50 refusals with task, engine, level and missing labels), with *Choose what it may see* (Privacy, at the engines); once cleared, it offers *Read again* for imports with `can_read_again`, and for app events with a persisted engine-clearance refusal (#560; every eligible event from the last seven days per click). The latter uses `GET /_local/events/refusals` (`available`, still missed; `pending`, already queued) and `POST /_local/events/read-again` (durable queue), both loopback/owner-only; a pending re-read is never counted as missed, so the card waits for the re-read and returns only for events still refused afterwards (#902). |
| **What PPMA knows** | ☰ (top-left) | (#480): *What you told PPMA* (`about_me` statements with origin `user`), *What PPMA has worked out* (origin `app`, tagged "From your apps", and `inferred`, tagged "Noticed", each with a confidence bar), *Work at hand* (requests PPMA is taking in, the Commander's active plans with their next step and due time, and dispatches queued/running/reviewing) and *Work done* (stopped or ended plans and finished dispatches, newest first). The four show as compact cards (title, count, one-line preview, #778); a card opens its full list, with *Back* to the cards. Owner routes `GET /v0/spaces/me/memory/views[/about_me]`, `GET /v0/spaces/me/dispatches` and `GET /v0/spaces/me/plans` (#781). Each editable statement offers **Edit** (in place; Enter saves, Escape cancels), **That's wrong** and **Forget this** (asks once more first), #1032: `POST /_local/corrections` `{statement_id, action: replace \| wrong \| forget, text}` (owner, loopback; 422 without a statement, an action or readable text) has the `inbox` app post a `user.correction`, and the Core applies it (spec §14 rule 18). The item shows *Sent* and the panel re-reads (once a second, 20 times) until the statement has left the view; if it never does, the item says PPMA has not taken it in yet and offers the actions again: the corrected one returns under *What you told PPMA*, a forgotten one is gone. An app's own record (`origin: app`) stays until its app changes it (ADR-0025 Amendment 1), and offers all three (#1143): the user's statement (for Forget this, "The user asked PPMA not to rely on this: …"; its confirmation says *PPMA will stop relying on this. The app itself keeps it.*) prevails over it, so the record comes back `challenged_by` that statement and leaves the panel, *Sent* ends, and the user's statement under *What you told PPMA* says *You corrected an app's record. PPMA goes by your word; the app itself is unchanged until PPMA changes it there.* Any statement another shown one prevails over is hidden. Held work (`editable: false`) and the preview offer no corrections. *Why?* per statement waits for a statement-level explain. |
| **Configure your model** | gear (bottom-left) → first item | Main agent *Backend*: *Claude Code*, *Codex*, *opencode* (logged-in local CLIs), *API* (base URL + key + model) or *JiuwenSwarm (A2A)* (gateway URL). *Dispatch agents* lists the agents PPMA can hand a larger piece of work to (Claude Code, Codex, opencode, JiuwenSwarm); the owner checks one in or out and the next dispatch uses it (#855), PPMA picks the model and effort per task, and with none checked in a handed-off task gets a text-only answer from the main agent. For JiuwenSwarm the owner must attest the gateway in the form; the server refuses it otherwise (#807). A saved slot reads back what is stored and stays read-only until *Update* reopens the fields prefilled; Save, Test connection, status light. Checkbox *Include a System-1 model* → its own URL + key + model. A free-form *Usage warning* token threshold (0 = Off) with quick 10k/20k/50k/100k values; a saved Backend change starts a new usage session. The home shows session and total tokens and calls bottom-right, and a dismissible warning beside the greeting (#779). |
| **Configure app** | gear → second item | Gray dashed `+` tile. `+` lists compatible apps by name (this computer, network, bridge connectors); a description that is only event types reads as words ("Tells PPMA when: event added, …"). Linking by address is folded away as *Can't find your app? Link it by address (for developers)* (#478). Each linked app is a tile with a light: 🟢 connected, 🟠 disconnected, 🔴 not supported. Tile → details, Unlink. The details' *Work in this app* (ADR-0039 point 7, #735) says how PPMA appears there, from the manifest's `acts_as` (*PPMA acts as you* / *PPMA acts as its own account*; nothing when the Core has no manifest), and whether PPMA may take work nobody holds: *Take open work* (teammate, `take_open: true`) or *Only what I hand over* (delegate), marked as PPMA's default or the owner's choice. Read from owner-only `GET /v0/spaces/me/holding`; a choice is pinned at once with `PUT /v0/spaces/me/holding/{app}`. Preview shows the choice disabled and saves nothing. Below the tiles, *What PPMA holds back* (#1149, ADR-0042 Amendment 2) lists every intake filter under its app (the app part of its `match`), and an app's details list its own: what it holds and still reads in plain words, the reason, *Set by you* or *Learned by PPMA*, when, how many events it held; stopped filters collapsed. *Stop filtering* (with an optional *read the newest held events again*, at most 50) calls owner-only `POST /_local/filters/{id}/lift`; the Core commits the lift. |
| **Privacy** | gear → *General* → third item | A warning when the setup silently blocks PPMA (an engine not cleared for labels the linked apps' events carry; apps that declare no sensitivity). *Questions for you*: each pending flow as an ask-once question ("Allow health details in Calendar?" *Allow* / *Never*; *Allow all* / *Never for all* when an app has several). *What PPMA may use in each app*: a grid, one row per app, columns Health / Financial / Personal, each cell *Ask me* / *Allowed* / *Never*, with "N held" where flows wait (#480). *What kind of information each event is*: every registered event type, grouped by app, with its kind (the app's, or the owner's choice; undeclared reads "Not said: all three"). *What your AI engines may see*: per configured engine, its trust level and cleared labels. *What PPMA may change* (ADR-0037 Amendment 2, #1094): per linked app that reports targets (a calendar app: each calendar, grouped by account), a checkbox *Let PPMA change events in …*; on reads "PPMA may change events here", off "PPMA only looks". PPMA can always change what it made itself; every other target is off until the owner switches it on, and deleting still asks. Read and written through `/v0/spaces/me/write-scope`. |
| **Import** | gear → third item | A dashed drop zone (or *choose a file*) and the formats PPMA reads (calendar, spreadsheet, notes, PPMA backup), then past imports with status (queued / importing / done / failed) and how many facts came in. |
| **Backup and export** | gear → fourth item | *Export*: *Export as zip* downloads the space, with a plain warning that the zip is not encrypted. *Automatic backup*: the last run (when, worked or failed and why, which copy stands), the location, and whether it is on the same disk as PPMA's data; in the desktop app, *Move to another disk…*. How to restore (`ppma restore`). |
| **Proactivity** | gear → fifth item | How readily PPMA acts on its own (#820): a slider with five stops (*Off*, *Quiet*, *Balanced*, *Active*, *Eager*), one sentence on what the chosen stop means, and *In the last 7 days*: questions, notes, actions in apps, missions, and how many wakes the dial held. A stop is saved when chosen (§3.9). Below it, *Interruptions*: banners and question windows wait during quiet hours or after a daily limit (the feed always updates). *Quiet hours start* / *end* and *Daily interruption limit* are detected or follow the dial until *Save and pin* pins them; *Use detected quiet hours* and *Use the dial's daily limit* unpin one. Equal start and end turn quiet hours off; a limit of zero holds everything. `GET`/`PUT /_local/interruptions` (owner-only). |
| **General** | gear → last item | A list like the menu's (#1314): *Timezone*, *Language · 语言*, *Privacy*, *Notifications* (desktop app only) and *About PPMA*. Each opens its own page, whose ← returns to General. |
| **About PPMA** | gear → *General* → last item | Read-only (#1314): PPMA's version (`/_local/about` `version`, shown as returned) and short commit; the install channel, ref and commit from the installer's record (or *Not installed* for a checkout); the north contract's version; the OS and its version, CPU arch and Python; the main agent and System-1 by kind and model only (`/_local/engines`; *Not configured* only for a slot PPMA lists without a kind, else *unknown*). *Copy for a bug report* copies it all as English `Label: value` lines, whatever the page's language (#1324). |

The title bar shows **Connected / Partly connected / Preview**: how many of the areas a live
backend answered (hover for which). The areas are engines, apps, feed, imports, flow, backup,
about, timezone, proactivity, holding, write-scope, memory and work; one nobody has asked yet (a page not
opened) is not counted, and the title bar is not Connected until engines, apps, feed, memory and
work have answered (`client.js` `connection`).

## 2. How it is built

- `src/ppma/api/gui_assets/`: plain HTML, CSS and ES modules; no build step, no Node to install.
  PPMA serves them at **`/app/`** (`src/ppma/api/gui.py`); `/` redirects there. Same origin as the
  API, so the loopback-only `/_local/*` routes can require a same-origin request (PR #325).
- `js/client.js` is the **only** module that talks to PPMA. Screens call it; it calls HTTP.
- Each area is **live** when PPMA answers its collection read (`GET /_local/engines`, `/_local/apps`,
  `/_local/apps/available`, `/_local/feed`) and **preview** when that route is missing (404, 405) or
  PPMA is unreachable. Only those reads probe: on a live area, a 404 from any other call (an unknown
  card or app) is shown as an error, never replaced by preview data. Preview is an in-memory stand-in (`js/preview.js`), clearly labelled,
  that never claims a test passed or an app is alive. `?sample=1` starts preview with sample cards
  and tiles for design review.
- `desktop/`: the Electron shell (ADR-0027). It starts or attaches to PPMA (a sidecar runs the default
  path, so what PPMA learns is kept in `~/.local/share/ppma`, ADR-0031), opens `/app/`, hides on
  close, quits from the tray, and hands the page the setup token over IPC (`window.ppmaShell`) —
  only while the server is the sidecar it started. The setup token is the owner token of auth v0
  (ADR-0030): a new install's sidecar runs `ppma serve --auth strict` (`"auth": "dev"` in
  `desktop.json` or `PPMA_AUTH=dev` for app development; a config from before `auth` stays on dev), the shell reads the token as the server does
  (`PPMA_OWNER_TOKEN`, else `~/.config/ppma/setup-token`), and the page sends it as
  `X-PPMA-Setup-Token` and as `Authorization: Bearer`, so it is the owner on the contract routes too. A 200 on `/app/` doesn't prove who is listening,
  so an attached PPMA gets no token (`PPMA_TRUST_ATTACHED=1` for development). A proper handshake
  (PPMA proving it holds the token) can replace this once #325's routes exist.
  An update never shows the old GUI (#1079): `/app/` is served with `Cache-Control: no-cache`, so
  the window revalidates every cached file, and when `desktop.json`'s install record or the shell's
  version differs from the build it last ran (`gui-build.json` in its userData) the shell clears its
  HTTP and code caches before the window loads `/app/` (`desktop/guicache.js`).
- Errors from a live route are shown in plain words: the JSON body's `detail` string is displayed
  as is, so write it for a user.

## 3. The seams

PPMA itself already serves four local observation reads under the same prefix (`/_local/ledger`,
`/_local/status`, `POST /_local/settle`, `/_local/export`; docs/contract.md §11, ADR-0031,
ADR-0035); the GUI reads `/_local/status` and `/_local/export` on its Backup and export page (§3.6).

The `/_local/*` routes are PPMA's **local** API, not the north contract: loopback only, same
origin, `X-PPMA-Setup-Token` required (PR #325's rules apply to them). The `/v0/spaces/me/...`
routes of §3.5 and §3.8 are the north contract's owner routes and take the owner bearer token. Responses carry
`Cache-Control: no-store` and are JSON, except `GET /_local/export`, which streams a zip
(`application/zip`, named by `Content-Disposition`; §3.6).

### 3.1 Engines — HyperAgent (#289, PR #325)

Built against PR #325 as it stands; nothing new is asked of it except the two kinds below.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/_local/engines` | — | `EngineView[]` (one per slot: `main`, `system1`) |
| PUT | `/_local/engines/{slot}` | `EngineUpdate` | `EngineView` |
| POST | `/_local/engines/{slot}/test` | — | `EngineView` with `status` `works`/`failing` |

```text
EngineView   { slot, kind, base_url, model, has_api_key, status, detail, a2a_attested }
             status: not_configured | untested | works | failing
EngineUpdate { kind, base_url?, model?, api_key?, clear_api_key?, allow_insecure_http?, a2a_attested? }
             kind: claude-code | codex | opencode | openai | jiuwenswarm-a2a | null (disconnect)
DispatchAgentView { id, kind, available, checked_in, detail, workspace }   (#855)
```

Dispatch agents (§1, Configure your model): `GET /_local/engines/dispatch` lists `DispatchAgentView[]`;
`PUT /_local/engines/dispatch/{id}` with `{checked_in}` checks one in or out and returns its view.
`jiuwenswarm-a2a` takes the gateway in `base_url`; the server refuses it unless `a2a_attested` is
true, the owner's attestation of the gateway's deployment (#807).

- The GUI sends `kind: "codex"` and `"opencode"`. **Ask of #292:** accept them in `Kind`. Until then
  PPMA answers 422 and the page says "This PPMA can't use codex yet".
- System-1 checkbox off → `PUT /_local/engines/system1 {"kind": null}`. HyperAgent then routes
  System-1 questions to the main agent (PR #325's `RuntimeAgent`). Checkbox on → `kind: "openai"`
  with URL, key, model.
- An empty API key field means "keep the saved key" (`api_key` omitted), as in PR #325.
- For CLI kinds, `detail` after a test should say whether the CLI is logged in ("Logged in as …" /
  "claude is installed but not logged in: run `claude login`"); the page shows it under the status.

### 3.2 Apps — bridge (#290; proposed here)

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/_local/apps` | — | `AppLink[]` |
| GET | `/_local/apps/available` | — | `AppCandidate[]` (not yet linked) |
| POST | `/_local/apps` | `{candidate_id}` or `{address}` | `AppLink` (201) |
| DELETE | `/_local/apps/{app_id}` | — | 204 |

```text
AppLink      { app_id, name, kind: native | connector, shares: string[],
               status: connected | disconnected | not_supported, status_detail,
               contract_version, linked_at, last_seen_at }
AppCandidate { candidate_id, name, kind, source: this_machine | network | bridge,
               description, contract_version, compatible: bool, reason }
```

- `status` is #288's light: **connected** = linked, stream open, recently heard from;
  **disconnected** = linked but unreachable, token expired or stale (`status_detail` says which);
  **not_supported** = contract version or manifest refused (`status_detail` says why).
- An incompatible candidate is still listed, with `compatible: false` and `reason`, so the user
  sees why it can't be linked rather than wondering why it's missing.
- Linking by address may return an `AppLink` with `not_supported`; the page reports it.
- Open for #290: whether this lives in PPMA or `ppma-bridge` (the GUI doesn't care; same origin is
  needed, so PPMA proxies if the bridge is a separate process).

### 3.3 Feed — the `inbox` app (#286, #599)

**Live.** PPMA serves these itself (`api/feed.py`). The shapes are the health suite's
mega-entrance feed (`apps/megaentrance/ui/src/api.ts`).

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/_local/feed` | — | `FeedItem[]`, oldest first |
| GET | `/_local/feed/events` | — | SSE; each `data:` frame is the whole `FeedItem[]` |
| POST | `/_local/feed/{id}/answer` | `{answer, option_index}` | `FeedItem` (202; 409 if not an open question) |
| POST | `/_local/feed/{id}/dismiss` | — | `FeedItem` (202; an open question or a delivered notice or brief, #647; 409 otherwise) |
| POST | `/_local/feed/{id}/confirm` | `{action: allow \| dont_allow \| dismiss, digest}` | `FeedItem` with the app's outcome `status` (404 nothing waits; 409 the words changed; 502 the app is away), #1650 |
| GET | `/_local/feed/{id}/why` | — | `Explanation` (north contract `explain`) |
| POST | `/_local/requests` | `{text}` (`UserRequestPayload`) | `{id, text}` (202; 422 if `text` is empty or blank) |

```text
FeedItem { id, app, kind: notification | question | confirmation | brief | request | answer, title, body,
           status: pending | answered | dismissed | expired | delivered | working | done | failed,
           severity: info | warning | critical, decision_id, created_at,
           options: string[] | null, allow_free_text, link, answer: {answer, option_index} | null,
           expires_at: ISO instant | null (questions; #1043),
           tool, choices: [{label, effect}], digest (confirmations only, #1650) }
```

- A `confirmation` is a linked app's own: its execution policy asked before running a command
  PPMA sent (ADR-0038 Amendment 4, #1650). It is read through the bridge on every listing, is
  always `pending` while listed, and leaves the feed once the app settles it (here, in its
  question window, or at its deadline). Its answer goes to the app with the item's `digest`.

- Human answers and dismissals from the built-in inbox go to the Runtime's `interactive` lane
  instead of waiting behind ordinary `command.outcome` traffic on `background` (#688). The
  original Core handling, memory/provenance rules and command commits are unchanged; an
  automatic acknowledgement, failed outcome or expiry stays on `background`.
- The inbox is an ordinary app to PPMA (`api/inbox.py`, app id `inbox`, display name "PPMA"),
  built into the server like the importer: it registers an empty manifest, so the standard `ui.*`
  commands to it are in TOOLS in the one space it follows (`me`; elsewhere it is left out of
  TOOLS and a `ui.*` to it is unmet, #646), follows its own stream (space `me`) and posts
  `command.outcome` on the one ingestion path. `ui.notify` / `ui.deliver_brief` are `executed`
  on receipt; a `ui.ask` waits: answered → `executed` with the `UiAskResult`, dismissed →
  `dismissed`, still open at `expires_at` → `expired`; any other command is `rejected`. An
  answer wakes the Commander like any app's.
- Dismissing a delivered notice or brief (#647; *Dismiss* on its card) is the inbox's own UI
  state, not memory: it already has its one outcome (`executed`), so the inbox keeps the command
  id in `<data dir>/inbox/dismissed.json` (`api/dismissals.py`, the newest 2000) and the feed
  reads that item `dismissed`, also after a restart. No event, outcome or commit records it, and
  PPMA learns nothing from it. The backup copies only the database and `files/`, so a restore
  brings dismissed notices back.
- The request box (#653) is the inbox's one event of its own: `POST /_local/requests` (owner-only,
  loopback, like every feed route) has `inbox` post the text, trimmed, as a `user.request` in space
  `me` through the doorbell. The Commander wakes with `came_in: inbox`, so its replies go to the
  feed. The feed shows the request at once (#695): a `request` item (title "Received", body the
  text, `decision_id` null, so no *Why?*), `working` until PPMA has decided on it (a decision
  names it and the Commander consumed its wake record), then `done`. It is the runtime's echo of
  an accepted event, not a command, and no model writes it; the inbox keeps the newest 20 in
  memory and, after a start, reads them and their answers back from the ledger (the request, and
  the converse turns that share its id as correlation; the decisions once, for *Why?*). A request no intake could take in (a lane
  gave up: a decision names it, no skeleton node) turns `failed`; that check lists every decision,
  so it runs only for requests working over a minute, at most once a minute. While `working` the
  request is also listed under ☰ *Work at hand* ("Taking it in").
  **Answer first (ADR-0040; #662):** the inbox also asks the same text as a converse
  turn (interactive lane, no ingest lock, one model call over the external surface, framed for
  the request box). Its reply is an `answer` item (`id` `<request id>.answer`, `request_id`,
  title "PPMA", `decision_id` the converse decision, so *Why?* shows its turn, cost and model).
  A question is answered within one model call while the request is taken in. Acting stays the
  Commander's, on the `user.request`, so the model spends no command on "received" and rule 2's
  Core notice to the inbox is gone. This is the owner's way to ask PPMA, and to ask it to act
  when no linked app takes requests (a personal install with only real connectors).
- The feed (`core/feed.py`) lists every notice and brief PPMA issued for the user once issued,
  whatever app it went to and whatever that app answers (#738; `app` names it; never the
  importer, which has no user),
  and the inbox's questions with their state. It is read from the Core's records, never from the
  app. Which app a notice goes to is the Commander's choice; in space `me` every `ui.ask` goes to
  `inbox`, the one place that can take its answer, and so does any `ui.*` its target does not
  take (#738; plan steps too). Rule 13 (flow policy) applies to
  `inbox` like any app: a notice about labelled information needs a clearance for `inbox`.
- In the GUI, *Why?* displays each identical `(kind, ref, note)` basis once (#683);
  evidence with distinct references remains visible and the persisted decision is unchanged.
  A question's free-text answer uses a growing multiline field (#686). On Send, the GUI
  immediately shows the submitted text as sending and disables resubmission/dismissal;
  after the 202 response it reports accepted but awaits the recorded outcome. An observed
  terminal answer, dismissal or expiry cannot revert to pending from a stale snapshot.
  A stuck POST is bounded to 30 s; after 202 acceptance, an additional 90 s bounds the
  outcome wait. An unconfirmed reply restores its draft with a check-before-retrying warning,
  never auto-resends, and a later terminal outcome clears the warning. A card absent from the
  server Feed is retained only while its submission is pending; stale optimistic cards expire.
  The terminal cache is bounded. Dismiss is also guarded against double-clicks.
  If sending fails, the draft remains editable.
- The GUI reads the stream with `fetch` (not `EventSource`, which can't send headers), so the
  `X-PPMA-Setup-Token` header goes along like on every other route. Heartbeat comments are fine.
  If the stream drops, the GUI polls `GET /_local/feed` every 5 s and reconnects.
- **The Feed stays still while PPMA works in the background (#1528).** The page is mounted once
  and each item owns one `<article>` keyed by its id (`gui_assets/js/feed-cards.js`), patched in
  place: a slot is rebuilt only when its own display projection changed, so a read carrying the
  same items — a poll whose traffic timestamps moved, a reordered JSON object, a heartbeat, a
  linked-app count that did not change — writes no node at all, and an open *Details* or *Why?*
  panel, a typed answer with its text, caret and focus, and a card moving between *Needs you* and
  *Latest* all survive it. Only an item the first list did not carry enters with the `rise`
  animation (`.card.is-new`, cleared on `animationend`, still under reduced motion); history and
  reconnects never replay it. A read that fails keeps the last messages and adds one short line,
  a first read that fails says it is still loading rather than confirming an empty Feed, a
  snapshot a newer frame has overtaken is dropped, and a Feed that has been live never falls back
  to preview samples. `feed.redraw()` stays for a caller with no targeted update; it is
  idempotent, so it cannot restart the animation.
- The desktop app announces the feed (ADR-0038 point 4, #629; `desktop/inbox.js`): it reads
  `GET /_local/feed` as the owner every 5 s and shows each new pending question or delivered
  notice once as a PPMA notification. A connector's notice is in the feed too, and the connector
  shows it through `desktop/notices.js` with its command id. Both paths claim that id, so it is
  shown once (#738) (the first look announces nothing; the ids seen are
  kept per space, so a restart repeats nothing and a notice delivered late is still news; more than three at once become two and "N more").
  A click opens the window and tells the page the item's id over IPC (`ppmaShell.onOpenItem`), and
  the feed scrolls to that card. The notification never answers: the feed is the one place a question is answered.
  A new open question also opens the question window (ADR-0038 Amendment 1). The window's answer
  is posted to `/_local/feed/{id}/answer` as the owner, and a question answered, dismissed or
  expired in the feed closes its window. *Ask me later* keeps the item open and opens the window
  again in 10 minutes. A window the person closes on purpose — its × close mark, the Escape key
  or the OS close button — dismisses the question at once (`POST /_local/feed/{id}/dismiss` as
  the owner, once; a dismissal the feed did not take stays pending there, dismissable in PPMA):
  PPMA takes it as the person's ignore signal, never asks that question again (a dismissed ask
  counts as ended, #690), and the id's window never opens again; the app quitting closes without
  dismissing (#1043, ADR-0038 Amendment 3). A window nobody touches closes itself after
  3 minutes (`PPMA_ASK_IDLE_MS`) — not a dismissal and not *Ask me later*: the question stays
  pending in the feed, answerable there, and its window never opens again — and every window
  closes at its question's `expires_at` (the item carries it) even while the feed cannot be read;
  typed-but-unsent text keeps a window open (#1043, ADR-0038 Amendment 2). In the Core, a
  Commander-set `expires_at` for a `ui.ask` is capped at the expiry policy's lifetime for it, so
  a window's own clock never outruns the question's.
  This replaces the `notify` connector (#548), which #650 removes.
- The OS can hide PPMA's notifications while Electron still reports them shown (#891), and
  Electron cannot read that setting. So the owner checks (#908; `desktop/notifycheck.js`):
  Settings › Notifications (desktop app only) sends a test notification and asks "Did you see
  it?". On No, it offers the system's notification settings. A home card, "Can PPMA reach you?",
  shows while the answer is No, or not given yet once the feed has an item; the tray offers the
  check until the answer is yes. Detecting the setting itself needs native code (#908).

### 3.4 Imports — built into PPMA (#345, #354)

**Live.** PPMA serves these itself (`api/imports.py`); a bridge importer for app exports can serve
the same shapes later.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/_local/imports/formats` | — | `ImportFormat[]`: PDF, JSON, photos, notes |
| GET | `/_local/imports` | — | `ImportJob[]`, newest first |
| POST | `/_local/imports` | multipart: one or more `file` parts | `ImportJob` (202) |
| POST | `/_local/imports/{import_id}/again` | — | `ImportJob` (202): the same kept files read again as a new import (#530); 404 when the import is unknown |

```text
ImportFormat { format_id, label, extensions: string[], description }
ImportJob    { import_id, file_name, format_id, status: queued | importing | done | failed,
               detail, reasons: string[], events: int | null, created_at, finished_at,
               can_read_again: bool }   # see "Read again" below
```

- **One upload is one import.** The picker takes several files at once (`multiple`); they go up in
  one request and become one import session, so batch intake reads them together. `file_name`
  lists their names.
- **An import never writes memory directly.** The importer is the app **`files`** (not the
  reserved `ppma`; its manifest is registered on the first import). It keeps each file in the
  data directory, content-addressed (`~/.local/share/ppma/files/sha256/<hex>`, owner-only), and
  posts on the one ingestion path (the doorbell behind `POST /v0/spaces/{space}/messages`, as
  `files`): `import.started`, one `import.item` per file with the file as a `ResourceRef`
  (`files://sha256/<hex>`, its media type, its name as `title`) and the name as `text`, then
  `import.finished`. The Core decides what to remember; `ppma.import_progress` and
  `ppma.import_finished` go to the `files` stream, and the job's status is read from the same
  session record.
- **The agents read the files.** An `import.item`'s resource becomes an attachment of the batch
  questions; `_media.resolve_attachments` resolves `files://` through the file store and inlines
  the bytes (at most 20 MB, the upload limit): Claude Code gets an image or a PDF as a file it may
  `Read`, JSON and text inline (a text file over 256 KB also as a file). The OpenAI-compatible
  agent has no multimodal input yet: it sees text, and a binary is described, not shown.
- Status: `queued` (recorded, not chunked yet), `importing` (`detail`: "reading part N of M"),
  `done` (`events` files read; `detail` how many entries carry evidence from them), `failed`
  (`detail` says why). A finished import is listed after a restart and never runs again.
  `detail` is plain words for the owner (#611): "PPMA learned N things from these files" counts
  the entries this import touched (other events and imports add their own to *What PPMA knows*),
  and the parts PPMA's agent did not read are named with why ("PPMA's agent (openai) may not see
  health or personal details, so PPMA skipped part 1 of 1 of these files. Nothing was sent.").
  `reasons` keeps the Core's own failure text (the GUI shows it on hover).
- **Read again** (#530, #611): `can_read_again` is true for a `done` or `failed` import with parts
  that could not be read and kept files, unless a later import holds the same files (the same
  set of kept `files://` URIs) or reads it again (the server notes each read-again it posts, so
  the offer moves before the new session is even recorded). So reading again moves the offer to
  the new import at once, and it is offered again only if that read fails too; a read-again that
  ended before it was split into parts leaves the offer on the import it read. The files are
  looked up only while some import offers. The home card hides a row as soon as *Read again* is pressed and shows a one-line
  status; a failed request brings the row back.
- Refused before anything is posted: a file PPMA can't read (`415`), a file over 20 MB, more
  than 98 files or an upload over 100 MB (`413`). The `detail` names the file. Uploads to one
  space run one at a time, so two import sessions never interleave.
### 3.5 Privacy — flow policy and engine trust (#433, ADR-0033)

Until the ask-once inbox (#286) and the bridge's re-check (#137) exist, the owner sets flow policy
here. The page is the owner (ADR-0030): it sends the owner token as the bearer, like every area.
The space is `me` (`ppma.api.local.LOCAL_SPACE`).

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/v0/spaces/me/flow` | — | `FlowPolicy` (contract; the area's probe) |
| PUT | `/v0/spaces/me/flow/clearances/{label}/{target}` | `{level}` | `Clearance` (contract) |
| PUT | `/v0/spaces/me/flow/labels/{type}` | `{sensitivity}` | `LabelSetting` (contract) |
| GET | `/_local/flow/event-types` | — | `EventType[]` (local, loopback, owner) |
| PUT | `/_local/engines/{slot}/trust` | `TrustUpdate` | `EngineView` (local, setup token) |

```text
EventType    { app, app_name, type, description, declared: health|financial|personal|general|null }
TrustUpdate  { trust: local | approved-cloud | cloud | null, cleared?: label[] }
EngineView  += { trust, cleared, trust_source: owner | default }
```

- A pending flow's answer is `full` (the GUI button *Allow*) or `deny` (*Never*); `ask` puts a pair back
  to undecided. General information and information back to its own app need no clearance, so
  the page never asks about them.
- There is no "unset" for an owner's label (the contract has none); the select shows the
  owner's label, else the manifest's, else *Unlabelled* (counts as every sensitive label).
- Engine trust: `trust: null` drops the owner's pin, so the slot takes the install default
  (cloud, or `--agent-trust`/`--agent-clear`). `cleared` omitted takes the level's defaults.
  PPMA never infers `local` from an address (ADR-0033 decision 6). A pin stays across a model
  change and comes back when the slot switches back to a backend; after a switch to another
  provider the engine card says the previous choice was kept, with *Keep* (#789).
- Like engine settings, a privacy choice is never "saved" to a preview: writes need the live Core.

### 3.6 Backup and export — the Runtime's local reads (#464, ADR-0035)

**Live.** The page is the owner; both routes are loopback, owner-only, with the owner token as the
bearer and as `X-PPMA-Setup-Token`. The space is `me`.

| Method | Path | Returns |
|---|---|---|
| GET | `/_local/status?space=me` | its `backup` field: `BackupStatus`, `null` when backups are off (the area's probe) |
| GET | `/_local/export?space=me` | the space as a zip (`docs/specs/export-format.md`), `Content-Disposition` names it |

```text
BackupStatus { location, interval_s, last: {at, outcome: ok | failed, copy, ppma_version, error} | null,
               last_ok_at }
```

- **Export** fetches the zip with the owner headers and hands it to the browser as a download (a
  `blob:` link; the desktop shell shows its save dialog). The page says it is not encrypted before
  and after. In preview there is nothing to export: the button is off and nothing is fetched.
- **Backup** shows the last run (`ok`, or `failed` with its `error` and the `last_ok_at` copy that
  stands), how often PPMA checks, and the location. `null` says the backup is off
  (`--backup-dir none`, or the in-memory `fake` profile). No stand-in data in preview.
- **Same disk.** A copy on the disk that holds the data directory does not survive that disk
  (ADR-0035 §2 point 6). In the desktop app the page asks the shell
  (`window.ppmaShell.backupDisk(location)`: `{same_disk, movable, reason}`; same disk = the
  directories share a device number with `~/.local/share/ppma`, a folder not made yet counting
  as its parent's) and warns when it is. `same_disk` is `null` (unknown) when the location's
  folder and its parent are both missing (an ejected volume), when the location is itself a
  missing entry of a folder that holds mount points (`/Volumes/X`, `/mnt/X`, `/media/<user>/X`),
  or when the shell did not start the
  PPMA it talks to (that one may run with another `--data-dir`); the page then shows the general
  hint, as in a browser, where it says what a same-disk copy means and names `--backup-dir`.
  When the backup can't be moved, the page shows the shell's `reason`.
- **Move** (desktop only, `window.ppmaShell.moveBackup()`): a folder picker; the backup goes into
  a `ppma-backup` folder inside the chosen one (PPMA makes its backup root owner-only, which must
  not happen to a disk's root). The shell refuses a folder inside the data directory, one it
  can't write (checked without creating anything), and any move while `PPMA_BACKUP_DIR` is set (it outranks `desktop.json`) or while
  the PPMA it talks to is not its own sidecar; otherwise it writes `backup_dir` into
  `desktop.json` (other keys kept; the sidecar's `auth` written if missing) and restarts the
  sidecar with `--backup-dir`. If PPMA does not come back (a failed start, or the restart
  throwing), the old folder is put back, PPMA restarted with it, and the new folder removed if
  it is empty (`desktop/backup.js` `applyMove`). The old copy stays where it was; the first run at the new place makes a
  fresh copy.
- Restore is not a button: `ppma restore` needs the server stopped and an empty data directory
  (ADR-0035 §2 point 7), so the page names the command.

- Open (#345): import exports of other apps as their own events (the bridge, #137), progress
  within a big file, undo per import, a stable id per file so a re-import dedupes.

### 3.6a About PPMA — the API's read of the build (#1314)

Loopback and owner-only like every `/_local` read. Names and versions only: no path, key or token.

| Method | Route | Response |
|---|---|---|
| GET | `/_local/about` | `About` (the area's probe; preview shows sample values with `?sample=1`, nothing otherwise) |

```
About { version, commit: str | null, install: { channel, ref, version, commit } | null,
        contracts, os: { name: "macOS" | "Windows" | "Linux" | …, version }, arch, python }
```

`version` is `build_version()` (ADR-0021 Amendment 13), never parsed by the GUI. `install` is the
tool environment's `install.json`, written by `scripts/install.sh` and, since #1315, by
`scripts/install.ps1` on Windows; `null` for a run from a checkout.

### 3.7 Timezone — the Core's per-space setting (#668)

PPMA writes times for the user in their timezone. On every load the page reports the browser's
zone (`Intl.DateTimeFormat().resolvedOptions().timeZone`), so PPMA follows the user when they
travel; Settings → *Timezone* offers *Automatic (detected: X)* or one pinned zone, which wins over
detection. The page shows its own times in the pinned zone, else the browser's. Loopback, owner,
space `me`; an unknown IANA name is a 422 and commits nothing.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/_local/timezone` | — | `UserZone` (the area's probe) |
| POST | `/_local/timezone/detected` | `{zone}` | `UserZone` (a zone already held commits nothing) |
| PUT | `/_local/timezone` | `{zone}` (`null`: automatic) | `UserZone` |

```text
UserZone { zone, source: pinned | detected | default, detected, detected_at, pinned, pinned_at }
```

`default` is the host's zone (`TZ`, else `/etc/localtime`; `bootstrap.host_zone`), UTC when
neither names one.

### 3.8 Who holds the work — the Core's take_open policy (#735, ADR-0039)

*Configure app* → an app's details → *Work in this app*. The north contract's owner routes
(docs/contract.md §8), space `me`, with the owner token as the bearer, like Privacy's flow routes.
An app the policy does not list (no manifest yet) shows `default_take_open`, unpinned, and no
`acts_as` line. Once the Core accepts a pin, the row shows that choice as pinned (`set_at` from
the answer when it carries one).

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/v0/spaces/me/holding` | — | `HoldingPolicy` (the area's probe) |
| PUT | `/v0/spaces/me/holding/{app}` | `{take_open: boolean}` | `TakeOpenSetting` (now pinned) |

```text
HoldingPolicy   { space, default_take_open: boolean, apps: TakeOpenSetting[] }
TakeOpenSetting { app, take_open: boolean, pinned: boolean, set_at, acts_as: user | own_account | null }
```

`take_open: true` is a teammate (*Take open work*), `false` a delegate (*Only what I hand
over*); `acts_as` reads "PPMA acts as you" or "PPMA acts as its own account". Preview shows the
choice disabled and sends nothing.

### 3.9 Proactivity — the Core's dial (#820)

Settings → *Proactivity*. Loopback, owner, space `me`, like Timezone. The Core snaps a value to
the nearest stop (`core/proactivity.py`): Off 0, Quiet 0.25, Balanced 0.5 (the default), Active
0.75, Eager 1. Each change is one decision; a value outside `[0, 1]` is a 422 and commits
nothing. What a stop changes: ARCHITECTURE.md (*The proactivity dial*) and the prompts doc §5.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/_local/proactivity` | — | `Proactivity` (the area's probe) |
| PUT | `/_local/proactivity` | `{value: number}` | `Proactivity` (now pinned) |

```text
Proactivity { value, level: off | quiet | balanced | active | eager, pinned, set_at,
              levels: [{value, level, summary}], window_days,
              counts: {asks, notifications, actions, missions, held} }
```

`counts` covers the last `window_days` (7): `ui.ask` commands, `ui.notify` and
`ui.deliver_brief`, every other command, missions dispatched, and the wakes the dial held with no
model call. Preview shows Balanced, the slider disabled, and sends nothing.

## 4. Not in v0

Native OS notifications for urgent cards (#285 follow-up), *Why?* on a statement in "What PPMA knows",
engine routing / budgets (#156, #157), onboarding beyond the empty state,
Signed `.dmg` and CI-built Windows installer (#284 step 2). The Windows one-step installer
(`scripts/install.ps1`, #336) places the Electron desktop shell and PPMA GUI in a native
`PPMA.exe` runtime, creates Start menu and desktop shortcuts, and runs `ppma serve` as its sidecar.
The unsigned local install can be removed with `scripts/install.ps1 -Uninstall`; settings and data
are kept.
