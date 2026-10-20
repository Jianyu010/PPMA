- 2026-10-20 — **The gate reads a slice, not the whole surface (#950)**: `ingest.gate` renders a
  deterministic, model-free slice of the entries closest to the event under `GATE_SLICE_TOKENS`
  (about 4k tokens, `core/ingestor/gate_slice.py`), keeping the external/internal split and the
  sensitivity labels; shared words and ids, the source app and linked or held/open work rank the
  entries. A surface that fits the budget is returned whole, so small spaces and replays are
  unchanged; extract and jurisdiction still read the whole surface. Targets `ingest.gate`'s average
  input tokens (about 118k on the owner's install) falling below 10k (#677).
