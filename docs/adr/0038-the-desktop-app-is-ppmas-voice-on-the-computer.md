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
    pending and is shown again in ten minutes. Closing the window is silence, never a refusal
    (Amendment 3: a close on purpose is a dismissal).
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

## Amendment 1 (Accepted 2026-10-19, owner; #738): every message to the user reaches every place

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
   A connector also shows its notices through `/v1/notify`, and the feed lists the same
   command. So the connector passes the command id (`ref`; `Asker.notify(..., ref=)` in the App
   SDK), and the feed watcher and the notices service share one claim per id. Whichever path comes
   first shows the notification; the other shows nothing.
4. **The question window for what needs an answer.** A pending feed question also opens the
   question window. The window answers through the feed (`POST /_local/feed/{id}/answer` or
   `dismiss`, as the owner). An answer given in the feed, or one that expires, closes the window.
   *Ask me later* closes the window and keeps the item open in the feed, and the window shows
    again in ten minutes. Closing the window is still silence (Amendment 3: a close on purpose is
    a dismissal). A notification still never
   answers.

Points 1–2 are built in the Core PR for #738 (#743), and points 3–4 in its desktop PR.

## Amendment 2 (Accepted 2026-10-21, owner; #1043): an unattended window goes away by itself

Context: a "PPMA has a question" window was left unanswered on purpose and was still open many
minutes later (the owner, real use). A window only closed when the feed said its question was no
longer open, so while the feed could be read it stayed up until answered, dismissed or expired —
up to 24 h — and while the feed could not be read (PPMA restarting, no owner token) it could not
close at all.

1. **Idle close.** A question window with no interaction closes itself after three minutes
   (`PPMA_ASK_IDLE_MS`, ms). That is neither a dismissal nor *Ask me later*: nothing is posted,
   the question stays pending in the feed (answerable there), and no window opens for that id
   again. Typed-but-unsent text keeps the window open: the page reports the typing over the
   window's IPC (`ppma-ask:activity`), and the watcher holds its close.
2. **Expiry close without reads.** The feed item carries the question's `expires_at`, and the
   window closes when that time passes, even while the feed cannot be read at all.
3. **The Core caps what the Commander may set.** A Commander-set `expires_at` for a `ui.ask` may
   not exceed the expiry policy's lifetime for it (24 h by default): a model may shorten a
   question's life, never stretch it.

## Amendment 3 (Accepted 2026-10-22, owner; #1043): closing the window on purpose is a dismissal

Context: closing a question window was silence (point 2, Amendment 1 point 4), so a question
dismissed by closing its window stayed pending in the feed until it expired — up to 24 h — and
silence never told the Core the person had chosen to ignore it; the question could not be asked
again either way (#690), but PPMA kept it open and the feed kept it pending for nothing.

1. **A visible close mark.** Every question window has a × (top right; the Escape key does the
   same), labelled "Dismiss this question", saying on hover that PPMA will not ask it again.
2. **The OS close button means the same.** A window the person closes is a dismissal: the shell
   settles the ask as `dismissed`, and the watcher dismisses the feed question at once
   (`POST /_local/feed/{id}/dismiss` as the owner, once) — the person's immediate ignore signal.
   A dismissal the feed did not take stays simple: the question stays pending in the feed,
   dismissable there, and that id's window never opens again.
3. **Only the person's close is a dismissal.** The unattended close (Amendment 2), the expiry
   close, a question answered or dismissed in the feed, *Ask me later*, the "Received"
   auto-close and the app quitting each close the window without dismissing. A connector's
   question window dismisses the same way; its connector is told `{status: "dismissed"}`.

## Amendment 4 (2026-10-27, owner in #1607/#1650): an app's own confirmation is in the feed too

Context: point 5 kept an app's confirmation (its execution policy said "ask" before running a
command PPMA sent) the app's alone, shown only in the connector's borrowed question window. On
2026-10-27 an Obsidian update on Windows waited unseen until it expired: Obsidian had no
confirmation loop, and off macOS no connector could ask at all (#1607). #1607 gave every connector
the App SDK's one loop (`ppma_bridge.sdk.confirmations.Confirmer`) and the desktop window on every
OS, but a window closed, timed out or never shown still left the owner no place to find the
decision. Amendment 1's rule is that anything needing a choice is in the PPMA panel and pops up,
in sync; confirmations were the one question outside it. The owner asked for it to be built
(#1650).

1. **Point 5 becomes:** app-side confirmations stay the app's *decision*; the feed shows them and
   carries the owner's answer back to the app. The Core never sees or relays the answer, and
   invariant 1 holds: the app's runtime records the outcome (`path: asked`), rechecking the
   deadline and running the command at most once, as for a window's answer.
2. **The route, with no north-contract change.** Every App SDK app serves its pending
   confirmations on its pairing port (`GET /_ppma/confirmations`; `POST
   /_ppma/confirmations/{id}` with `allow`, `dont_allow` or `dismiss`). The bridge, which holds
   the pairing keys, relays them (`GET /confirmations`, `POST
   /apps/{app}/confirmations/{id}`), as it does for watched folders (#663). The feed lists each as
   a `confirmation` item naming its app, and `POST /_local/feed/{id}/confirm` (owner only) answers
   it.
3. **An answer is tied to the words the owner saw.** Each confirmation carries a digest of its
   heading, text and buttons. An answer whose digest no longer matches is refused (409): the owner
   looks again. An app that words its own question (Obsidian's diff) includes what the decision
   depends on, so a change outside a shortened preview still changes the digest.
4. **One answer closes every place.** A question window open for a confirmation settled some
   other way (answered in the feed, expired) closes itself within a couple of seconds: the
   connector gives up its request, which closes the window. A feed that cannot reach the bridge
   lists no confirmations rather than stale ones.
