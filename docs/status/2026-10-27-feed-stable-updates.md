- 2026-10-27 — **The Feed no longer blinks while PPMA works in the background (#1528)**: the page
  is mounted once and every item keeps one `<article>` keyed by its id, patched slot by slot
  through `gui_assets/js/feed-cards.js`, so a read that carries the same items — a poll whose app
  traffic timestamps moved, a reordered JSON object, an SSE heartbeat, a linked-app count that did
  not change — writes no node and leaves the open *Details* and *Why?* panels, a typed answer's
  text, caret and focus, and a card moving between *Needs you* and *Latest* intact. The `rise`
  animation is now `.card.is-new` only, set for an item the first list did not carry and cleared
  on `animationend`, so history, reconnects and moves never replay it (reduced motion stays
  still). `orbit.js` reports a count only on the first list or a real change, keeping the final 0
  after the last app's exit animation; `main.js` compares the count before touching the home and
  calls the new idempotent `Feed.setLinked`. A failed read keeps the last messages plus one short
  line instead of falling back to preview samples, a first read that fails says it is loading
  rather than confirming an empty Feed, a malformed or duplicated frame is refused, and an answer
  a newer frame has overtaken is dropped. A card's *Why?* button now says whether its panel is
  open, an artifact button gives its label back once a download ends, and a disposed Feed neither
  reads nor writes. `tests/api/test_feed_stable_updates.py` counts DOM
  writes: thirty cases covering the F01–F16 matrix — including a dropped stream that polls
  and reconnects with the same list, the 30 s send and 90 s confirmation waits expiring while
  identical frames keep arriving, a card that leaves the Feed taking its controls with it, and a
  dismissed notice whose neighbours keep their nodes while a stale `delivered` frame cannot bring
  it back — twenty-eight of which fail on the previous build, where one unchanged list cost 232
  writes. In Chromium a sixty-five-second window of background reads, one new message and a typed
  answer went from 360 mutations and 0 of 20 cards keeping their node to 2 mutation records — the
  new message entering and its class — with 20 of 20 cards keeping their node (21 of 21 counting
  that message) at both 1440×900 and 390×844, the new message the only card that animated, and no
  overflow at either width.
