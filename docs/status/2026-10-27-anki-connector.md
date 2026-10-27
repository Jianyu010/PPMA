- 2026-10-27 — **A local Anki connector turns review history into bounded weakness facts
  (#1002)**: `ppma-anki` reads only the decks the owner names on the command line, through the
  AnkiConnect add-on on loopback, and reports one `anki.review_recorded` per unreported revlog row
  plus one `anki.weak_topic` per new lapse count for a deck topic. The stored rows, the queued
  events and the cursor commit in one transaction, so a restart, a retry or an unordered or
  repeated answer cannot report a review twice. An outage is typed (`not_running`, `refused`,
  `api_unsupported`, `error`) and announced once instead of reading as "no reviews", and a deck
  the collection does not have is reported as missing rather than empty. `--allow-writes` adds
  `anki.add_note`, which always asks the user first, tags each note `ppma-op-<id>` so duplicate
  delivery cannot create a second card, and returns `verified_in_anki` only after reading the note
  back with the requested fields, model, deck and tag. No card text leaves the collection,
  `--check` reports the add-on's API version, the missing decks and an occupied status port, the
  default status port is 8794, and PPMA never changes AnkiConnect's port. Offline fake-AnkiConnect
  tests cover the missing add-on, refusals, an unsupported API version, pagination, duplicate and
  unordered rows, restarts, install switches, outages and recoveries, approved, rejected and
  cancelled writes, retries and the privacy of payloads and status; native Windows + Anki
  acceptance is still open.
