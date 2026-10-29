- 2026-10-24 — **A profile names the runtime build, not just the bytes and the ask (#773 §20 E04)**:
  an install record now keeps the daemon's own answer to "what version are you", taken at the
  phase that decides whether this model may be installed at all, and the router stamps that build
  on the pair it draws; §18.3's rows are keyed by space, contract, engine and build. An in-place
  Ollama upgrade over the same weights is therefore a different profile instead of inheriting the
  older build's score, and a pair whose install recorded no build keeps its own `@unrecorded` row
  rather than pooling with a build somebody stated. The record is the install's observation, not a
  live reading: a daemon replaced after the install keeps the number it began on, which the next
  install corrects.
