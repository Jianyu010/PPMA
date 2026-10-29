- 2026-10-28 — **What is now true (#1767)**: a decision whose authorization changed or expired
  while the model was thinking is not published (A23). Four authorizations can move in that window,
  and each is now pinned by `tests/core/facade/test_wake_authorization.py`. Three of them were
  already re-read before the commit — a re-registered **manifest** (the command was validated
  against tools the app no longer offers), an owner's **clearance** (rule 13 must judge the command
  by the answer as it is now), and a **holder** that appeared on the entry a command works on (rule
  15's "work others hold") — but none had a test, so nothing said so and nothing would have noticed
  if a check were dropped. Each test fails on its own when its check is disabled, and no other test
  moves; a fourth test pins the counterweight, that the same decision on a still world does publish,
  so "the command was withheld" means the re-check did it. The fourth authorization, an **expiry**,
  needed no new rule but was not where it looked: an expired command is already withheld when it is
  issued — `commits.expired` against `horizon()`, the clock at the commit, which is why "already
  past" and "closed during the ask" both publish nothing — and the first attempt to add that rule
  in `_Assembly` was wrong twice over: it duplicated the commit check and its note took the unmet
  slot from the unknown-tool case in rule 9's own test (`tests/api/test_core_rules.py`). The rule
  lives at the commit; the tests now say so. What was genuinely counting from the wrong clock is
  the question's **cap**: `assemble.Settings` was built with the time the wake started, so a model
  that thought for twelve hours silently spent twelve hours of the owner's 24-hour window for a
  `ui.ask` — and the same stale reading covered the dispatch deadline and the "nothing would act on
  it" reading of an expired command. The Commander now builds them with `self._clock()`, the clock
  the decision is made on: the model's own 30-hour question keeps its deadline, where the
  wake-start clock cut it to 24.
