# ADR-0038: The desktop app is PPMA's voice on the computer; notify retires

- Status: Accepted (owner, 2026-10-18, #629)
- Date: 2026-10-18
- Issues: #614, #621, #629; related #552, #599, #607, #609, #612
- Amends: ADR-0027 (the desktop shell also serves connectors' notices)

## Context

Three connectors (eventkit, code, notify) showed things to the person with `osascript`, each
with its own copy of `dialogs.py`. Using it as the owner showed two problems:

- **#614**: macOS attributes an `osascript` notification to Script Editor. The notification shows
  Script Editor's icon, and its *Show* button opens Script Editor's file browser instead of PPMA.
  A process can't fix this by itself. Only an app bundle can post notifications under its own
  name, and the PPMA desktop app is already one (`CFBundleIdentifier` set by `install.sh`).
- **#621**: `display dialog` puts the matter in the window title, which macOS crops ("PPMA wants
  to: Delete the pending review this connector c..."). The body holds raw `key: value` arguments
  and the dialog has two buttons. It can't say why PPMA asks or what a button will do.

Meanwhile PPMA's own app became an inbox app (#599, #607). The Commander sends `ui.*` to `inbox`
when a matter spans apps or `came_in` can't show it (#609, #612, ADR-0033 Amendment 2). That was
notify's job. #629 asks what notify becomes. The options were to retire it, to make it the inbox's
OS surface, or to keep it as a standalone app.

## Decision

1. **The desktop app hosts connectors' notices.** While it runs, it serves a loopback-only HTTP
   service (`desktop/notices.js`) on a random port with a random bearer token. Both are written
   to `~/.local/share/ppma-desktop/notices.json` (mode 0600, folder 0700), and the file is removed
   on quit. Routes: `POST /v1/notify` (shown as a PPMA notification; a click opens PPMA) and
   `POST /v1/ask` (a PPMA question window; the request stays open until the person acts or the
   question times out). The service is not part of the north contract. It is a local surface
   between this computer's connectors and this computer's PPMA app, like the bridge's pairing.
2. **The question window.** The title bar names only the kind of request (decision, question,
   update, needs attention), so the title is never cropped. The body holds the whole matter and
   its details, and long details scroll. *Why is PPMA asking?* shows the decision's `explain`.
   The shell reads it as the owner and never hands the token to the page. Each choice is a button
   that says what it does on hover or focus. *Ask me later* is always offered: the request stays
   pending and is shown again in ten minutes. Closing the window is silence, never a refusal.
3. **One asker in the App SDK.** `ppma_bridge.sdk.dialogs` holds the `Asker` protocol,
   `DesktopAsker` (the service above, with `MacAsker` as the fallback when the app is not running),
   `MacAsker` (`osascript`, values as argv; the kind as the title, the matter in the body) and
   `NullAsker`. Connectors import it and keep no copy of their own. `Confirmation` and `Question`
   carry `decision_id` and `space`, so a UI can offer *Why?*.
4. **notify retires once the inbox is on `main`** (#629 option 1). The inbox owns the answer to
   every `ui.*` sent to PPMA itself, so a question has one place that answers it. The desktop app
   announces new inbox items as PPMA notifications that open the item. A notification never
   answers a question itself. Until #607/#612 merge, notify stays and uses the shared asker.
   **Done (#629, 2026-10-18):** `desktop/inbox.js` reads `/_local/feed` as the owner every 5 s
   and announces each new open question or delivered notice once (the ids of the items seen are
   kept per space in `~/.local/share/ppma-desktop/inbox-seen.json`, so a restart repeats nothing); a
   click opens PPMA at that item. `connectors/notify` is removed in #650.
5. **App-side confirmations stay the app's.** When an app's execution policy says "ask", the app
   asks (ARCHITECTURE.md, the execution policy is app-side). A connector without a window of its
   own borrows the desktop app's question window, which names the app ("From Code").

Rejected: notify as the inbox's OS surface (#629 option 2). It would give one question two places
to answer it, and the desktop app already has PPMA's identity. A standalone notify (option 3) is
for a setup without the PPMA app. App development uses `--profile fake` and the suite's apps, so
nothing needs that setup.

## Consequences

- Notifications and questions carry PPMA's name and icon, and clicking them opens PPMA. Without
  the desktop app (CI, a headless box), connectors behave as before, through `osascript` or no
  dialogs.
- One copy of the dialog code to fix; the three connectors' `dialogs.py` and tests are gone.
- The notices token is a second local secret. It sits beside the setup token's rules: loopback
  only, file mode 0600, one per run, compared in constant time.
- Follow-ups: notify's removal (#650); #552 (asked
  commands nobody answers) can build on the shared asker.

## Amendment 1 (Proposed, #738): every message to the user reaches every place

Context: on 2026-10-18 three `ui.ask` went to the `code` connector (`came_in`, ADR-0033
Amendment 2). `code` cannot ask, so each came back `rejected` and the user never saw it. Its
`ui.notify` showed as a desktop banner but never in the feed. The owner: "anything to the feed
channel should be displayed in the PPMA panel, as well as a notification in notification center.
If it requires a choice or answer or any kind of actions, a pop up window as existing now should
just pop up to the user. [...] Make sure they are synced."

1. **The feed shows everything PPMA tells the user.** Every `ui.notify` and `ui.deliver_brief`
   PPMA issues to an app with a user is listed in the home feed once issued, whatever the app
   and whatever it answers. Each item names its `app`. (Before: only `megaentrance`, once
   executed, and `inbox`.)
2. **Every question is asked in the inbox.** In the owner's space the Core issues every `ui.ask`
   to `inbox`, whatever target the model named. It does the same for any `ui.*` its target does
   not list in `ui_commands`, and for the same commands in plan steps. The feed is the one place that can take its
   answer, so a question keeps one answer (point 4 above). This narrows ADR-0033 Amendment 2 for
   `ui.ask`; notices still go where the Commander sends them. No connector handles `ui.ask`
   itself today, so nothing is lost. App-side confirmations (point 5) stay the app's.
3. **Notification Center, once per item.** The desktop app announces each new feed item once.
   A notice to a connector is already shown by the connector through `/v1/notify`, so the feed's
   copy is not announced again. (First step: the watcher skips notices to apps other than
   `inbox` and `megaentrance`. Next: connectors pass the command id to `/v1/notify`, and the
   desktop app shows each command id once, whichever path comes first.)
4. **The question window for what needs an answer.** A pending feed question also opens the
   question window. The window answers through the feed (`POST /_local/feed/{id}/answer` or
   `dismiss`, as the owner). An answer given in the feed, or one that expires, closes the window.
   *Ask me later* closes the window and keeps the item open in the feed, and the window shows
   again in ten minutes. Closing the window is still silence. A notification still never
   answers.

Points 1–2 and the first step of 3 are built in the PR for #738. The rest of 3 and point 4 come
in the follow-up desktop PR.
