- 2026-10-25 — **An ask the adapter would show as a note is not answered by the local engine
  (#773)**: the window check prices what the adapter sends, and past `TEXT_BUDGET` that is a note
  rather than the file — so the ask looked *cheap* where an oversized one looks large, passed every
  window, and the engine answered a question about a file it had never been given. Unlike `too-large`
  nothing caught it, because the note is what made it look affordable. Measured on 2026-10-25
  (Ollama 0.32.4, `llama3.2:3b`, `converse.reply`, strictness 0, one `text/plain` attachment with a
  sentinel at the end): a 4 KiB file was priced 1 050 tokens, rendered 4 242 characters and answered
  with the sentinel; a 256 KiB one was refused by the window as `too-large`; a 1 MiB one priced **45
  tokens**, was rendered as 220 characters carrying none of the file, and the local engine answered
  `The file says "more text than this agent takes in one question" due to…` — quoting the note back
  as the file's content. That note is 19 tokens where the file was 65 540, so the hole was the
  window check's own blind spot rather than a missing price. `text-dropped` is now the fourth step-2
  filter: `_drops_text` calls `_within_text_budget` itself — the function the adapter calls, so the
  rule is read rather than restated, and a change to the budget is never a change this check cannot
  see — and compares the attachment bytes the adapter keeps with the ones the ask carries. A file it
  finds replaced is not sent to the local engine at all: the middle tier answers with the attachment
  whole, the reason is recorded apart from `too-large` and `no-media` so the counts say which limit
  was hit, the shadow sampler counts `text-dropped` instead of half-comparing, and with no API peer
  the local target stays, because an answer with a caveat beats no answer. What this buys is stated
  narrowly: the local engine is never the one asked a question it cannot see. It is not a claim that
  the API reads the file — an API leg sharing the adapter shows the same note — so raising the budget
  is a separate decision, and a text attachment named by a `uri` is still not read by the router,
  which resolves nothing and therefore refuses nothing on a guess.
