- 2026-10-25 — **A picture the ask carries is weighed in the window check (#773)**: the router held
  an ask against the room an engine leaves by comparing that room with the text estimate, and the
  estimate leaves attachments out on purpose, so an ask carrying pictures was passed on its text
  alone. Measured on 2026-10-25 (Ollama 0.32.4, `moondream:1.8b`, the daemon's 4096 window, the body
  `OpenAIAgent` builds): the same text alone priced 62 prompt tokens and one picture above it priced
  730 — at 11 022, 377 160 and 1 578 094 bytes alike, so the charge is per picture and is neither
  the file's size nor the picture's pixels — and two pictures priced 1 460. One picture is 36% of
  the 2050 that window leaves, so an ask carrying two pictures and 600 tokens of text passed the
  check at 600 against 2050 and arrived at 2060, which the engine cuts in the middle and answers
  anyway (§20 R13). The pictures are now added in the window comparison, so an ask the engine can
  really read is still asked locally and one it cannot goes to the API whole. The text estimate
  keeps its documented floor and is unchanged, which is why a text attachment is still not charged
  twice, and an ask with no picture is compared exactly as before. What stays open is that 730 is
  one model's encoder: a model that tiles a large picture into several crops charges more for the
  same file, so the constant is a floor for that model rather than for all of them.
