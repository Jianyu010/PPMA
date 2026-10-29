- 2026-10-28 — **What is now true (#1767)**: one reading's two blocks can no longer describe
  two versions of the same entry (A20). `_blocks` took the coverage's full-text versions as a
  mapping handed in beside the entries it rendered, while the menu's versions were read off its
  own entries: a caller could in principle say "menu at v7, details at v8" and the decision would
  rest on a surface that never existed together. Both maps are now read off the entries the block
  actually renders, so the invariant is the shape of the code rather than the caller's good
  behaviour, and `tests/core/commander/test_reading.py` pins it — an entry listed and expanded
  carries one version in both maps, and a corrected entry's version no longer satisfies the older
  reading's `covers()`, which is what makes a mixed read detectable at all. Still open, and worth
  saying rather than leaving in the code: `lookup_entries` reports an entry whose `expected_versions`
  no longer match as `stale`, and no production caller passes `expected_versions` — `_expand` is its
  only caller and asks for no version — so `DetailsBundle.stale` is always empty in `src/`. The
  detection exists and has no path to fire; a Stage B lookup tool the engine can call is the shape
  that would use it.
