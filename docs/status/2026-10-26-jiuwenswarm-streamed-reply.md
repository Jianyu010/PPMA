- 2026-10-26 — **A streamed JiuwenSwarm reply keeps its own text (#807)**: the pinned gateway
  streams one `response` part per token and strips each part, so a boundary can fall inside a
  word (`Jian` + `yu010`); the parser joined the parts with a newline, which turned an answer
  into one fragment per line (the 2026-10-26 report, #1512). The parts of one artifact are now
  concatenated, as the consecutive segments of one text they are, and a part the gateway
  streamed as whitespace only no longer fails the reply as "unsupported non-text data", and a
  blank segment neither starts the answer — a tool event after it is still leading working
  state — nor hides the assembled part that follows it. The assembled last part, when the
  gateway serves it, is still preferred, so an answer is never reported twice. Concatenation cannot restore a space the gateway removed itself at a
  boundary, and an answer served only as separate paragraph parts would read as one line: both
  need the assembled part, the one shape the pinned release is known to serve. A reply that
  assembles to nothing but whitespace is refused, and the 16 384-byte report cap now applies to
  the assembled text rather than to the sum of the parts.
