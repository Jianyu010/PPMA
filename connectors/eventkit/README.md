# Calendar & Reminders (Mac) — the EventKit connector

Makes macOS Calendar and Reminders look like one PPMA app, `eventkit` (PPMA#402). It runs on the
App SDK (PPMA#549) and imports only `ppma_contracts` and `ppma_bridge`; PPMA never imports it.

## Use it

```bash
uv run ppma-eventkit --install-app   # writes and opens ~/Applications/PPMA Calendar Connector.app
```

macOS then asks once for Calendar and Reminders access. Allow both. The app wrapper is needed
because macOS 14+ shows the prompt only to an app that declares why it wants access; a plain
`uv run ppma-eventkit` from Terminal, an IDE or Claude is refused without a prompt (that process
inherits its host's declarations, which have none). Open the app again after a restart; it logs to
`~/Library/Logs/ppma-eventkit.log`.

Then open PPMA → *Link your apps* → **Calendar & Reminders (Mac)** → Link. Linking imports the last
30 days and the next 60 (events, open reminders, reminders completed in the last 30 days) as one
import session. After that it reports changes every 30 s (`--poll`).

`--check` prints what the connector can see and exits: access status, how many calendars and lists,
events in the window, open and recently completed reminders per list (keyed by the list's
identifier, with its title, so two lists named alike in different accounts count apart), and
whether the PPMA calendar and list exist. Without full access to calendars or to reminders it still
reports, with `null` for what it may not see, so the access status says what is missing. It is
read-only: it creates nothing, not even the PPMA calendar or list. It needs the app's access, so
run it through the app:

```bash
uv run ppma-eventkit --install-app --check   # opens the app once with --check, prints its report
```

This rewrites the app as the connector, opens a second instance with `--args --check`, waits for
it to exit, and prints the report that instance wrote to its own file (a running connector's log
lines stay out of it). If the check fails, no report is written and the command exits nonzero,
pointing at `~/Library/Logs/ppma-eventkit.log`. `--install-app` refuses `--fake`. With `--fake` (`uv run ppma-eventkit --check
--fake`) it reports on the in-memory store instead.

### Install it and keep it running

```bash
PPMA_CONNECTORS=eventkit sh scripts/install.sh   # with PPMA: its own tool, started at login
ppma-eventkit --login on                         # or by hand: write the app, start it at login
ppma-eventkit --login off                        # stop it; it no longer starts at login
```

`--login on` writes the app bundle and a LaunchAgent (`~/Library/LaunchAgents/com.ppma.connector.eventkit.login.plist`)
that runs `open -W` on the bundle. The bundle stays the app macOS asked about, and launchd opens
it again whenever it stops. It first stops a connector that is already running for the same data
directory, so it also restarts it on new code. `--login refresh` does that only when the agent is
on. Every PPMA install or update upgrades an installed connector and refreshes it (ADR-0037). The
data directory and the link are never touched, and the same Python path writes the same bundle,
so macOS keeps its grant.

`--fake` runs on an in-memory store (no calendar access), `--data-dir` moves its state
(default `~/.local/share/ppma-eventkit`), `--port` its pairing address (default 8790), and
`--no-dialogs` never asks you (an ask then just expires).

## What PPMA can and cannot do here

- **Sees** every calendar and list: title, times, all-day, location, calendar or list name.
  Not notes, not attendees.
- **Changes only its own space**: a calendar and a Reminders list named **PPMA**, created on first
  run (not by `--check`). Put things there to let PPMA manage them. It can add, move and remove its blocks, add,
  tick off and remove its reminders (a due time makes the reminder alert, also on your phone and
  watch), and look up free time. It never sends invitations. It touches your own calendars only where
  you allow it: **Settings → Privacy → What PPMA may change** lists your calendars by account,
  each off until you switch it on (ADR-0037 Amendment 1). In a switched-on calendar PPMA may move
  and add events; removing one still asks you first. Each event PPMA hears about carries
  `writable`, so it can plan around what it cannot change.
- **Thresholds** (ADR-0006): adding and moving run at confidence 0.5 or more, the value an
  uncalibrated PPMA gives every command; removing needs 0.7. Below the threshold the App SDK holds
  the command and this connector asks you in PPMA's question window when the PPMA app is running (ADR-0038: the whole request, *Why?*, what each button does), else a macOS dialog (**Allow** / **Don't allow** /
  **Ask me later**);
  `--no-dialogs` (or a non-macOS host) declines every ask, so it expires.
- PPMA's own blocks never come back as news. If you edit one, PPMA hears it with the command that
  created it as the cause.

## How it is built

| Module | Job |
|---|---|
| `store.py` | the items and the store interface; `FakeStore` for tests |
| `macos.py` | the real store over EventKit (PyObjC, macOS only) |
| `sync.py` | snapshot diff → `eventkit.*` events; history |
| `tools.py` | the command handlers (local, transactional) and `find_free_time` |
| `connector.py` | the SDK runtime, the sensing poll, the confirmation dialogs |
| `local_state.py` | the snapshot and `created_by` in `eventkit_*` tables; migration |
| `bundle.py` | the macOS app wrapper that lets macOS ask for access |
| `login.py` | `--login`: the LaunchAgent that keeps the bundle open (`ppma_bridge.sdk.login`) |

The App SDK (`ppma_bridge.sdk`) owns the manifest, command stream, execution policy, at-most-once
handling and one durable outcome per command. State lives in the SDK's `app.db`; an earlier
install's `state.json` and `connection.json` are migrated into it on first start, so a live link
survives the change.
