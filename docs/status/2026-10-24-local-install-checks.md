- 2026-10-24 — **An install now proves five things about a model, and records what each one showed
  (#773 §8.4, D13)**: `benchmarking` used to ask one synthetic question and keep one number, which
  said the weights loaded but nothing about the shape or the cap a reply depends on. It now runs
  five checks in one pass — the short question twice, a JSON object, an answer-length cap, and a
  4,950-character long input — so a cold answer and a warm one are told apart, the JSON shape every
  typed Core question arrives in is proved, the cap is seen to be enforced *and* reported, and a
  real-length input is answered. Every check is synthetic (D14) and capped at 16-64 tokens, and the
  long input reads about 1,141 tokens: evidence that a prompt is read, not a measurement of the
  advertised window, which the card now shows beside the publisher's claim. Measured through the
  daemon: `llama3.2:3b` answers cold in 1.10 s and warm in 0.21 s, and `qwen3:4b` answers prose with
  its whole budget — so the first installs `ready` and the second installs `limited` with the
  reason, instead of both reading as a bare number. The verdict is the only judgement: `ready`,
  `slow` (a warm answer past ten seconds — a reporting threshold, not a rejection), `limited`, and
  `unsuitable`, which is the only one that fails a job. `slow` and `limited` finish the install
  because §8.4 counts a passed technical verification as success; their advice names a lighter model
  when the failure was resource-shaped and only another model when the answer had the wrong shape,
  and says in the same sentence that PPMA downloads one only if the owner chooses it. A token count
  the runtime does not report leaves the cap `unproven` rather than passed, and memory is never
  measured: the profile records only what the runtime's own words named, the service going away, or
  `none_observed` — which claims only that these five short calls did not run out. The card renders
  the verdict and the per-check notes as translated enums, so a slow or limited install explains
  itself in 简体中文 without showing an English sentence, and a failed job keeps the checks that did
  complete without a verdict on top of the reason it stopped.
