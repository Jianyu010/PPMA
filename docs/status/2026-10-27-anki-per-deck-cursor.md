- 2026-10-27 — **An Anki deck keeps its own review cursor, and connection state moves only on
  commit (#1002)**: `cardReviews` is read per deck while review ids are global, so one shared
  high-water mark could jump past a deck whose page ended below another deck's latest review; the
  connector now stores one `anki/cursor:<deck>` mark per selected deck, reports the highest of them
  as the single `cursor` status field, and clears them all on an install switch. A commit assigns
  each deck's mark and `connected` only after the transaction returns, so a rolled-back page skips
  no row in memory and a rolled-back outage is still announced by the next failure. The
  `anki.add_note` receipt now admits the 21 tags a maximum tag selection really produces (20
  requested plus the `ppma-op-<id>` marker), `--port` is validated in the parser so a value outside
  1-65535 is a usage error instead of a socket `OverflowError`, and the README no longer claims
  card text is never requested: `notesInfo` returns a note's fields, which the connector reads only
  for its tags and to verify a write. Regression tests cover a paged deck overtaken by another
  deck's newer review and a commit that rolls back after its rows were inserted.
