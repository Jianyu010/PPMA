# Click feedback in PPMA's GUI (#739)

Every button in PPMA's GUI (`src/ppma/api/gui_assets/`, served at `/app/`) and in the desktop
shell (`desktop/`) answers a click right away. The owner should never wonder whether a click
worked, even when a slow model call, an OAuth sign-in or a download is still running. This page
is the inventory: it lists each control, what it calls, how long that takes, and what the GUI
shows right away, while the work runs, and when it ends.

## 1. Rules

1. **Right away (under 100 ms, no network round trip):** the clicked control turns busy. It shows
   a spinner and an "…ing" label ("Sending…", "Connecting…", "Testing…"), is `disabled`, and is
   marked `aria-busy`. Controls that would clash with it are disabled but do not spin, so the
   spinner always marks the control that was clicked. A busy button stays readable (85% opacity,
   not the 50% of an ordinary disabled button).
2. **"Done" is the first step PPMA has confirmed, never the end of a model call.** A request
   or answer is done when the backend has taken it in (`POST` returns 202, a local ledger write of
   a few milliseconds). A setting is done when its write returns. A sign-in is done when the
   account is connected *and* the connector shows up to link. Whatever PPMA does after that shows
   as a status of its own ("PPMA is thinking about it…", "Answered above. PPMA is still deciding
   whether to act on it…"), not as a spinning button.
3. **Nothing vanishes.** Typed text stays in its box until PPMA has confirmed it. A sent request
   shows as a "Received" card as soon as the `POST` returns, without waiting for the next feed
   read. A failure keeps the text and says why ("Not sent: …").
4. **Bounded waits.** A send that PPMA has not confirmed within 15 s stops spinning and says so,
   keeping the text ("PPMA did not confirm this request in time… check the feed before asking
   again"). A reply has its own bounds, kept from #683/#686: 30 s to send and 90 s to be
   confirmed. A timed-out send is never retried automatically, because it may still land.
5. **Work outlives the panel that started it.** Closing a settings panel, or clicking elsewhere,
   never cancels a sign-in, a download, a link, a model test or a save. That work is tracked in
   `pending.js`, outside any panel. While it runs, the home screen shows a strip under the request
   box with a spinner (e.g. "Signing in to Gmail…", with an *Open* button back to the panel). When
   it ends after the panel has closed, the strip says how it went. A success clears itself after
   8 s unless it offers an action (e.g. "Gmail is ready to link." with *Link it*). A failure stays
   until it is closed. If the panel is still open, the panel shows the outcome itself and the strip
   says nothing more.
6. **One helper, not per-button code.** `js/pending.js` provides:
   - `spinner()`
   - `busyLabel(busy, idle, working)`: a button's children
   - `busyProps(busy)`
   - `pressing(button, working, run)`: for a button that is not redrawn
   - `track(key, {text, done, failed, action, visible}, run)`, with `setActivity`, `clearActivity`
     and `renderActivity`: work that outlives a panel

## 2. Inventory

Speed: **instant** means local only; **fast** means a local write (ms); **slow** means a model
call, the network, an OAuth sign-in, a backend restart, or a file transfer.

### Home screen: the feed (`js/feed.js`)

| Control | Calls | Speed | Right away | Done when | Success / failure / timeout |
|---|---|---|---|---|---|
| **Ask** (request box) | `POST /_local/requests` | fast. The answer is a model call, but it runs after the 202 (`Inbox._answer`). | text kept; button spins "Sending…" | the 202 | A "Received" card appears at once and the box empties. The card then spins "PPMA is thinking about it; its answer shows up here." When the answer card arrives: "Answered above. PPMA is still deciding whether to act on it…". When decided: "PPMA has looked at this." If the intake failed: "PPMA could not take this in." A failed send keeps the text and shows "Not sent: …". A 15 s timeout keeps the text and says the send was not confirmed. |
| Question **option** / free-text **Send** | `POST /_local/feed/{id}/answer` | fast | the options are replaced by a spinner and "Sending your reply…" | the 202, then the `command.outcome` in the feed | "Received. PPMA is acting on your reply: …", until the feed shows it answered. Failure: "Not sent: …", and a typed answer goes back into the box. Timeouts: 30 s to send, 90 s to confirm (#683/#686). |
| **Dismiss** | `POST /_local/feed/{id}/dismiss` | fast | spinner, "Dismissing this question…" | as above | "Dismissed. Waiting for PPMA to close it…"; then as above. |
| **Why?** | `GET /_local/feed/{id}/why` | fast read | the panel opens and spins "Loading the reasons…" | read returns | the reasons are shown, or the error. |
| **Details / Show less** | none | instant | the text expands or collapses | — | — |
| **Configure app** (empty state) | opens the panel | instant | the panel opens | — | — |

### Home screen: other cards

| Control | Calls | Speed | Right away | Success / failure |
|---|---|---|---|---|
| Set-aside card **Choose what it may see** (`blocks.js`) | opens Privacy | instant | the panel opens and scrolls to the engines | — |
| **Read again**, missed app events (`blocks.js`) | `POST /_local/events/read-again` | moderate | spins "Reading again…" and ignores a second click (it used to send two POSTs) | "Queued N app event(s)…" for 8 s / the error |
| **Read again**, import (`blocks.js`) | `POST /_local/imports/{id}/again` | moderate | optimistic: the row goes and "Reading X again." shows (already so) | the row comes back with the error |
| Orbit app bubble (`orbit.js`) | opens Configure app | instant | — | — |
| Usage warning **×** (`usage.js`) | localStorage | instant | hides | — |
| Home strip **Open / Link it / ×** (`pending.js`) | opens the panel / clears | instant | — | *Link it* opens Configure app on the app picker |

### Configure app (`js/apps.js`): the model the owner pointed to

| Control | Calls | Speed | Right away | Done when | Success / failure |
|---|---|---|---|---|---|
| App tile | none | instant | detail view | — | — |
| **+** (link an app) | `GET /_local/apps/available`, connectors | fast | picker opens: "Looking for apps…" | lists answer | — |
| Candidate app | `POST /_local/apps` | fast (the bridge handshakes with the app) | the row spins "Linking…" (strip: "Linking X…") | the POST returns | Success: back to the grid with the new tile, or "X linked." on the strip if the panel closed. Failure: the error inline or on the strip. |
| **Link** by address | same | same | button spins "Linking…" | same | same |
| Connector **Add** | `POST /_local/connectors/{app}` | slow when downloaded (signed download from the release) | the row spins "Downloading…" / "Adding…" (strip: "Adding Gmail…") | install returns | Success: the row becomes "Gmail added: Connect account", or the strip says so with *Open*. Failure: inline or on the strip. |
| **Connect account** | none | instant | the form opens | — | — |
| **Connect** (Gmail / Calendar) | `POST /_local/connectors/{app}/account`, then the bridge opens Google's sign-in | slow: it waits for the person in the browser | button spins "Connecting…" (strip: "Connecting Gmail…") | the account is **connected and the connector is listed** to link | While signing in, the row says "Signing in… You can close this panel: PPMA keeps waiting" and the strip spins "Signing in to Gmail…" with *Open*. Once connected: "Gmail signed in. Starting it…", then "Gmail is ready to link." with *Link it*. If Google refuses: the reason, on the strip and in the row. If the status can't be read for 12 s, or the connector is not listed within 60 s of sign-in: a failure with *Open*. Closing the panel or clicking elsewhere does not stop any of it (`followSignIn`). |
| **Cancel sign-in** | `DELETE …/account` | fast | spins "Cancelling…" | returns | The row goes back to "Connect account" and the strip clears. |
| **Check again** | `GET …/account` | fast | disabled | read | the status shows |
| **Remove** | cancel, then `DELETE /_local/connectors/{app}` | fast | spins "Removing…" | returns | the row goes / the error |
| Take open work radios | `PUT /v0/spaces/{space}/holding/{app}` | fast | the chosen radio shows checked (already so) | returns | "PPMA may now take open work in X." / the error |
| Folder **Add** / **Remove** | `POST …/folders`, `…/folders/remove` | fast | disabled | returns | list updates / the error |
| **Unlink** | `DELETE /_local/apps/{id}` | fast | spins "Unlinking…" | returns | back to the grid / the error |

### Configure your model (`js/model.js`)

| Control | Calls | Speed | Right away | Success / failure |
|---|---|---|---|---|
| **Test connection** (saved settings) | `POST /_local/engines/{slot}/test` | **slow**: a real model call with retries | spins "Testing…" (strip: "Testing your main agent…") | Inline: "Connected. PPMA can think with this model." or the engine's detail. If the panel closed: "Your main agent works." or "…test failed" with the detail and *Open*. |
| **Test connection** (unsaved draft) | `POST /_local/engines/{slot}/probe` | **slow** | same | Inline, as before. If the panel closed: "The new … settings work. Open Configure your model to save them." (the draft itself is gone with the panel). |
| **Save** | `PUT /_local/engines/{slot}` (plus the keychain) | fast; the OS may prompt | spins "Saving…" | "Saved. Test the connection…" / the error; on the strip if the panel closed |
| **Find available models** | `GET /_local/engines/models` | slow (runs the CLI) | spins "Finding models…" | the list / "enter a model ID" |
| **Include a System-1 model** (turning it off) | `PUT /_local/engines/system1 {kind:null}` | fast | The checkbox is disabled and "Turning System-1 off…" spins. It used to hide the card and say nothing. | "System-1 disabled." / the card comes back with the error |
| Dispatch agent checkboxes | `PUT /_local/engines/dispatch/{id}` | fast | the box shows the new state, the others are disabled | the error under Dispatch |
| Update / Cancel / Backend select / Refresh saved settings / usage presets | none, or a fast read | instant | — | — |

### Privacy (`js/privacy.js`)

| Control | Calls | Speed | Right away | Success / failure |
|---|---|---|---|---|
| Clearance select (Ask me / Allowed / Never) | `PUT …/flow/clearances/{label}/{target}`, then reread | fast | The select **keeps the new choice** with a spinner; it used to jump back to the old value while saving. | "PPMA may now use…" / the old value comes back with the error |
| Event-type sensitivity select | `PUT …/flow/labels/{type}` | fast | the same: keeps the choice, with a spinner | "PPMA now treats X as …" / the error |
| Pending **Allow / Never / Allow all / Never for all** | the clearance PUTs | fast | disabled | message |
| Engine trust **Save / Keep** | `PUT /_local/engines/{slot}/trust` | fast | **Save** spins "Saving…" | message |

### Import, Backup, Timezone, Proactivity, Notifications

| Control | Calls | Speed | Right away | Success / failure |
|---|---|---|---|---|
| Import drop zone / choose files | `POST /_local/imports` (multipart) | slow-ish (upload) | spins "Sending…" | New: "Sent X. PPMA is reading it; progress shows below." Each job then polls Queued → Importing → Done. On failure, the error. |
| Import job **Read again** | `POST /_local/imports/{id}/again` | moderate | **this** button spins "Reading again…"; it used to be the drop zone that said "Sending…" | list refresh / the error |
| **Export as zip** | `GET /_local/export` | slow | spins "Exporting…" | "Saved NAME…" / the error |
| **Move to another disk…** | IPC `ppma:move-backup` (folder dialog, then a backend restart) | slow | spins "Moving… PPMA restarts" | "PPMA restarted and now backs up to…" / the reason |
| Timezone **Save** | `PUT /_local/timezone` | fast | spins "Saving…" | "PPMA now writes times in X." / the error |
| Proactivity dial / stops | `PUT /_local/proactivity` | fast | the dial moves, disabled | "Proactivity is now X." / it snaps back with the error |
| **Send a test notification** | IPC `ppma:notify-test` | fast | spins "Sending…" | "Did you see it?" / "can't show notifications" |
| **Yes, I saw it / No**, **Open notification settings** | IPC | fast | — | the step moves on |

### Desktop shell (`desktop/`)

| Control | Calls | Speed | Right away | Done when | Success / failure |
|---|---|---|---|---|---|
| Question window **option** / **Send** (PPMA's own questions, `inbox.js`) | IPC `ppma-ask:answer` (now `invoke`), then `POST /_local/feed/{id}/answer` | fast | The button spins "Sending…", every control locks, and the footer says "Sending your answer to PPMA…". Before, the window closed at once and the POST ran unseen. | the feed took the answer | Success: "Received. PPMA acts on your answer; it shows in PPMA's feed.", then the window closes after 1.2 s. If not taken: the window stays, says why, and the buttons work again. If the person then closes it, that is a dismissal (the × row). |
| Question window, a connector's question (`notices.js`) | IPC, then the HTTP reply to the waiting connector | instant | the same spinner, briefly | the connector has its reply | the window closes |
| **×** (top right) or **Escape**; the OS close button | IPC `ppma-ask:answer` `{dismiss: true}`, then `POST /_local/feed/{id}/dismiss` once | fast | the × spins "Closing…", every control locks | the window closes at once | PPMA dismisses the question (its immediate ignore signal): it is never asked again and its window never opens again. If the feed could not be told, the question stays pending in the feed, dismissable there (#1043). Not a dismissal: the unattended close, the expiry, a question answered or dismissed in the feed, *Ask me later*, "Received", the app quitting. |
| **Ask me later** | IPC | instant | "Closing…" | — | it closes and opens again in 10 minutes |
| No interaction for 3 min (`PPMA_ASK_IDLE_MS`), or the question's `expires_at` passes (PPMA's own questions; a connector's window keeps the connector's `timeout_s`) | none (automatic) | — | — | the window closes itself | idle is not *Ask me later*: the question stays pending in the feed and its window never opens again; unsent text holds it, and the clock restarts at each keystroke (#1043) |
| **Why is PPMA asking?** | IPC `ppma-ask:why` | fast | "Loading…" | read | the explanation |
| Tray **Update to the newest…** | detached installer | minutes | the item says "Updating PPMA…" | the app restarts | an error dialog |
| Tray **Allow / Disable unisolated CLI** (Windows) | backend restart | slow | the item is disabled | the window reloads | an error dialog |
| Tray **Open PPMA**, **Check that PPMA can notify you…**, **Open at login**, **Quit** (the startup screen has no controls) | local | instant | — | — | — |

## 3. Not done here (follow-ups)

- **"My next action is…" on a request card.** The card can say *received*, *answered* and
  *decided*. It cannot yet say *what* PPMA decided ("Next: adding a reminder to Calendar"),
  because the feed's request item carries only `working | done | failed`. That needs the Core's
  decision kind on the request item (`Views.decided_on`), which is a Core/view change, so it is
  left to its own issue.
- **Tray actions** (Update, unisolated CLI) give feedback only in the tray menu, which the owner
  rarely has open. A notification when they finish would close that gap.
- **Draft model probe after the panel closes**: the strip reports the result, but the unsaved
  draft itself is gone. Keeping drafts across panels is a separate change.
