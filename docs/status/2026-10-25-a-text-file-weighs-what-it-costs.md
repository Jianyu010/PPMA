- 2026-10-25 — **A text file the ask carries is weighed in the window check (#773)**: the router
  held an ask against the room an engine leaves by comparing that room with the text estimate, and
  the estimate leaves attachments out on purpose — its docstring argues that "a byte count divided
  by four would be a number about nothing", which holds for a picture and never held for a text
  file, whose content is characters. So a text attachment was the one thing the estimate could have
  read and did not: it is rendered inline by `render_body`, up to `_within_text_budget`'s 256 KiB,
  and the window check charged it nothing. Measured on 2026-10-25 (Ollama 0.32.4, `llama3.2:3b`, the
  served 4096 window, the body `OpenAIAgent` builds, read from `usage.prompt_tokens`): an ask
  carrying a text file of 2 000, 4 000 and 6 000 characters priced 23 tokens by the estimate — the
  same 23 every time, the file moved it not at all — and 495, 922 and 1 348 by the engine; at
  262 144 characters, exactly the budget, it still priced 23 and arrived as 262 280 characters,
  which the engine evaluated to 2050 and cut, then answered as if the rest had been read. That is
  32 times the largest ask it was measured to read whole, so a text file was the widest hole of this
  kind left in the check. Text files are now priced by `_inline_text_tokens` — the same
  `_text_tokens` the prompt text is charged, applied to the bytes `_within_text_budget` actually
  leaves shown, so the note that replaces an over-budget file is priced as the note and a text
  attachment shown as a `uri` costs nothing — and the check compares the sum of the three charges
  (`_ask_tokens`). The charge is added, not a refusal: a text file the room really holds is still
  read locally, the text estimate keeps its documented floor unchanged, and an ask with no
  attachment is compared exactly as before. What stays open: past `TEXT_BUDGET` the adapter sends a
  note in place of the file, so the engine is asked about a file it was never given — a real
  failure, but a different one, and this check is not what fixes it; and the price is still an
  estimate rather than a tokenizer (open check 12), so a text shape it underprices is
  under-priced here too.
