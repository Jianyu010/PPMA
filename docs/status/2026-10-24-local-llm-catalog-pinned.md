- 2026-10-24 — **All three installable candidates name the bytes they will pull (#773 §8.3)**: the
  catalog used to pin one manifest digest and leave the other two `null`, so two of the three
  offers a chooser showed ended in the backend's «this candidate has no pinned digest» refusal. Each
  entry now carries the sha256 of its tag's registry manifest body — the value a daemon reports as
  the model's own digest in `GET /api/tags` — and a download total taken from that manifest instead
  of a rounded "about 2 GB": layers plus the config blob, the number a pull reports and the number
  the disk preflight and the shortfall sentence spend. The recipe was checked, not assumed: the
  same hash of `qwen3:8b`, `qwen2.5:7b`, `qwen2.5:3b`, `qwen3:0.6b` and `llama3.2:3b` reproduces
  the digest the store already reported for each, and each computed total equals its reported size
  byte for byte, with `llama3.2:3b` pulled here for the purpose. The catalog revision moved to
  `2026-10-24.1`, so a choice saved against the older list names figures this build no longer
  stands behind. The refusal of an unresolved digest stays in the engine and the walk, now tested
  against an offer with its digest removed rather than against a shipped candidate, and the card's
  «PPMA cannot install it yet» row guards a future entry rather than warning the owner today. Still
  the publisher's guidance and not a measurement: the memory figure and the advertised window.
