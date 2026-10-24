- 2026-10-24 — **An ask too big for the local window now says so instead of being cut (#773)**:
  `LocalEngineView.context_tokens` reports the window the running local engine was started on, and
  reports `None` unless PPMA is what chose it — a runtime the owner already ran keeps its own window,
  and a record for another model says nothing about the bound one. Against a known window the router
  estimates the ask's size first (`request_tokens`: four ASCII characters to a token, one token per
  non-ASCII character, since a Chinese character costs about a token and `chars / 4` would under-count
  exactly these asks), and an ask past the window is not sent to the local engine at all: the middle
  tier answers and the refusal is counted as the switch reason `too-large`. Nothing is trimmed to fit
  and no sensitivity label is dropped, so the answer is never an answer to a shortened question. A
  shadow pair meets the same rule, because a pair whose local half was cut would grade one question
  against another; an unknown window blocks nothing, because a guess is not a limit; and the estimate
  counts text only, so a request that is too big purely through an attachment is still not caught.
