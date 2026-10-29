- 2026-10-25 — **The routing card asks only for what the server sends (#773)**: the
  engine-preference card is Python on one side and JavaScript on the other, and nothing compared
  them. `local.js` renders from `GET /_local/routing` and from the job the install endpoints
  return; the JavaScript tests render against a hand-written stub, and the Python tests assert the
  model, so a field renamed on either side would render `undefined` on the card and pass both
  suites — a blank cell, not a failure, which is the expensive kind because nothing tells the
  owner a sentence went missing. The key list is now taken from the consumer: `_reads` parses
  `local.js` for the properties it reads off `view`, `settings`, `local` and `job` (comments
  stripped first, and a floor under each alias so a refactor of the card that defeats the parse
  fails loudly instead of passing with nothing checked), and two tests hold the two halves of the
  seam. `test_the_payload_carries_every_key_the_card_reads` serves a composed app — one with
  `agent="configured"`, because the engine-settings router is mounted only where an engine is
  configured, which is also the only install that has this card — and asks for all 14 keys.
  `test_the_install_row_reads_only_fields_the_job_carries` asks `InstallJob` the same question for
  the other 10, since reaching a job over HTTP needs a downloader and no test here touches the
  network. Renaming `migration_required` in `RoutingView`, or teaching the card to read a field
  nobody serves, fails with the field named; all three were tried and put back.
