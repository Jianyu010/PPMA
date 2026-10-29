- 2026-10-25 — **The window check prices a shape at what the engine charges it (#773)**: the local
  router's size estimate priced every ASCII character at a quarter of a token, which is right for
  prose and wrong for everything else — measured against the engine's own `prompt_tokens` on
  2026-10-25, punctuation-heavy text needed 1.61x that estimate, JSON 1.43x, tables and numbers
  2.59x, uuid-like ids 2.57x, emoji 2.26x, mixed CJK+ASCII 1.59x and base64-like blobs 2.97x, so the
  check passed asks the engine then cut. It now prices a dense text at about a token a character and
  an emoji at three, and leaves prose, Chinese and short strings exactly where they were, so the
  generous side of the estimate falls on the shapes that caused it rather than on every ask. A
  cut prompt is the failure §20 R13 exists to prevent and nothing downstream can see it, because the
  engine answers a truncated prompt confidently. The thresholds are fitted to the twenty shape
  measurements this branch has taken, so a shape with prose's statistics that the engine still
  charges more for would be missed; the real tokenizer remains open.
