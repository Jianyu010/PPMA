- 2026-10-20 — **What an engine may see survives a backend change (#789, #769)**: a trust pin
  belongs to the slot's provider (kind and base URL), so another model keeps it; each remembered
  backend keeps its own pin, so switching back restores it; a switch to a provider with no pin of
  its own keeps the previous pin, marked `trust_kept_from` until the owner presses *Keep* or
  changes it in Privacy. Before, any such change fell back to cloud, `general` only, and PPMA
  refused every sensitive event without saying so.
