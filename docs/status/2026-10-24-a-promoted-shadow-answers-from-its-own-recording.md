- 2026-10-24 — **A promoted shadow answers from its own recording, with nothing going live (#773 §20
  A02)**: the promotion path — an API failure taking the local run already made for the same
  question instead of asking the local engine again — is now driven with the local leg behind a
  replay cassette. The promoted reply is the local leg's recorded answer, the tape is read once (by
  the shadow, not again by the reply), and the engine behind the tape is never reached, so "one
  physical local send and no live call" is counted rather than argued. A fully replayed promotion is
  unreachable by construction and stays that way: `ReplayMiss` is a permanent failure, not one of
  the switchable kinds, so a tape that never recorded this ask cannot be dressed up as an outage to
  promote over.
