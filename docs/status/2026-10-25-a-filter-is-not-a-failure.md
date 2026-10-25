- 2026-10-25 — **A routing filter is not a failure, and the card no longer calls it one (#773)**:
  the *What PPMA did* line built every recorded reason into `Last failure: …`, but four of the nine
  reasons are step-2 filters — the local model was never asked — and three of them had no words at
  all, so an owner read `Last failure: text-dropped.` (`no-media` and `too-slow` likewise), an
  English machine name inside a Chinese interface. The sentence was also false about what happened:
  a filter is recorded only when the API answered, with no attempt made on the local model and
  nothing failed — the case routing's own test pins when it asserts `last_reason == "text-dropped"`
  after a successful API answer. The vocabulary now follows §16's two buckets: the five transport
  failures keep `Last failure: …`, the four filters say `The local model was not asked: …` in
  sentences of their own, all four are translated, and a name this build cannot read is reported as
  `Unknown routing reason: …` instead of being guessed into either bucket. A new test holds the two
  maps against `SwitchReason` itself, so a tenth reason fails the gate rather than reaching the card
  as a machine name; `record`, `reasons` and `last_reason` no longer describe every reason as a
  failure, and §16's paragraph on the card says which sentence each kind gets and why.
