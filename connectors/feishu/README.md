# Feishu / Lark — workspace messages, and sends only after you allow each one

The standalone `feishu` connector makes one Feishu (China) or Lark (international) app into a PPMA
app: it reads the text messages of the chats the app belongs to, and it can send **one approved
plain-text message at a time** into a chat it has observed (PPMA#1524, PPMA#995).

It runs on its own, on the App SDK (`ppma_bridge.sdk`), and imports only `ppma_contracts` and the
SDK. It declares `acts_as: own_account`: a Feishu app posts as its own bot identity, **never** as
the person who installed it, so PPMA never presents an outbound message as the user's own words.

## Register the app once

1. In the Feishu open platform (or Lark developer console) create a **self-built app** in the
   workspace. Copy its **App ID** and **App Secret**.
2. Add the app to the chats it should read and write: a bot can only see and post in a chat it was
   added to. There is no way for this connector to join a chat on its own.
3. Grant only these permissions, and request nothing else:
   - `im:chat:readonly` — list the chats the app is a member of;
   - `im:message:readonly` — read their message history;
   - `im:message:send_as_bot` — send as the app's own bot identity.
4. Publish a version of the app in the workspace and have the tenant's administrator approve it,
   so the installation and its permissions take effect for that workspace.

The app is installed by the tenant and acts only there. It authenticates as itself with a
**tenant access token** minted from the App ID and App Secret — the two values in the OS keyring.
It never asks for a user access token, an impersonation scope, or a contact or directory scope: it
reads chats, not people.

`feishu` and `lark` are separate open platforms: register an app in each region you use and run
one connector per region with the matching `--base`. A chat, a message and a token never cross
between them.

### Events, not subscriptions

This connector does **not** use Feishu's event subscriptions, a callback URL or a long-connection
event channel, and it asks for no event-subscription scope. It polls the message history of chats
the app belongs to on a durable per-chat cursor. That keeps the integration to three read/send
scopes and means no inbound webhook is exposed; the cost is the poll interval (30 seconds by
default) before a new message is seen.

## Run it

```bash
printf '%s\n' "$APP_ID"     | uv run --project connectors/feishu ppma-feishu --set-app-id
printf '%s\n' "$APP_SECRET" | uv run --project connectors/feishu ppma-feishu --set-app-secret
uv run --project connectors/feishu ppma-feishu            # then Link Feishu / Lark in PPMA
```

The app id and secret go to the OS keyring (`ppma-feishu` service) — the same connector credential
store the other standalone connectors use — never to PPMA, a model, a log or the connector's
database; `PPMA_FEISHU_APP_ID` and `PPMA_FEISHU_APP_SECRET` are an explicit override for a headless
host, and the environment is read, not stored. `--forget-credentials` deletes both halves.

`--base feishu` (the default) talks to `open.feishu.cn`, `--base lark` to `open.larksuite.com`.
One process talks to exactly one of them: the choice names the region once, on the command line.

`--check` prints a counts-only report (chats, messages, pending sends) and mints one token to prove
the credential; it sends nothing. `--no-dialogs` never opens a dialog (every send then waits in
PPMA's Inbox instead). On macOS, `--login on|off|refresh` keeps it running at login; elsewhere,
start it yourself.

## Read an explicitly shared document

The read-only `feishu.read_document` tool accepts an HTTPS `/docx/<token>` link in the
configured region and returns up to 20,000 characters of plain text with its source URL and a
`truncated` flag. It does not read wiki links, spreadsheets, rich formatting or attachments. It
never discovers or imports a drive automatically. Ask PPMA to read a specific link.

The app needs Feishu's document-read API scope and access to the specific document as an
application; the owner's own access does not grant the application access. Publish the app's
updated permissions and use the document's **Add document app** control to share it. The provider
may refuse access according to the document's settings. See [Feishu's document API](https://open.feishu.cn/document/server-docs/docs/docs/docx-v1/document/raw_content).
This feature has offline coverage; an actual tenant access check is still needed.

## What it sends, and what it never sends

`feishu.send_text` has `effect: send`: **PPMA always asks before running it**, and no learned or
pinned threshold can lower that (docs/contract.md §6, PPMA#1033). The question is shown in the
PPMA desktop app (with macOS dialogs as the fallback there) and names the chat and, as a separate
field, its id; the workspace that chat belongs to (stating it when that differs from the
connector's binding); the `personal` label this connector declares for everything it reads; and
the **exact text** as a JSON string literal, so its own newlines, Unicode line separators and bidi
controls are spelled out rather than posing as fields or reordering a line. It also carries the
command's deadline. *Don't allow*, letting it
expire, or a command that is no longer pending sends nothing. No send ever runs without that
per-action answer.

The connector sends **plain text only**. Markdown, post/rich-text, interactive cards, files, media,
threads and reply-to threading are not sent and are not silently approximated as text: there is no
argument that could carry them (`extra="forbid"`), and non-text inbound messages are likewise not
read (see below). The budget for one chat is at most 4 000 characters per message, one message per
second, and 20 messages in a rolling hour. Feishu does not meter a per-message price for these
calls, so the rate ceiling *is* the cost budget: it bounds what one compromised or looping PPMA
install can post.

Beyond the approval, the connector refuses — before any network call — an argument set that is:

- not exactly `{chat_id, text}`, or a chat id that is not `oc_`-shaped;
- empty or whitespace-only, longer than 4000 characters, carrying a NUL, or addressing everyone
  (`@all`);
- a chat this connector has **not observed** — it never writes to a chat id it did not learn from
  the provider;
- a chat in another workspace than the one the connector is bound to;
- beyond the per-chat ceiling: one message per second, and at most 20 in a rolling hour.

## No double sends, and no false "sent"

- The message carries the command id as the provider's `uuid` idempotency key, so the provider
  itself collapses a repeated request into the same message.
- An attempt row (`feishu_sends`) is written **before** the message can leave, and named with the
  provider's message id when it answers.
- If the answer is lost (a timeout, a 5xx, a dropped response), PPMA does **not** retry blindly.
  Recovery reads the chat's history and looks for the app's own message with this command's text,
  inside a two-minute clock-skew window: exactly one match is `executed`; none, or several, is
  `failed` with a bounded `Blocked: …; it was not sent again` detail. The v0 North contract has
  no `unknown` or `blocked` status, so `failed` is its terminal "needs a human" answer and the
  `Blocked:` detail is what the Inbox shows. An ambiguous send is never reported as executed.

The provider error taxonomy is fixed and never quotes a response body or a token:

| Situation | The connector's answer |
|---|---|
| expired/mismatched tenant token (`99991661/99991663/99991668`) | mint once more, then `AuthError` → the connector reports itself disconnected |
| app id or secret refused (`10003/10014/10015`), HTTP 401/403 | `AuthError` |
| frequency limit (`429`, `99991400/99991401/230020`) | `RateLimited`, honouring `Retry-After` (capped at 60 s) |
| chat not found, app not in the chat, no permission (`230002/230013/230027`) | `RefusedError`: no message was created, so the command is refused, not reconciled |
| HTTP 5xx, timeout, transport failure, any other code | `ProviderError`: for a send this is **ambiguous**, and only reconciliation decides |

## What it reads, and what it ignores

`feishu.message_received` is emitted once per text message per revision, with a stable revision
hash, the chat, the sender and (up to 10 000 characters of) the text. The event is labelled
`personal`. Per poll it reads at most 200 chats and 10 history pages per chat, from a durable
per-chat cursor committed together with the facts it produced.

- **The app's own messages are never events.** An echo is PPMA's output seen again; reporting it
  would let PPMA answer itself.
- Non-text messages (images, files, cards, post) advance the cursor without an event; they are not
  read in this version.
- The first workspace the connector sees is the one it is bound to. A message from any other
  workspace stops the sync and reports the connector degraded, rather than mixing two tenants.
- Unlinking and linking another PPMA installation clears what was reported, the cursors and the
  send attempts; the chats and the bound workspace — provider-side facts — stay. Pending sends
  stop with the old link.
- Unlink, revoke or `--forget-credentials` stops future API access: polling makes no request while
  no linked PPMA client is connected, and forgetting the credentials removes both keyring halves
  (revoking the app or its scopes in the workspace console stops it provider-side too). None of
  these deletes PPMA's own memory of what it already learned; only this connector's cursors and
  attempt rows are reset, so a later re-link reads the visible history afresh (#1060).
- The event type is declared `personal`, the strict label. PPMA's flow policy decides whether a
  piece of that information may reach the `feishu` target *before* a command exists; the connector
  can never widen a clearance, and its own send-time checks add the tenant, chat and quota gates
  below. A command PPMA withheld never reaches this app.

## Check it by hand (a throwaway tenant)

The offline suite (`uv run pytest connectors/feishu`) proves the behaviour against a fake provider
that speaks the same routes. A live check needs a throwaway workspace, because it posts a real
message; do not run it in a workspace with other people:

1. Register a throwaway app, add it to one test chat, grant the three scopes above, publish.
2. `ppma-feishu --check` → `credentials: true`, `token: true`.
3. Link it in PPMA; confirm the test chat's existing text messages appear once, and only once.
4. Ask PPMA to send a short message to that chat. Approve it in the Inbox, and confirm exactly one
   bot message appears — the text the approval showed, nothing else.
5. Ask again and choose *Don't allow*: no message appears.
6. Send a message from the app itself (or let step 4's message appear): it is **not** reported as a
   received message.
7. Stop the connector between the approval and its answer if you can, then restart it: the outcome
   is decided from the chat's history, and no second message appears.

Steps 1–3 need a tenant this repository's CI does not have; they are performed by hand, once, and
the result is recorded on PPMA#1524 — never claimed by the offline suite.
