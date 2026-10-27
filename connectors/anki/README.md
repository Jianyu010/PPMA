# Anki — review outcomes in, confirmed cards out

The standalone Anki connector reads the review history of decks the owner names on its own
command line, through the **AnkiConnect** add-on on the same machine. PPMA's Core decides what to
remember or suggest. Reading is the default; creating a note exists only after `--allow-writes`
and always asks the user first (#1002).

AnkiConnect must be installed and enabled in Anki, and Anki must be running: the connector does not
start it, sync, or read the collection file. Everything stays on loopback.

## Run on Windows

From a PPMA checkout in PowerShell:

~~~powershell
uv run --project connectors/anki ppma-anki --deck 'Spanish'
~~~

Repeat `--deck NAME` for every deck you want sensed, using the deck's exact name as Anki shows it.
A deck that does not exist is reported as missing; it is never read as "no reviews". Nothing else
in the collection is selected: no parent decks, no automatic discovery, and no whole-collection
import.

Before leaving it running, check that the add-on answers and the decks exist:

~~~powershell
uv run --project connectors/anki ppma-anki --deck 'Spanish' --check
~~~

`--check` prints the add-on's API version, the deck count, any missing deck names, whether the
connector's own status port is free, and what to do next. It reads no card and emits no event.
Exit codes stay `0` for a report; a usage error is `2` with no traceback.

If AnkiConnect listens on another port, pass it; PPMA never changes Anki's port for you:

~~~powershell
uv run --project connectors/anki ppma-anki --deck 'Spanish' --anki-url http://127.0.0.1:8766
~~~

The URL must be a loopback address (`127.0.0.1`, `localhost` or `::1`) with the port AnkiConnect
uses. A non-loopback address is refused before anything is read.

To let PPMA propose new cards, restart the connector with the write flag:

~~~powershell
uv run --project connectors/anki ppma-anki --deck 'Spanish' --allow-writes
~~~

There is **no Anki setting** that enables this: the opt-in is `--allow-writes` on the PPMA
connector process each time it starts. After restarting, the linked app's display name should be
`Anki (writes enabled)`; otherwise PPMA still sees the read-only mode. A prompt, notification or
user message alone is not an approval. PPMA's confirmation gate runs in the app, and the outcome of
`anki.add_note` is `executed` only after the note was read back from the collection.

## What it reads

- **Deck and card identity, scheduling numbers only.** `anki.review_recorded` carries the deck,
  card id, note id, topic, ease, review type, interval and previous interval, and the answer time.
  It never carries a field value: card text stays inside Anki.
- **No field value is used or reported.** The connector calls `cardReviews`, `cardsInfo`,
  `notesInfo` and, for the due summary, `findCards`. `notesInfo` also answers with every field of
  the note, so the text does reach the connector; it reads only the `tags` key, and a field value
  is read only to verify a write this connector itself created. No field value is ever put in an
  event or in the status route.
- **A topic is the note's first tag, or its deck.** `topic_source` says which, so a weakness can
  be explained either way. Tags are sorted for that choice, so it is stable.
- **A lapse is an `Again` answer on a review or relearning step** (ease 1, type 1 or 2). A failed
  learning step and a longer interval are progress, not weakness; neither is reported as one.
- **One `anki.weak_topic` per new lapse count.** When a deck topic reaches `--lapse-threshold`
  lapses (default 2) inside `--window-days` (default 14), the connector reports the count, window,
  threshold, the distinct card ids as evidence and the first and last lapse time. The same count is
  never reported twice; one more lapse reports one more event.
- **`anki.due_summary` counts due and new cards** in a selected deck. It lists no card and reads no
  field.
- **Bounded reading.** At most `--max-reviews` review rows (default 500) per deck per poll; the
  rest follow on the next poll. Review rows are read in id order and each id is stored, so a
  restart, a retry, or repeated or unordered rows in one answer cannot report a review twice.
- **An outage is not an empty deck.** If AnkiConnect is not running, refuses the action, speaks an
  older API version, or answers something that is not AnkiConnect, the connector reports
  `anki.reviews_unavailable` with a typed reason (`not_running`, `refused`, `api_unsupported`,
  `error`) once per outage, and `anki.reviews_available` once when reading works again. It does not
  advance the cursor, so nothing is lost.

## Writes

`anki.add_note` is a `create` tool that always requires confirmation, so PPMA asks the user before
it runs: the connector shows each one in PPMA's question window (the PPMA desktop app on Windows
or macOS; #1607), and `--no-dialogs` leaves it to expire. It accepts a deck that is selected on this connector, a note type, 1–20 fields and up to
20 tags. It refuses an unselected deck, an empty note, an oversized field and a tag containing
whitespace.

- **One note per command.** Every created note carries a `ppma-op-<id>` tag derived from the
  command id. Duplicate delivery, a retry, or a write interrupted after the note landed all find
  that tag and report the existing note instead of creating a second one. The tag also shows in
  Anki's card browser, so search `tag:ppma-op-*` to see what PPMA created.
- **The receipt is verified.** `executed` includes the operation id, note id, deck, model, tags
  (the marker included), a SHA-256 of the requested fields and `verified_in_anki: true`, and it is
  returned only after the note was read back with the exact fields, model, deck and tag.
- **Nothing is retried blindly.** A write that Anki stored differently, a refusal from the add-on,
  or a write whose effect cannot be checked is reported as failed with the reason, and the next
  attempt inspects Anki first. A declined or dismissed confirmation is reported as such and writes
  nothing.

## Privacy and data flow

- Loopback only: the add-on URL is validated as a local address, environment proxies are ignored,
  and redirects are not followed. No Anki sync service, no AnkiWeb account, no credentials.
- Review events carry ids, deck and tag names, and scheduling numbers — never card text. All event
  types are labelled personal under PPMA's flow policy; PPMA's existing clearance rules still
  decide where that data may flow.
- The connector keeps its cursor, the review rows it has already reported and its own operation
  receipts in its own SDK `app.db` under the data directory. It does not read or write Anki's
  collection file.
- `/_anki/status` is protected by the pairing key and reports the selected decks, missing decks,
  connection state, the cursor, the window and threshold, freshness, the last typed error and the
  counts of the last read. It returns no card text and no note fields.

If reviews stop appearing, check `/_anki/status` first: `connected: false` with a
`last_error_reason` means the collection was not read, not that there were no reviews.
