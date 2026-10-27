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
4. Publish a version of the app in the workspace, so the permissions take effect for the tenant.

The connector never asks for a user access token, an impersonation scope, or a contact or
directory scope: it reads chats, not people.

## Run it

```bash
printf '%s\n' "$APP_ID"     | uv run --project connectors/feishu ppma-feishu --set-app-id
printf '%s\n' "$APP_SECRET" | uv run --project connectors/feishu ppma-feishu --set-app-secret
uv run --project connectors/feishu ppma-feishu            # then Link Feishu / Lark in PPMA
```

The app id and secret go to the OS keyring (`ppma-feishu` service), never to PPMA, a model, a log
or the connector's database; `PPMA_FEISHU_APP_ID` and `PPMA_FEISHU_APP_SECRET` are an explicit
override for a headless host, and the environment is read, not stored. `--forget-credentials`
deletes both halves.

`--base feishu` (the default) talks to `open.feishu.cn`, `--base lark` to `open.larksuite.com`.
One process talks to exactly one of them: the choice names the region once, on the command line.

`--check` prints a counts-only report (chats, messages, pending sends) and mints one token to prove
the credential; it sends nothing. `--no-dialogs` never opens a dialog (every send then waits in
PPMA's Inbox instead). On macOS, `--login on|off|refresh` keeps it running at login; elsewhere,
start it yourself.

## What it sends, and what it never sends

`feishu.send_text` has `effect: send`: **PPMA always asks before running it**, and no learned or
pinned threshold can lower that (docs/contract.md §6, PPMA#1033). The question shows the chat and
the exact text, with the command's deadline; *Don't allow*, or letting it expire, sends nothing.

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
  `failed` with a bounded detail. An ambiguous send is never reported as executed.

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
  send attempts; the chats and the bound workspace — provider-side facts — stay.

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
