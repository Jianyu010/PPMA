- 2026-10-21 — **Full-surface asks render an append-only layout, so the prompt cache hits
  (part of #677)**: `core/surface/layout.py` keeps one rendered base per `(space, surface,
  task)` and sends it byte-for-byte, then a fixed separator and an append-only log of the lines
  that changed since (a later line for an id wins). A rebase is plain `render_surface`: when an
  entry shown in the base or log left the surface, or answered open work a shown line carried settled
  (the ask's sensitivity labels must cover every line sent, ADR-0033),
  on the first render, after 10 idle minutes, when the log outgrows the base, or once re-sending
  the log at the cached price has cost one rebase at the uncached price
  (`PPMA_CACHE_PRICE_RATIO`, default 10 for OpenAI; about 50 for DeepSeek). One registry per
  Core, shared by the Ingestor and the Commander (`bootstrap/wiring.py`), serves jurisdiction,
  burst and batch jurisdiction, intake, whole-surface trim, decide and exit check; the gate's
  slice, sliced trims and size measurement stay plain. Framings and block sets are unchanged;
  replay cassettes recorded before this re-record once a full-surface ask extends a base.
