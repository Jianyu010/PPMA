- 2026-10-21 — **Full-surface asks render an append-only layout, so the prompt cache hits
  (part of #677)**: `core/surface/layout.py` keeps one rendered base per `(space, surface)` and
  sends it byte-for-byte, then a fixed separator and a second list of the lines that changed
  since (`left_surface` marks departures); a rebase (first render, 10 idle minutes, or changes
  over a quarter of the base) is plain `render_surface`. One registry per Core, shared by the
  Ingestor and the Commander (`bootstrap/wiring.py`), keys jurisdiction, burst and batch
  jurisdiction, intake, whole-surface trim, decide and exit check; the gate's slice, sliced
  trims and size measurement stay plain. Framings and block sets are unchanged; replay
  cassettes recorded before this re-record once a full-surface ask extends a base.
