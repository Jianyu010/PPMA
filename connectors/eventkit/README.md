# Calendar & Reminders (Mac) — the EventKit connector

Makes macOS Calendar and Reminders look like one PPMA app, `eventkit` (PPMA#402). It imports only
`ppma_contracts`; PPMA never imports it.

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

`--fake` runs on an in-memory store (no calendar access), `--data-dir` moves its state
(default `~/.local/share/ppma-eventkit`), `--port` its pairing address (default 8790).

## What PPMA can and cannot do here

- **Sees** every calendar and list: title, times, all-day, location, calendar or list name.
  Not notes, not attendees.
- **Changes only its own space**: a calendar and a Reminders list named **PPMA**, created on first
  run (not by `--check`). Put things there to let PPMA manage them. It can add, move and remove its blocks, add,
  tick off and remove its reminders (a due time makes the reminder alert, also on your phone and
  watch), and look up free time. It never sends invitations or touches your own items.
- **Thresholds** (ADR-0006): adding and moving run at confidence 0.5 or more, the value an
  uncalibrated PPMA gives every command; removing needs 0.7. Below the threshold a command is
  rejected with the reason, because the connector cannot ask you yet.
- PPMA's own blocks never come back as news. If you edit one, PPMA hears it with the command that
  created it as the cause.

## How it is built

| Module | Job |
|---|---|
| `store.py` | the items and the store interface; `FakeStore` for tests |
| `macos.py` | the real store over EventKit (PyObjC, macOS only) |
| `sync.py` | snapshot diff → `eventkit.*` events; history |
| `tools.py` | command → store, the execution policy, outcomes |
| `connector.py` | poll, stream, at-most-once commands, state |
| `pairing.py`, `client.py` | linking and the north contract, until #391's App SDK replaces them |

Tests run offline on `FakeStore` (`connectors/eventkit/tests`, and `tests/api/test_eventkit_link.py`
against a real PPMA). The real store is checked by hand on a Mac.
