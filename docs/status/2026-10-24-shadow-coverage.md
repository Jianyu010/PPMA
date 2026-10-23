- 2026-10-24 — **A shadow sample of zero now says why (#773 §18, H03, H05)**: the store counted
  what happened to pairs it held, so a request that was never offered left no trace at all
  and "no pairs answered" could not be told apart from "nothing was ever drawn". The store
  now counts a skip with a short reason — `switched-off`, `no-local`, `not-drawn`,
  `other-task`, `unnamed` — and `GET /_local/routing/diagnostics` carries a `shadow` block
  with `stored`, `held`, `pending`, `settled`, `answered`, `failed`, `duplicates`,
  `busy_skips`, `dropped`, `closed_skips` and those reasons. One rule fell out of it: the
  delegated path counts `no-local` instead of returning before the shadow sees anything. The
  other rule this entry first stated — that the shadow is its own switch, so a request the
  router delegates with the feature off is still offered — was wrong and was corrected the
  same day: the feature switch off stops routing and measurement alike and is counted
  `routing-off` (handoff §20 R01, §8.2). The block is integers and words, never a request id,
  label, prompt or answer.
