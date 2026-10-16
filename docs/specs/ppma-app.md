# PPMA app: the GUI shell and the seams it expects

Status: shell built (feed, model setup, linked apps, import), backends pending. Tracker #283.
Screens: #286 feed, #287 model setup, #288 apps, #345 import. Backends: #289 HyperAgent v0 (PR #325),
#290 bridge v0, #137 bridge inbox. Shell decision: ADR-0027. Install: #284 (`scripts/install.sh`).

This page is the target for the developers wiring HyperAgent and the bridge into the app: **make
these routes answer with these shapes, and the GUI works with no GUI change.**

## 1. What the user sees

| Screen | How you get there | What it does |
|---|---|---|
| **Feed** (home) | opening PPMA | PPMA's notices, questions and briefs, newest first, questions that need you on top. Answer, dismiss, "Why?". Empty state on day one: "PPMA is listening" + *Link your apps*. |
| **Configure your model** | gear (bottom-left) → first item | Main agent: *Claude Code*, *Codex*, *opencode* (logged-in local CLIs) or *API: URL + API key* (+ model). Save, Test connection, status light. Checkbox *Include a System-1 model* → its own URL + key + model. |
| **Link your apps** | gear → second item | Gray dashed `+` tile. `+` lists compatible apps (this computer, network, bridge connectors) or *Add by address*. Each linked app is a tile with a light: 🟢 connected, 🟠 disconnected, 🔴 not supported. Tile → details, Unlink. |
| **Import** | gear → third item | A dashed drop zone (or *choose a file*) and the formats PPMA reads (calendar, spreadsheet, notes, PPMA backup), then past imports with status (queued / importing / done / failed) and how many facts came in. |

The title bar shows **Connected / Partly connected / Preview**: how many of the three areas below
a live backend answered (hover for which): engines, apps, feed and imports.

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
- Errors from a live route are shown in plain words: the JSON body's `detail` string is displayed
  as is, so write it for a user.

## 3. The seams

PPMA itself already serves three local observation reads under the same prefix (`/_local/ledger`,
`/_local/status`, `POST /_local/settle`; docs/contract.md §11, ADR-0031); the GUI doesn't use them.

All routes are PPMA's **local** API (`/_local/*`), not the north contract: loopback only, same
origin, `X-PPMA-Setup-Token` required (PR #325's rules apply to all three areas). Responses are
JSON with `Cache-Control: no-store`.

### 3.1 Engines — HyperAgent (#289, PR #325)

Built against PR #325 as it stands; nothing new is asked of it except the two kinds below.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/_local/engines` | — | `EngineView[]` (one per slot: `main`, `system1`) |
| PUT | `/_local/engines/{slot}` | `EngineUpdate` | `EngineView` |
| POST | `/_local/engines/{slot}/test` | — | `EngineView` with `status` `works`/`failing` |

```text
EngineView   { slot, kind, base_url, model, has_api_key, status, detail }
             status: not_configured | untested | works | failing
EngineUpdate { kind, base_url?, model?, api_key?, clear_api_key?, allow_insecure_http? }
             kind: claude-code | codex | opencode | openai | null (disconnect)
```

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

### 3.3 Feed — bridge inbox (#137, #286; proposed here)

The shapes are the health suite's mega-entrance feed (`apps/megaentrance/ui/src/api.ts`), so the
inbox can move into the bridge unchanged.

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/_local/feed` | — | `FeedItem[]`, oldest first |
| GET | `/_local/feed/events` | — | SSE; each `data:` frame is the whole `FeedItem[]` |
| POST | `/_local/feed/{id}/answer` | `{answer, option_index}` | `FeedItem` |
| POST | `/_local/feed/{id}/dismiss` | — | `FeedItem` |
| GET | `/_local/feed/{id}/why` | — | `Explanation` (north contract `explain`) |

```text
FeedItem { id, kind: notification | question | brief, title, body,
           status: pending | answered | dismissed | expired | delivered,
           severity: info | warning | critical, decision_id, created_at,
           options: string[] | null, allow_free_text, link, answer: {answer, option_index} | null }
```

- The inbox is an ordinary app to PPMA (#137): it receives `ui.notify` / `ui.ask` commands on its
  stream, turns them into `FeedItem`s, and reports `command.outcome` (answered → executed with the
  answer; dismissed → `dismissed`; expired → `expired`). The GUI only reads the result.
- The GUI reads the stream with `fetch` (not `EventSource`, which can't send headers), so the
  `X-PPMA-Setup-Token` header goes along like on every other route. Heartbeat comments are fine.
  If the stream drops, the GUI polls `GET /_local/feed` every 5 s and reconnects.

### 3.4 Imports — bridge (#345; proposed here)

| Method | Path | Body | Returns |
|---|---|---|---|
| GET | `/_local/imports/formats` | — | `ImportFormat[]` |
| GET | `/_local/imports` | — | `ImportJob[]`, newest first |
| POST | `/_local/imports` | multipart: `file`, optional `format_id` | `ImportJob` (202) |

```text
ImportFormat { format_id, label, extensions: string[], description }
ImportJob    { import_id, file_name, format_id, status: queued | importing | done | failed,
               detail, events: int | null, created_at, finished_at }
```

- **An import never writes memory directly.** The importer is an app like any other: it turns the
  file into events and posts them on `POST /v0/spaces/{space}/messages` (invariant 2), keeping
  each fact's original time as `occurred_at` and a stable id per upstream item, so a re-import
  dedupes. That is the bridge's history backfill (#137); the Core decides what to remember.
- `events` is how many facts the import posted; `detail` says why it failed in plain words.
- The GUI sends the file as `multipart/form-data` with the setup token header; `accept` on the
  file picker comes from `formats`.
- Open (#345): v0 formats, progress for big files, holding proactive actions on backfilled facts,
  undo per import (provenance makes it possible).

## 4. Not in v0

Native OS notifications for urgent cards (#285 follow-up), "What PPMA knows" (memory views),
engine trust levels / routing / budgets (#156, #157, #159), onboarding beyond the empty state,
Windows installer and a signed `.dmg` (#284 step 2).
